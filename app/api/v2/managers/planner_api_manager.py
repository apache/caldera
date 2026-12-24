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

from typing import Any

from app.api.v2.managers.base_api_manager import BaseApiManager
from app.api.v2.responses import JsonHttpBadRequest


class PlannerApiManager(BaseApiManager):
    def __init__(self, data_svc, file_svc):
        super().__init__(data_svc=data_svc, file_svc=file_svc)

    async def update_on_disk_object(self, obj: Any, data: dict, ram_key: str, id_property: str, obj_class: type):
        """Two files can have the same id, so the name in the file tells which planner changes. It is stored under its name and needs
        the new one before the file is loaded again."""
        saved = self._get_saved_data(obj, await self._get_existing_object_file_path(obj.planner_id, ram_key))
        planner = self.find_object(ram_key, {id_property: obj.planner_id, 'name': saved.get('name')}) or obj
        self._validate_name(planner, data)
        old_name, planner.name = planner.name, data.get('name', planner.name)
        try:
            await super().update_on_disk_object(planner, data, ram_key, id_property, obj_class)
        except Exception:
            planner.name = old_name
            raise
        return planner

    def _validate_name(self, planner: Any, data: dict):
        """Planners are also looked up by name, so a name stands for one planner."""
        if 'name' not in data or data['name'] == planner.name:
            return
        if not data['name']:
            raise JsonHttpBadRequest(f'Cannot update planner {planner.planner_id} due to missing name')
        if self.find_object('planners', dict(name=data['name'])):
            raise JsonHttpBadRequest(f'Cannot update planner {planner.planner_id}: another planner is named {data["name"]}')
