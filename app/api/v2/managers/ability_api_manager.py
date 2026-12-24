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

import re
import uuid
import os
import yaml

from typing import Any

import marshmallow as ma

from app.api.v2.managers.base_api_manager import BaseApiManager
from app.api.v2.responses import JsonHttpBadRequest
from app.objects.c_ability import AbilitySchema
from app.objects.secondclass.c_requirement import RequirementSchema
from app.utility.base_world import BaseWorld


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
