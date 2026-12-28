# Licensed to the Apache Software Foundation (ASF) under one
# or more contributor license agreements.  See the NOTICE file
# distributed with this work for additional information
# regarding copyright ownership.  The ASF licenses this file
# to you under the Apache License, Version 2.0 (the
# "License"); you may not use this file except in compliance
# with the License.  You may obtain a copy of the License at
#
#   http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing,
# software distributed under the License is distributed on an
# "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
# KIND, either express or implied.  See the License for the
# specific language governing permissions and limitations
# under the License.

import asyncio
import contextlib
import datetime
import json
import marshmallow as ma
import re
import tempfile
import types
import uuid
import os
import yaml

from collections import Counter
from typing import Any, BinaryIO, Dict, Iterator, List

from app.api.v2.managers.base_api_manager import BaseApiManager
from app.api.v2.responses import JsonHttpBadRequest, JsonHttpRequestEntityTooLarge
from app.objects.c_ability import Ability, AbilitySchema
from app.objects.secondclass.c_executor import Executor, ExecutorSchema
from app.objects.secondclass.c_requirement import RequirementSchema
from app.service.file_svc import FileDecryptionError
from app.utility.base_world import BaseWorld
from app.utility.config_util import MAX_NAME_BYTES, write_file
from app.utility.object_files import FILE_TYPE, can_be_file_name

# Bytes, of a file and of all that is stored from it. The abilities of the stockpile plugin need half of it, all together
MAX_ABILITY_FILE_SIZE = 2 ** 19
EMPTY_EXECUTOR_SIZE = len(json.dumps(ExecutorSchema().dump(Executor('', ''))))


class AbilityFileLoader(yaml.SafeLoader):
    """Reads plain values only. With `<<` an object takes over what another one has: each value counts each time, so that a file
    does not become much larger in memory than its size allows."""

    values_of_objects = 0

    def flatten_mapping(self, node):
        """Put the values that a mapping takes over with `<<` into it, and count all of them.

        :param node: the mapping of the yaml parser, changed in place
        :raises JsonHttpRequestEntityTooLarge: the mappings of the file have too many values together
        """
        super().flatten_mapping(node)
        self.values_of_objects += len(node.value)
        AbilityApiManager.check_size(self.values_of_objects)


