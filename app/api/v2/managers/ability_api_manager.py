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
import datetime
import json
import marshmallow as ma
import re
import tempfile
import uuid
import os
import yaml

from aiohttp import web
from typing import Any, BinaryIO, List

from app.api.v2.managers.base_api_manager import BaseApiManager
from app.api.v2.responses import JsonHttpBadRequest
from app.api.v2.schemas.error_schemas import JsonHttpErrorSchema
from app.objects.c_ability import Ability, AbilitySchema
from app.objects.secondclass.c_executor import Executor, ExecutorSchema
from app.objects.secondclass.c_requirement import RequirementSchema
from app.utility.base_world import BaseWorld

# Bytes, of a file and of all that is stored from it: the server does nothing else while it stores the abilities, about a second
# for a file of this size. The abilities of the stockpile plugin have half of it, all together.
MAX_ABILITY_FILE_SIZE = 2 ** 19
EMPTY_EXECUTOR_SIZE = len(json.dumps(ExecutorSchema().dump(Executor('', ''))))


class AbilityApiManager(BaseApiManager):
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
        gets the checks, the team and the file that it gets when a request creates it alone."""
        loop = asyncio.get_running_loop()
        entries = await loop.run_in_executor(None, self._read_ability_file, file)
        abilities = await self._check_entries(entries)
        folder = os.path.join('data', 'abilities')
        os.makedirs(folder, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='.upload-', dir=folder) as new_files:
            await loop.run_in_executor(None, self._write_files, new_files, abilities)
            await self._store_all_or_none(new_files, abilities, self._get_allowed_from_access(access))
        await self._data_svc.create_or_update_everything_adversary()
        stored = {ability.ability_id: ability for ability in self.find_objects('abilities')}
        return [stored[data['id']] for data in abilities]

    async def replace_on_disk_object(self, obj: Any, data: dict, ram_key: str, id_property: str):
        self._validate_ability_data(create=True, data=data)
        obj_id = getattr(obj, id_property)
        file_path = await self._get_existing_object_file_path(obj_id, ram_key)
        await self._save_in_tactic_folder(file_path, data, type(obj), obj.access)
        return next(self.find_objects(ram_key, {id_property: obj_id}))

    async def remove_object_from_disk_by_id(self, identifier: str, ram_key: str):
        await super().remove_object_from_disk_by_id(identifier, ram_key)
        await self._data_svc.create_or_update_everything_adversary()

    async def update_on_disk_object(self, obj: Any, data: dict, ram_key: str, id_property: str, obj_class: type):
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
        if not validator.fullmatch(data['id']) and not self.find_object('abilities', dict(ability_id=data['id'])):
            raise JsonHttpBadRequest(f'Invalid ability ID {data["id"]}. IDs can only contain '
                                     'alphanumeric characters, hyphens, and underscores.')

        # Validate tactic, used for directory creation, lower case if present
        if 'tactic' in data:
            if not isinstance(data['tactic'], str) or not validator.fullmatch(data['tactic']):
                raise JsonHttpBadRequest(f'Invalid ability tactic {data["tactic"]}. Tactics can only contain '
                                         'alphanumeric characters, hyphens, and underscores.')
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
        """The entries of a YAML file. It can be slow, so it does not run on the event loop."""
        content = file.read(MAX_ABILITY_FILE_SIZE + 1)
        cls._check_size(len(content))
        try:
            documents = cls._convert_to_json([document for document in yaml.safe_load_all(content) if document is not None])
        except web.HTTPException:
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
            cls._check_size(size)
            parts.append(part)
        return json.loads(''.join(parts))

    @staticmethod
    def _get_text_of_date(value: Any) -> str:
        if isinstance(value, datetime.date):
            return str(value)
        raise TypeError(f'a value of the kind {type(value).__name__} is not possible')

    @staticmethod
    def _check_size(size: int):
        if size > MAX_ABILITY_FILE_SIZE:
            raise web.HTTPRequestEntityTooLarge(MAX_ABILITY_FILE_SIZE, content_type='application/json', text=JsonHttpErrorSchema.serialize(
                f'The file is too large. The limit is {MAX_ABILITY_FILE_SIZE} bytes, and each use of a part that is used again counts'))

    async def _check_entries(self, entries: list) -> List[dict]:
        """Takes the entries of a file, returns what the file of each ability gets. A refusal names the entry."""
        abilities, size = [], 0
        for number, entry in enumerate(entries, 1):
            await asyncio.sleep(0)  # other requests get their turn
            try:
                if not isinstance(entry, dict):
                    raise ma.ValidationError('An ability has names with values')
                size += self._get_stored_size(entry)
                self._check_size(size)
                abilities.append(await self._get_ability_data(entry))
                continue
            except JsonHttpBadRequest as e:
                reason = json.loads(e.text)['error']
            except ma.ValidationError as e:
                reason = e.messages
            except (AttributeError, LookupError, OSError, TypeError, ValueError) as e:  # the loader needs another kind of value
                self.log.debug('Ability %d of a file cannot be read', number, exc_info=True)
                reason = f'it has a value of a wrong kind ({e})'
            raise JsonHttpBadRequest(f'Ability {number} of the file is refused, so nothing is stored: {reason}')
        return abilities

    @staticmethod
    def _get_stored_size(entry: dict) -> int:
        """About the size of the file that an ability gets. There each name in `linux,darwin` has executors of its own."""
        size = len(json.dumps(dict(entry, platforms=None))) + EMPTY_EXECUTOR_SIZE * len(entry.get('executors') or ())
        for platforms, executors in (entry.get('platforms') or {}).items():
            for names, executor in executors.items():
                size += (platforms.count(',') + 1) * (names.count(',') + 1) * (EMPTY_EXECUTOR_SIZE + len(json.dumps(executor)))
        return size

    async def _get_ability_data(self, entry: dict) -> dict:
        """The data service knows both forms of a file. What it makes of an entry gets the checks of a request."""
        entry = {name: value for name, value in entry.items() if value is not None or name == 'platforms'}
        ability_id = entry.pop('id', None) or entry.pop('ability_id', '')
        schema = ExecutorSchema(exclude=('cleanup', 'parsers'), unknown=ma.EXCLUDE)  # these two have another form in a file
        for executors in entry.get('platforms', {}).values():
            for executor in executors.values():
                errors = schema.validate({name: value for name, value in executor.items() if value is not None})
                if errors:
                    raise ma.ValidationError(errors)
        requirements = entry.pop('requirements', [])
        if not isinstance(requirements, list) or not all(isinstance(each, dict) and each for each in requirements):
            raise ma.ValidationError('The requirements are no list of requirements')
        data = dict(ability_id=str(ability_id),
                    executors=ExecutorSchema(many=True).dump(await self._data_svc.convert_v0_ability_executor(entry)),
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

    @staticmethod
    def _write_files(folder: str, abilities: List[dict]):
        for number, data in enumerate(abilities):
            with open(os.path.join(folder, str(number)), 'wb') as f:
                try:
                    yaml.dump([data], f, encoding='utf-8', sort_keys=False)
                except RecursionError:
                    raise JsonHttpBadRequest(f'Ability {number + 1} of the file has too many levels of lists and objects')

    async def _store_all_or_none(self, folder: str, abilities: List[dict], access: BaseWorld.Access):
        """Move the files of new abilities to their places and load them. If one of them fails, all are taken back."""
        ids = [data['id'] for data in abilities]
        stored = {ability.ability_id for ability in self.find_objects('abilities')}
        self._refuse_ids('exist already', stored.intersection(ids))
        self._refuse_ids('are in the file more than once', {ability_id for ability_id in ids if ids.count(ability_id) > 1})
        moved = []
        try:
            for number, data in enumerate(abilities):
                path = self._create_ability_filepath(data['tactic'], data['id'])
                self._refuse_ids('have a file already', {data['id']} if os.path.exists(path) else ())
                os.replace(os.path.join(folder, str(number)), path)
                moved.append(path)
                await self._data_svc.load_ability_file(path, access)
            stored = {ability.ability_id for ability in self.find_objects('abilities')}
            self._refuse_ids('cannot be loaded, the server log shows the reason', set(ids) - stored)
        except Exception:
            await self._data_svc.remove('abilities', dict(ability_id=tuple(ids)))
            for path in moved:
                os.remove(path)
            raise

    @staticmethod
    def _refuse_ids(reason: str, ids: Any):
        if ids:
            raise JsonHttpBadRequest(f'Nothing is stored. Abilities with these ids {reason}: {", ".join(sorted(ids))}')

    def _create_ability_filepath(self, tactic: str, obj_id: str):
        tactic_dir = os.path.join('data', 'abilities', tactic)
        if not os.path.exists(tactic_dir):
            os.makedirs(tactic_dir)
        return os.path.join(tactic_dir, '%s.yml' % obj_id)

    async def _save_in_tactic_folder(self, file_path: str, data: dict, obj_type: type, access: BaseWorld.Access):
        """Save and reload an ability. Its file moves if the path does not have its tactic."""
        new_path = file_path
        if data.get('tactic') not in file_path:
            new_path = self._create_ability_filepath(data.get('tactic'), data['id'])
        await self._save_and_reload_object(new_path, data, obj_type, access)
        if os.path.exists(file_path) and not os.path.samefile(new_path, file_path):
            os.remove(file_path)

    async def _save_and_reload_object(self, file_path: str, data: dict, obj_type: type, access: BaseWorld.Access):
        """Save an ability to its file and load it from there. If it cannot be loaded, e.g. because of a value of another
        type, the file and the stored abilities are put back as they were."""
        abilities_before = list(self.find_objects('abilities'))
        file_before = None
        if os.path.exists(file_path):
            with open(file_path, 'rb') as f:
                file_before = f.read()
        await self._file_svc.save_file(file_path, yaml.dump([data], encoding='utf-8', sort_keys=False),
                                       '', encrypt=False)
        await self._data_svc.remove('abilities', dict(ability_id=data['id']))
        await self._data_svc.load_ability_file(file_path, access)
        if not self.find_object('abilities', dict(ability_id=data['id'])):
            self._data_svc.ram['abilities'][:] = abilities_before
            if file_before is None:
                os.remove(file_path)
            else:
                with open(file_path, 'wb') as f:
                    f.write(file_before)
            raise JsonHttpBadRequest(f'Ability {data["id"]} cannot be loaded with these values. The server log shows the reason.')
