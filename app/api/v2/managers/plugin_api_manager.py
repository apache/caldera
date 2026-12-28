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
    """Turns plugins on and off and reloads them for the routes below /api/v2/plugins, and makes HTTP errors of what the plugin service refuses."""

    def __init__(self, services):
        """Keep the services of the server by name: data_svc has the plugins, plugin_svc changes them."""
        super().__init__(data_svc=services['data_svc'], file_svc=services['file_svc'])
        self.services = services

    def check_may_change_plugins(self, access: dict) -> None:
        """Refuse a caller who may not change plugins.

        :param access: access of the caller
        :raises JsonHttpForbidden: the caller is not a red user
        """
        # A plugin runs inside the server that both teams share, so its own access field does not matter here
        if self.Access.RED not in access['access']:
            raise JsonHttpForbidden('Only a red user may change plugins')

    async def switch_plugin(self, name: str, enabled: bool, access: dict) -> dict:
        """Turn a plugin on or off while the server runs, and save the choice.

        :param name: name of the plugin
        :param enabled: True to turn it on, False to turn it off
        :param access: access of the caller
        :return: the plugin as users see it, with 'saved', 'reasons' and, if objects of it were left out, 'not_loaded'
        :raises JsonHttpForbidden: the caller is not a red user
        :raises JsonHttpNotFound: there is no such plugin
        :raises JsonHttpConflict: the change is not possible now
        :raises JsonHttpInternalServerError: the change was tried and failed
        """
        plugin = self._find_plugin(name, access)
        return await self._change(plugin, self.services['plugin_svc'].switch(plugin, enabled))

    async def reload_plugin(self, name: str, access: dict) -> dict:
        """Stop a plugin and start it again with the code that is on disk now.

        :param name: name of the plugin
        :param access: access of the caller
        :return: the plugin as users see it, with 'saved', 'reasons' and, if objects of it were left out, 'not_loaded'
        :raises JsonHttpForbidden: the caller is not a red user
        :raises JsonHttpNotFound: there is no such plugin
        :raises JsonHttpConflict: the reload is not possible now
        :raises JsonHttpInternalServerError: the new code could not be started
        """
        plugin = self._find_plugin(name, access)
        return await self._change(plugin, self.services['plugin_svc'].reload(plugin))

    def _find_plugin(self, name, access):
        """Return the plugin with this name for a caller who wants to change it. JsonHttpForbidden if access has no red access, JsonHttpNotFound if there is no such plugin."""
        self.check_may_change_plugins(access)
        plugin = self.find_object('plugins', dict(name=name))
        if not plugin:
            raise JsonHttpNotFound(f'Plugin not found: {name}')
        return plugin

    async def _change(self, plugin, change):
        """Wait for a change of a plugin and turn its result, or its error, into what the API answers.

        :param plugin: the plugin that changes
        :param change: the running call of the plugin service, which returns a dictionary
        :return: the fields of the plugin as the API shows them, with the result of the change; long lists are shortened
        :raises JsonHttpConflict: the plugin service refused, and nothing was touched
        :raises JsonHttpInternalServerError: the change failed; the details include the state of the plugin now
        """
        try:
            result = await change
        except PluginChangeRefused as e:
            raise JsonHttpConflict(str(e), self._shorten(e.details))
        except PluginChangeFailed as e:
            raise JsonHttpInternalServerError(str(e), dict(self._shorten(e.details), state=plugin.state))
        return dict(plugin.display, **self._shorten(result))

    @staticmethod
    def _shorten(details):
        """Return a copy of details, a dictionary for the answer, in which a list keeps its first MAX_REASONS entries and then says how many more there are."""
        return {key: [*value[:MAX_REASONS], f'and {len(value) - MAX_REASONS} more'] if isinstance(value, list) and len(value) > MAX_REASONS
                else value for key, value in details.items()}