class AbilityApiManager(BaseApiManager):
    """Does the work behind the requests for abilities: checks them, keeps each in a file in the folder of its tactic, and stores what is loaded from there.

    It also keeps the adversary up to date that has all abilities.
    """

    def __init__(self, data_svc, file_svc):
        super().__init__(data_svc=data_svc, file_svc=file_svc)

    async def create_on_disk_object(self, data: dict, access: dict, ram_key: str, id_property: str, obj_class: type):
        self._validate_ability_data(create=True, data=data)
        obj_id = data.get('id')
        file_path = self._create_ability_filepath(data.get('tactic'), obj_id)
        allowed = self._get_allowed_from_access(access)
        await self._save_and_reload_object(file_path, data, obj_class, allowed)
        await self._data_svc.create_or_update_everything_adversary()
        return next(self.find_objects(ram_key, {id_property: obj_id}))

    async def create_abilities_of_file(self, file: BinaryIO, access: dict) -> List[Ability]:
        """Create every ability of a YAML file, or none. An ability can have the form of the ability files or that of the API. It
        gets the checks, the team and the file that it gets when a request creates it alone. Reading and checking a large file
        is slow, so it runs in a thread, with a loop of its own for the async methods of the services."""
        loop = asyncio.get_running_loop()
        checked = await loop.run_in_executor(None, lambda: asyncio.run(self._check_entries(self._read_ability_file(file))))
        folder = os.path.join('data', 'abilities')
        os.makedirs(folder, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='.upload-', dir=folder, ignore_cleanup_errors=True) as new_files:
            allowed = self._get_allowed_from_access(access)
            abilities = await loop.run_in_executor(None, lambda: asyncio.run(self._make_abilities(new_files, checked, allowed)))
            await self._store_all_or_none(abilities)
        await self._data_svc.create_or_update_everything_adversary()
        return list(abilities.values())

    async def replace_on_disk_object(self, obj: Any, data: dict, ram_key: str, id_property: str):
        """Replace an ability: check the new data, write it to the file and load it again. The file moves if the tactic is another one.

        :param obj: the stored Ability
        :param data: all fields of the new version, with the id in `ability_id`
        :param ram_key: kind of the object, 'abilities'
        :param id_property: name of the field with the id, 'ability_id'
        :return: the ability as it was loaded
        :raises JsonHttpBadRequest: a required field is missing, or a value cannot be used
        """
        self._validate_ability_data(create=True, data=data)
        obj_id = getattr(obj, id_property)
        file_path = await self._get_existing_object_file_path(obj_id, ram_key)
        await self._save_in_tactic_folder(file_path, data, type(obj), obj.access)
        return next(self.find_objects(ram_key, {id_property: obj_id}))

    async def remove_object_from_memory_by_id(self, identifier: str, ram_key: str, id_property: str):
        """Remove an ability from the stored ones, not its file, and update the adversary that has all abilities.

        :param identifier: id of the ability
        :param ram_key: kind of the object, 'abilities'
        :param id_property: name of the field with the id, 'ability_id'
        """
        await super().remove_object_from_memory_by_id(identifier, ram_key, id_property)
        await self._data_svc.create_or_update_everything_adversary()

    async def update_on_disk_object(self, obj: Any, data: dict, ram_key: str, id_property: str, obj_class: type):
        """Change some fields of an ability, write it to its file and load it again. The file moves if the tactic is another one.

        :param obj: the stored Ability
        :param data: the new values by field; fields that are read-only are ignored
        :param ram_key: kind of the object, 'abilities'
        :param id_property: name of the field with the id, 'ability_id'
        :param obj_class: the class Ability
        :return: the ability as it was loaded
        :raises JsonHttpBadRequest: a value cannot be used
        """
        obj_id = getattr(obj, id_property)
        file_path = await self._get_existing_object_file_path(obj_id, ram_key)
        existing_obj_data = AbilitySchema().dump(obj)
        existing_obj_data.update(self._filter_ability_updates(data, obj_class))
        self._validate_ability_data(create=False, data=existing_obj_data)
        await self._save_in_tactic_folder(file_path, existing_obj_data, obj_class, obj.access)
        return next(self.find_objects(ram_key, {id_property: obj_id}))

    @staticmethod
    def _filter_ability_updates(data: dict, obj_class: type) -> dict:
        """Drop read-only fields and those of the older file format: the ability has the fields that replaced them, and a
        file with both cannot be loaded. Other names are kept, an ability has them in its additional_info."""
        left_out = {field.data_key or name for name, field in obj_class.schema.fields.items() if field.dump_only}
        left_out.update(('platforms', 'technique'))
        return {k: v for k, v in data.items() if k not in left_out}

    def _validate_ability_data(self, create: bool, data: dict):
        """Check the fields of an ability before they are written to its file, and bring them into the form of that file.

        :param create: True if data is a whole ability: name, tactic and executors are required, and a missing id is made up
        :param data: Fields of the ability, changed in place: `ability_id` becomes `id`, and the tactic gets lower case
        :raises JsonHttpBadRequest: a required field is missing or empty, or the id or the tactic cannot be the name of a file or folder
        :raises marshmallow.ValidationError: the requirements do not fit RequirementSchema
        """
        # Correct ability_id key for ability file saving.
        data['id'] = data.pop('ability_id', '')

        # If a new ability is being created, ensure required fields present.
        if create:
            # Set ability ID if undefined
            if not data['id']:
                data['id'] = str(uuid.uuid4())
            if not data.get('name'):
                raise JsonHttpBadRequest(f'Cannot create ability {data["id"]} due to missing name')
            if 'tactic' not in data:
                raise JsonHttpBadRequest(f'Cannot create ability {data["id"]} due to missing tactic')
            if not data.get('executors'):
                raise JsonHttpBadRequest(f'Cannot create ability {data["id"]}: at least one executor required')
        # Validate ID, used for file creation. A stored ability keeps an ID that a new one cannot have.
        validator = re.compile(r'[a-zA-Z0-9-_]+')
        can_be_new = validator.fullmatch(data['id']) and can_be_file_name(data['id'] + FILE_TYPE)
        if not can_be_new and not self.find_object('abilities', dict(ability_id=data['id'])):
            raise JsonHttpBadRequest(f'Invalid ability ID {data["id"]}. IDs can only contain alphanumeric '
                                     f'characters, hyphens, and underscores, {MAX_NAME_BYTES - len(FILE_TYPE)} at most.')

        # Validate tactic, used for directory creation, lower case if present
        if 'tactic' in data:
            if not isinstance(data['tactic'], str) or not validator.fullmatch(data['tactic']) or not can_be_file_name(data['tactic']):
                raise JsonHttpBadRequest(f'Invalid ability tactic {data["tactic"]}. Tactics can only contain '
                                         f'alphanumeric characters, hyphens, and underscores, {MAX_NAME_BYTES} at most.')
            data['tactic'] = data['tactic'].lower()

        # PUT and PATCH check a body whose parts may be missing, and the file is loaded without a requirement that is empty.
        errors = RequirementSchema(many=True).validate(data.get('requirements') or [])
        if errors:
            raise ma.ValidationError(dict(requirements=errors))

        if 'executors' in data and not data.get('executors'):
            raise JsonHttpBadRequest(f'Cannot create ability {data["id"]}: at least one executor required')

        if 'name' in data and not data.get('name'):
            raise JsonHttpBadRequest(f'Cannot create ability {data["id"]} due to missing name')

    @classmethod
    def _read_ability_file(cls, file: BinaryIO) -> list:
        """The entries of a YAML file."""
        content = file.read(MAX_ABILITY_FILE_SIZE + 1)
        cls.check_size(len(content))
        try:
            documents = cls._convert_to_json([document for document in yaml.load_all(content, AbilityFileLoader) if document is not None])
        except JsonHttpRequestEntityTooLarge:
            raise
        except Exception as e:  # yaml has no common error for a value that it cannot read
            raise JsonHttpBadRequest(f'The file cannot be read: {e}')
        entries = [entry for document in documents for entry in (document if isinstance(document, list) else [document])]
        if not entries:
            raise JsonHttpBadRequest('The file has no ability')
        return entries

    @classmethod
    def _convert_to_json(cls, documents: list) -> list:
        """The values as a request has them. YAML can name a part and use it again, so a small file can stand for a very large
        one: each use counts."""
        parts, size = [], 0
        for part in json.JSONEncoder(default=cls._get_text_of_date, allow_nan=False, ensure_ascii=False).iterencode(documents):
            size += len(part)
            cls.check_size(size)
            parts.append(part)
        return json.loads(''.join(parts))

    @staticmethod
    def _get_text_of_date(value: Any) -> str:
        """Used by the JSON encoder for a value that JSON does not have: a date or time that YAML has read becomes its text.

        :raises TypeError: value is of any other kind
        """
        if isinstance(value, datetime.date):
            return str(value)
        raise TypeError(f'a value of the kind {type(value).__name__} is not possible')

    @staticmethod
    def check_size(size: int):
        """Refuse an ability file, or what is stored from it, that is larger than MAX_ABILITY_FILE_SIZE.

        :param size: the size to check: bytes, or the number of values in the mappings of the file
        :raises JsonHttpRequestEntityTooLarge: it is over the limit
        """
        if size > MAX_ABILITY_FILE_SIZE:
            raise JsonHttpRequestEntityTooLarge(f'The file is too large, or what is stored from it. The limit is {MAX_ABILITY_FILE_SIZE} bytes, '
                                                'and each use of a part that is used again counts')

    async def _check_entries(self, entries: list) -> List[dict]:
        """Takes the entries of a file, returns what the file of each ability gets. A refusal names the entry."""
        abilities, size, files = [], 0, {}
        for number, entry in enumerate(entries, 1):
            try:
                if not isinstance(entry, dict):
                    raise ma.ValidationError('An ability has names with values')
                size += await self._get_stored_size(entry, files)
                self.check_size(size)
                abilities.append(await self._get_ability_data(entry, files))
                continue
            except JsonHttpBadRequest as e:
                reason = json.loads(e.text)['error']
            except ma.ValidationError as e:
                reason = e.messages
            except (AttributeError, FileDecryptionError, LookupError, OSError, TypeError, ValueError) as e:  # the loader needs another kind of value
                self.log.debug('Ability %d of a file cannot be read', number, exc_info=True)
                reason = f'it has a value of a wrong kind ({e})'
            raise JsonHttpBadRequest(f'Ability {number} of the file is refused, so nothing is stored: {reason}')
        ids = Counter(data['id'] for data in abilities)
        self._refuse_ids('are in the file more than once', {ability_id for ability_id, uses in ids.items() if uses > 1})
        self._refuse_ids('exist already', ids.keys() & {ability.ability_id for ability in self.find_objects('abilities')})
        return abilities

    async def _get_stored_size(self, entry: dict, files: dict) -> int:
        """About the size of the file that an ability gets, known before it is made. There each name in `linux,darwin` has
        executors of its own, with the text that its `code` stands for."""
        size = len(json.dumps(dict(entry, platforms=None))) + EMPTY_EXECUTOR_SIZE * len(entry.get('executors') or ())
        for platforms, executors in (entry.get('platforms') or {}).items():
            for names, executor in executors.items():
                executor = dict(executor, code=await self._read_code(executor.get('code'), files))
                size += (platforms.count(',') + 1) * (names.count(',') + 1) * (EMPTY_EXECUTOR_SIZE + len(json.dumps(executor)))
                self.check_size(size)
        return size

    async def _read_code(self, code: Any, files: dict) -> Any:
        """What the data service makes of a `code`: the text of the payload with this name, if there is one. `files` keeps the names of
        all files and the texts, so that the folders are searched once for a whole file with abilities."""
        if not code or not isinstance(code, str):
            return code or None
        if not files:
            plugins = await self._data_svc.locate('plugins', match=dict(enabled=True))
            for folder in ('data', *(os.path.join('plugins', plugin.name) for plugin in plugins)):
                files.update((name, None) for _, _, names in os.walk(folder) for name in names)
            files[''] = ''
        code = code.strip()
        if code not in files and self._file_svc.add_xored_extension(code) not in files:
            return code
        if files.get(code) is None:
            _, path = await self._file_svc.find_file_path(code, location='payloads')
            if not path:
                raise ma.ValidationError(f'The code is the name of a file that is no payload: {code}')
            self.check_size(os.path.getsize(path))
            files[code] = (await self._file_svc.read_file(code))[1].decode('utf-8').strip()
        return files[code]

    async def _get_executors(self, entry: dict, files: dict) -> List[Executor]:
        """The data service knows both forms, and searches all folders for each `code`. So it gets the parts without theirs."""
        if 'platforms' not in entry:
            return await self._data_svc.convert_v0_ability_executor(entry)
        made = []
        for platforms, executors in entry.pop('platforms').items():
            for names, executor in executors.items():
                part = {platforms: {names: dict(executor, code=None)}}
                for each in await self._data_svc.convert_v0_ability_executor(dict(platforms=part)):
                    each.code = await self._read_code(executor.get('code'), files)
                    made.append(each)
        return made

    async def _get_ability_data(self, entry: dict, files: dict) -> dict:
        """The data service knows both forms of a file. What it makes of an entry gets the checks of a request."""
        entry = {name: value for name, value in entry.items() if value is not None or name == 'platforms'}
        ability_id = entry.pop('id' if 'id' in entry else 'ability_id', '')
        schema = ExecutorSchema(exclude=('cleanup', 'parsers'), unknown=ma.EXCLUDE)  # these two have another form in a file, name and platform are keys
        for executors in entry.get('platforms', {}).values():
            for executor in executors.values():
                errors = schema.validate({name: value for name, value in executor.items() if value is not None}, partial=True)
                if errors:
                    raise ma.ValidationError(errors)
        requirements = entry.pop('requirements', [])
        if not isinstance(requirements, list) or not all(isinstance(each, dict) and each for each in requirements):
            raise ma.ValidationError('The requirements are no list of requirements')
        data = dict(ability_id=str(ability_id),
                    executors=ExecutorSchema(many=True).dump(await self._get_executors(entry, files)),
                    technique_id=self._data_svc.convert_v0_ability_technique_id(entry),
                    technique_name=self._data_svc.convert_v0_ability_technique_name(entry),
                    requirements=RequirementSchema(many=True).dump(await self._data_svc.convert_v0_ability_requirements(requirements)))
        if data.keys() & entry.keys():
            raise ma.ValidationError(f'It has two forms of {", ".join(sorted(data.keys() & entry.keys()))}')
        data.update(entry)
        checked = AbilitySchema().dump(AbilitySchema().load(dict(data)))
        data.update({name: checked[name] for name in data.keys() & checked.keys()})
        self._validate_ability_data(create=True, data=data)
        return data

    async def _make_abilities(self, folder: str, checked: List[dict], access: BaseWorld.Access) -> Dict[str, Ability]:
        """Write a file for each ability and read it as at a start of the server -> the abilities by their files."""
        abilities, size = {}, 0

        def write(text: bytes):
            """Write a part of the YAML text to the open file, unless the files of all abilities together become too large: check_size refuses that."""
            nonlocal size
            size += len(text)
            self.check_size(size)
            f.write(text)

        for number, data in enumerate(checked, 1):
            # not .yml: the server loads such files, also from a hidden folder
            path = os.path.join(folder, f'{number}-{data["tactic"]}'[:MAX_NAME_BYTES])
            with open(path, 'wb') as f:
                try:
                    yaml.dump([data], types.SimpleNamespace(write=write), encoding='utf-8', sort_keys=False)
                except RecursionError:
                    raise JsonHttpBadRequest(f'Ability {number} of the file has too many levels of lists and objects')
            made = await self._data_svc.read_ability_file(path, access)
            self._refuse_ids('cannot be loaded, the server log shows the reason', () if made else {data['id']})
            abilities[path], = made
        return abilities

    async def _store_all_or_none(self, abilities: Dict[str, Ability]):
        """Move the files of new abilities to their places and store the abilities. If one of them fails, all are taken back."""
        moved = {}
        try:
            for new_file, ability in abilities.items():
                await asyncio.sleep(0)  # other requests get their turn, and can create an ability with this id
                ids = {ability.ability_id}
                self._refuse_ids('exist already', ids if ability.retrieve(self._data_svc.ram['abilities'], ability.unique) else ())
                path = self._create_ability_filepath(ability.tactic, ability.ability_id)
                self._refuse_ids('have a file already', ids if os.path.exists(path) else ())
                os.replace(new_file, path)
                moved[path] = ability
                self._refuse_ids('cannot be stored, the server log shows the reason', () if await self._data_svc.store_with_file(ability, path) else ids)
        except BaseException:  # also when the server stops meanwhile
            await self._data_svc.remove('abilities', dict(ability_id=tuple(ability.ability_id for ability in moved.values())))
            for path in moved:
                if os.path.exists(path):
                    os.remove(path)
            await self._data_svc.create_or_update_everything_adversary()  # another request can have filled it with these
            raise

    @staticmethod
    def _refuse_ids(reason: str, ids: Any):
        """Refuse the whole file of abilities if ids holds any. The answer lists them after reason, a phrase such as 'exist already'.

        :raises JsonHttpBadRequest: ids is not empty
        """
        if ids:
            raise JsonHttpBadRequest(f'Nothing is stored. Abilities with these ids {reason}: {", ".join(sorted(ids))}')

    def _create_ability_filepath(self, tactic: str, obj_id: str):
        """Get the path data/abilities/<tactic>/<obj_id>.yml for the file of an ability. The folder of the tactic is made if it is missing.

        :raises JsonHttpInternalServerError: the folder cannot be made
        """
        tactic_dir = os.path.join('data', 'abilities', tactic)
        if not os.path.exists(tactic_dir):
            with self._explain_file_errors(tactic_dir):
                os.makedirs(tactic_dir)
        return os.path.join(tactic_dir, '%s.yml' % obj_id)

    async def _save_in_tactic_folder(self, file_path: str, data: dict, obj_type: type, access: BaseWorld.Access):
        """Save and reload an ability. Its file moves if the path does not have its tactic. If the old file cannot be removed, all is as
        it was: with two files, the ability would be back after it is deleted."""
        new_path = file_path
        if data.get('tactic') not in file_path:
            new_path = self._create_ability_filepath(data.get('tactic'), data['id'])
        with self._put_back_after_an_error(new_path):
            await self._save_and_reload_object(new_path, data, obj_type, access)
            if os.path.exists(file_path) and not os.path.samefile(new_path, file_path):
                self._remove_file(file_path)

    async def _save_and_reload_object(self, file_path: str, data: dict, obj_type: type, access: BaseWorld.Access):
        """Save an ability to its file and load it from there. If it cannot be loaded, e.g. because of a value of another
        type, the file and the stored abilities are put back as they were."""
        with self._put_back_after_an_error(file_path):
            await self._save_file(file_path, self._to_yaml([data]))
            await self._data_svc.remove('abilities', dict(ability_id=data['id']))
            await self._data_svc.load_ability_file(file_path, access)
            if not self.find_object('abilities', dict(ability_id=data['id'])):
                raise JsonHttpBadRequest(f'Ability {data["id"]} cannot be loaded with these values. The server log shows the reason.')

    @contextlib.contextmanager
    def _put_back_after_an_error(self, file_path: str) -> Iterator[None]:
        """If the block fails, the stored abilities and this file are as they were before it. The file can be there already without
        being the one that changes: an ability of a plugin can have a second file in data/, which a user has made. Nothing in
        the block may wait, else the abilities that others store meanwhile are lost."""
        abilities, content = list(self.find_objects('abilities')), self._read_if_there(file_path)
        try:
            yield
        except BaseException:
            self._data_svc.ram['abilities'][:] = abilities
            if content is None and os.path.exists(file_path):
                os.remove(file_path)
            elif content != self._read_if_there(file_path):
                write_file(file_path, content)
            raise

    @staticmethod
    def _read_if_there(file_path: str) -> bytes | None:
        """Read the bytes of the file at file_path, or return None if there is no such file."""
        if not os.path.exists(file_path):
            return None
        with open(file_path, 'rb') as f:
            return f.read()
