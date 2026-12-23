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
from app.api.v2.managers.base_api_manager import BaseApiManager
from app.api.v2.responses import JsonHttpConflict, JsonHttpForbidden, JsonHttpInternalServerError, JsonHttpNotFound
from app.service.plugin_svc import PluginChangeFailed, PluginChangeRefused

MAX_REASONS = 20


class PluginApiManager(BaseApiManager):
    def __init__(self, services):
        super().__init__(data_svc=services['data_svc'], file_svc=services['file_svc'])
        self.services = services

    def check_may_change_plugins(self, access: dict) -> None:
        # A plugin runs inside the server that both teams share, so its own access field does not matter here
        if self.Access.RED not in access['access']:
            raise JsonHttpForbidden('Only a red user may change plugins')

    async def switch_plugin(self, name: str, enabled: bool, access: dict) -> dict:
        plugin = self._find_plugin(name, access)
        return await self._change(plugin, self.services['plugin_svc'].switch(plugin, enabled))

    async def reload_plugin(self, name: str, access: dict) -> dict:
        plugin = self._find_plugin(name, access)
        return await self._change(plugin, self.services['plugin_svc'].reload(plugin))

    def _find_plugin(self, name, access):
        self.check_may_change_plugins(access)
        plugin = self.find_object('plugins', dict(name=name))
        if not plugin:
            raise JsonHttpNotFound(f'Plugin not found: {name}')
        return plugin

    async def _change(self, plugin, change):
        try:
            result = await change
        except PluginChangeRefused as e:
            raise JsonHttpConflict(str(e), self._shorten(e.details))
        except PluginChangeFailed as e:
            raise JsonHttpInternalServerError(str(e), dict(self._shorten(e.details), state=plugin.state))
        return dict(plugin.display, **self._shorten(result))

    @staticmethod
    def _shorten(details):
        reasons = details.get('reasons', [])
        if len(reasons) > MAX_REASONS:
            details = dict(details, reasons=[*reasons[:MAX_REASONS], f'and {len(reasons) - MAX_REASONS} more'])
        return details
