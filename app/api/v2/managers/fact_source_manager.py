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
from typing import Any

from app.api.v2.managers.base_api_manager import BaseApiManager
from app.api.v2.responses import JsonHttpBadRequest


class FactSourceApiManager(BaseApiManager):
    def __init__(self, data_svc, file_svc, knowledge_svc):
        super().__init__(data_svc=data_svc, file_svc=file_svc)
        self.knowledge_svc = knowledge_svc

    async def create_on_disk_object(self, data: dict, access: dict, ram_key: str, id_property: str, obj_class: type):
        source_id = data.get(id_property) and self._sanitize_id(data[id_property])
        if source_id and await self._data_svc.is_fact_source_id(source_id, self._get_allowed_from_access(access)):
            raise JsonHttpBadRequest(f'The id is in use already, choose another one for the fact source: {source_id}')
        return await super().create_on_disk_object(data, access, ram_key, id_property, obj_class)

    async def update_on_disk_object(self, obj: Any, data: dict, ram_key: str, id_property: str, obj_class: type):
        with obj.taking_next_facts() if 'facts' in data else contextlib.nullcontext():
            return await super().update_on_disk_object(obj, data, ram_key, id_property, obj_class)

    async def replace_on_disk_object(self, obj: Any, data: dict, ram_key: str, id_property: str):
        with obj.taking_next_facts():
            return await super().replace_on_disk_object(obj, data, ram_key, id_property)
