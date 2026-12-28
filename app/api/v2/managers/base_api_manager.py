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

import contextlib
import copy
import logging
import os
import re
import uuid
import yaml

from marshmallow.schema import SchemaMeta
from typing import Any, Iterator, List
from base64 import b64encode, b64decode

from app.api.v2.errors import DataValidationError
from app.api.v2.responses import JsonHttpBadRequest, JsonHttpForbidden, JsonHttpInternalServerError
from app.objects.c_ability import Ability
from app.objects.secondclass.c_link import Link
from app.utility.base_world import BaseWorld
from app.utility.object_files import FILE_TYPE, can_be_file_name, find_object_file, holds_object


DEFAULT_LOGGER_NAME = 'rest_api_manager'


class BaseApiManager(BaseWorld):
    """What the managers behind the /api/v2 handlers share: they find, show, create, change and delete objects, in memory and in their files."""

    def __init__(self, data_svc, file_svc, logger=None):
        self._data_svc = data_svc
        self._file_svc = file_svc
        self._log = logger or self._create_default_logger()

    @property
    def log(self):
        return self._log

    def find_objects(self, ram_key: str, search: dict = None):
        """Find objects matching the given criteria"""
        for obj in self._data_svc.ram[ram_key]:
            if not search or obj.match(search):
                yield obj

    def find_object(self, ram_key: str, search: dict = None):
        for obj in self.find_objects(ram_key, search):
            return obj

    def find_and_dump_objects(self, ram_key: str, search: dict = None, sort: str = None, include: List[str] = None,
                              exclude: List[str] = None):
        matched_objs = []
        for obj in self.find_objects(ram_key, search):
            dumped_obj = self.dump_object_with_filters(obj, include, exclude)
            matched_objs.append(dumped_obj)
        sorted_objs = sorted(matched_objs, key=lambda p: p.get(sort, 0))
        if sorted_objs and sort in sorted_objs[0]:
            return sorted(sorted_objs,
                          key=lambda x: 0 if x[sort] == self._data_svc.get_config(f"objects.{ram_key}.default") else 1)
        return sorted_objs

    @classmethod
    def dump_object_with_filters(cls, obj: Any, include: List[str] = None, exclude: List[str] = None) -> dict:
        """Show the wanted fields of a stored object.

        :param obj: an object with `display`
        :param include: the names of the fields to show; None or empty for all
        :param exclude: the names of the fields to leave out, also if `include` has them
        :return: dict of the fields
        """
        return cls.filter_fields(obj.display, include, exclude)

    @staticmethod
    def filter_fields(dumped: dict, include: List[str] = None, exclude: List[str] = None) -> dict:
        """Keep the wanted fields of an object that is a dict already.

        :param dumped: the fields of the object; the others are removed from it
        :param include: the names of the fields to keep; None or empty for all
        :param exclude: the names of the fields to leave out, also if `include` has them
        :return: the same dict
        """
        if include:
            exclude_attributes = list(set(dumped.keys()) - set(include))
            exclude = set(exclude + exclude_attributes) if exclude else exclude_attributes
        if exclude:
            for exclude_attribute in exclude:
                dumped.pop(exclude_attribute, None)
        return dumped

    def create_object_from_schema(self, schema: SchemaMeta, data: dict, access: BaseWorld.Access):
        obj_schema = schema()
        obj = obj_schema.load(data)
        obj.access = self._get_allowed_from_access(access)
        return obj.store(self._data_svc.ram)

    async def create_on_disk_object(self, data: dict, access: dict, ram_key: str, id_property: str, obj_class: type):
        """Create an object: save its data as a YAML file in the folder data, and load it from there.

        :param data: the fields of the object; it gets an id if it has none, and characters that an id may not have are taken out
        :param access: the access of the caller as {'access': (...)}; it decides which team the object belongs to
        :param ram_key: the kind of the object, such as 'abilities'
        :param id_property: the name of the field that has the id
        :param obj_class: the class of the object
        :return: the stored object
        :raises JsonHttpBadRequest: an object of this kind has the id already
        :raises DataValidationError: the id is no text, or cannot be the name of a file
        :raises JsonHttpInternalServerError: the file cannot be written
        """
        obj_id = data.get(id_property) or str(uuid.uuid4())
        obj_id = self._sanitize_id(obj_id)
        data[id_property] = obj_id
        if self.find_object(ram_key, {id_property: obj_id}):
            raise JsonHttpBadRequest(f'An object of the {ram_key} with given id already exists: {obj_id}')

        file_path = await self._get_new_object_file_path(data[id_property], ram_key)
        allowed = self._get_allowed_from_access(access)
        await self._save_and_reload_object(file_path, data, obj_class, allowed)
        return next(self.find_objects(ram_key, {id_property: obj_id}))

    def _get_allowed_from_access(self, access) -> BaseWorld.Access:
        if self._data_svc.Access.HIDDEN in access['access']:
            return self._data_svc.Access.HIDDEN
        elif self._data_svc.Access.BLUE in access['access']:
            return self._data_svc.Access.BLUE
        else:
            return self._data_svc.Access.RED

    def find_and_update_object(self, ram_key: str, data: dict, search: dict = None):
        for obj in self.find_objects(ram_key, search):
            new_obj = self.update_object(obj, data)
            return new_obj

    def update_object(self, obj: Any, data: dict):
        """Change some fields of an object in memory. Its class decides in store() which fields of a stored object can change.

        :param obj: the stored object
        :param data: the new values by the name of the field; fields that are only shown are ignored
        :return: the stored object
        """
        dumped_obj = obj.schema.dump(obj)
        dumped_obj.update(self._filter_loadable_fields(data, type(obj)))
        return self.replace_object(obj, dumped_obj)

    def replace_object(self, obj: Any, data: dict):
        new_obj = obj.schema.load(data)
        return new_obj.store(self._data_svc.ram)

    async def find_and_update_on_disk_object(self, data: dict, search: dict, ram_key: str, id_property: str, obj_class: type):
        for obj in self.find_objects(ram_key, search):
            new_obj = await self.update_on_disk_object(obj, data, ram_key, id_property, obj_class)
            return new_obj

    async def update_on_disk_object(self, obj: Any, data: dict, ram_key: str, id_property: str, obj_class: type):
        """Change some fields of an object in its file, and load it from there.

        :param obj: the stored object; without a file its data comes from memory
        :param data: the new values by the name of the field; fields that are only shown are ignored
        :param ram_key: the kind of the object, such as 'abilities'
        :param id_property: the name of the field that has the id
        :param obj_class: the class of the object
        :return: the stored object
        :raises JsonHttpInternalServerError: the file cannot be written
        """
        obj_id = getattr(obj, id_property)
        file_path = await self._get_existing_object_file_path(obj_id, ram_key)

        existing_obj_data = self._get_saved_data(obj, file_path)
        existing_obj_data.update(self._filter_loadable_fields(data, obj_class))

        await self._save_and_reload_object(file_path, existing_obj_data, obj_class, obj.access)
        return next(self.find_objects(ram_key, {id_property: obj_id}))

    def _get_saved_data(self, obj: Any, file_path: str) -> dict:
        """The data in the file of an object. An object that the server makes itself has no file until somebody changes it, so
        its data comes from memory."""
        try:
            return obj.convert_file_data(dict(self.strip_yml(file_path)[0]))
        except FileNotFoundError:
            schema = obj.load_schema or obj.schema
            loadable_keys = {field.data_key or name for name, field in schema.load_fields.items()}
            return {k: v for k, v in schema.dump(obj).items() if k in loadable_keys}

    @staticmethod
    def _filter_loadable_fields(data: dict, obj_class: type) -> dict:
        """Drop any key that the object's own schema does not treat as loadable
        (i.e. fields declared dump_only), before it can be merged into that
        object's existing representation -- on disk or in memory. This keeps
        a client from using a create/update request to set a field that's
        only meant to be read back, never written -- e.g. Planner.module.
        """
        loadable_keys = {
            field.data_key or name
            for name, field in obj_class.schema.fields.items()
            if not field.dump_only
        }
        return {k: v for k, v in data.items() if k in loadable_keys}

    async def replace_on_disk_object(self, obj: Any, data: dict, ram_key: str, id_property: str):
        obj_id = getattr(obj, id_property)
        file_path = await self._get_existing_object_file_path(obj_id, ram_key)

        await self._save_and_reload_object(file_path, data, type(obj), obj.access)
        return next(self.find_objects(ram_key, {id_property: obj_id}))

    async def remove_object_from_memory_by_id(self, identifier: str, ram_key: str, id_property: str):
        await self._data_svc.remove(ram_key, {id_property: identifier})

    async def remove_object_from_disk_by_id(self, identifier: str, ram_key: str):
        """Remove the file of an object, and any other one of this name: each start loads all of them, also from the plugins."""
        while file_path := await find_object_file(self._file_svc, identifier, ram_key):
            self._remove_file(file_path)
        # A disk that ignores upper and lower case opens a file by a name that is not in its folder's list. That file
        # can belong to another object, so its content decides.
        path = os.path.join('data', ram_key, f'{identifier}.yml')
        if os.path.exists(path) and holds_object(path, identifier):
            self._remove_file(path)

    def _remove_file(self, path: str):
        """Delete the file at this path. If the disk refuses, JsonHttpInternalServerError names the file and the reason."""
        with self._explain_file_errors(path):
            os.remove(path)

    async def _save_file(self, path: str, content: bytes):
        """Write content, unencrypted, to the file at this path. If the disk refuses, JsonHttpInternalServerError names the file and the reason."""
        with self._explain_file_errors(path):
            await self._file_svc.save_file(path, content, '', encrypt=False)

    @contextlib.contextmanager
    def _explain_file_errors(self, path: str) -> Iterator[None]:
        """Let the answer say which file the server cannot change, and why, and not only that there is an error."""
        try:
            yield
        except OSError as e:
            self.log.error('Cannot change %s: %s', path, e)
            raise JsonHttpInternalServerError(f'The server cannot change the file {path}: {e.strerror or e}') from e

    @staticmethod
    def _sanitize_id(obj_id) -> str:
        '''Removes any non-alphanumeric characters and non-hyphen/underscore.'''
        if not isinstance(obj_id, str):
            raise DataValidationError(message=f'Invalid id type: expected str, got {type(obj_id).__name__}', name='id', value=obj_id)
        original_id = obj_id
        obj_id = re.sub(r'[^a-zA-Z0-9_-]', '', obj_id)
        if not obj_id:
            raise DataValidationError(message=f"Invalid id: {obj_id!r}", name='id', value=obj_id)
        BaseApiManager._check_file_name(obj_id)
        if original_id != obj_id:
            logging.getLogger(DEFAULT_LOGGER_NAME).warning(f"Sanitized ID: {obj_id}")
        return obj_id

    @staticmethod
    async def _get_new_object_file_path(identifier: str, ram_key: str) -> str:
        """Create file path for new object"""
        identifier = BaseApiManager._sanitize_id(identifier)
        return os.path.join('data', ram_key, f'{identifier}.yml')

    async def _get_existing_object_file_path(self, identifier: str, ram_key: str) -> str:
        """Find file path for existing object (by id). The file is named after the id as it is, also when an earlier
        version has saved it with characters that the id of a new object may not have."""
        file_path = await find_object_file(self._file_svc, identifier, ram_key)
        if not file_path:
            self._check_file_name(identifier)
            file_path = os.path.join('data', ram_key, f'{identifier}.yml')
        return file_path

    @staticmethod
    def _check_file_name(obj_id: str):
        """Raise DataValidationError if no file can be named after obj_id, for example because it is too long."""
        if not can_be_file_name(obj_id + FILE_TYPE):
            raise DataValidationError(message='Invalid id: it cannot be the name of a file, for example because it is too long', name='id', value=obj_id)

    async def _save_and_reload_object(self, file_path: str, data: dict, obj_type: type, access: BaseWorld.Access):
        """Save data as YAML and reload from disk into memory. The file stays as it is if the new one could not be loaded."""
        content = self._to_yaml(data)
        obj_type.load(copy.deepcopy(data))
        await self._save_file(file_path, content)
        await self._data_svc.load_yaml_file(obj_type, file_path, access)

    @staticmethod
    def _read_new_command(link: Link, data: dict) -> str | None:
        """The command in a request to change a link, None if it has none or the one that the link has. Once an agent has collected the
        command, another text would not be what runs, so it is refused."""
        command = data.get('command', link.raw_command)
        if command == link.raw_command:
            return None
        if not command:
            raise JsonHttpBadRequest(f'Cannot update link {link.id}: the command is empty.')
        if link.collect:
            raise JsonHttpForbidden(f'Cannot change the command of link {link.id}: the agent has collected it already.')
        return command

    def _change_command(self, link: Link, command: str, ability: Ability = None):
        """Change the command of a link in each place that shows it. Others may use its ability and its executor, so the link gets copies.

        :param ability: The one that the link shows from now on. Without it the link keeps its own
        """
        encoded_command, executor = self._encode_string(command), copy.copy(link.executor)
        executor.command = command
        link.ability = (ability or link.ability).with_executor(executor)
        link.executor, link.command, link.plaintext_command = executor, encoded_command, encoded_command

    @staticmethod
    def _to_yaml(data: Any) -> bytes:
        """The content of a data file. The fields that a schema does not know are in it too, so they can have any depth."""
        try:
            return yaml.dump(data, encoding='utf-8', sort_keys=False)
        except RecursionError:
            raise JsonHttpBadRequest('This has too many levels of lists and objects')

    @staticmethod
    def _create_default_logger():
        return logging.getLogger(DEFAULT_LOGGER_NAME)

    @staticmethod
    def _encode_string(s):
        return str(b64encode(s.encode()), 'utf-8')

    @staticmethod
    def _decode_string(s):
        return str(b64decode(s), 'utf-8')
