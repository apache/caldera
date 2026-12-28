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

import json
import re

import aiohttp_apispec
import marshmallow as ma
from aiohttp import web
from aiohttp_security import authorized_userid

from app.api.v2.handlers.base_object_api import BaseObjectApi
from app.api.v2.managers.plugin_api_manager import PluginApiManager
from app.api.v2.responses import JsonHttpBadRequest
from app.api.v2.schemas.base_schemas import BaseGetAllQuerySchema, BaseGetOneQuerySchema
from app.api.v2.schemas.plugin_schemas import PluginChangeResultSchema, PluginDisplaySchema, PluginReloadSchema, PluginUpdateSchema
from app.api.v2.security import require_same_site
from app.objects.c_plugin import Plugin, PluginSchema

PLUGIN_NAME = {'in': 'path', 'name': 'name', 'description': 'The name of the plugin', 'schema': {'type': 'string'}, 'required': 'true'}


def body_of(schema):
    """Describe the body of a request for the API documentation, as an entry of `parameters` in aiohttp_apispec.docs. It checks no request.

    :param schema: the schema class of the body
    :return: dict in the form that the documentation takes
    """
    # Only documents the body: with aiohttp_apispec.request_schema it would be checked before the access of the caller
    return {'in': 'body', 'name': 'body', 'schema': schema, 'required': True}


class PluginApi(BaseObjectApi):
    """The routes /api/v2/plugins: list the plugins, show one, turn it on or off, and reload it."""

    def __init__(self, services):
        """Connect the plugin pages to the login, the stored plugins and the plugin service.

        :param services: the services of the server by name; auth_svc, data_svc, file_svc and plugin_svc are used
        """
        super().__init__(description='plugins', obj_class=Plugin, schema=PluginSchema, ram_key='plugins',
                         id_property='name', auth_svc=services['auth_svc'])
        self._api_manager = PluginApiManager(services)

    def add_routes(self, app: web.Application):
        """Add the routes of the plugins to app, the web application of /api/v2."""
        router = app.router
        router.add_get('/plugins', self.get_plugins)
        router.add_get('/plugins/{name}', self.get_plugin_by_name)
        router.add_patch('/plugins/{name}', self.update_plugin)
        router.add_post('/plugins/{name}/reload', self.reload_plugin)

    @aiohttp_apispec.docs(tags=['plugins'],
                          summary='Retrieve all plugins',
                          description='Returns a list of all available plugins in the system, with their description, address and state. '
                          'Supply fields from the `PluginDisplaySchema` to the include and exclude fields of the '
                          '`BaseGetAllQuerySchema` in the query string to choose the fields of the answer.')
    @aiohttp_apispec.querystring_schema(BaseGetAllQuerySchema)
    @aiohttp_apispec.response_schema(PluginDisplaySchema(many=True, partial=True),
                                     description='Returns a list in `PluginDisplaySchema` format of all available plugins in the system.')
    async def get_plugins(self, request: web.Request):
        """Answer with a list of the plugins that the caller may see. The query of request can have `sort`, `include` and `exclude`."""
        plugins = await self.get_all_objects(request)
        return web.json_response(plugins)

    @aiohttp_apispec.docs(tags=['plugins'],
                          summary='Retrieve plugin by name',
                          description='If plugin was found with a matching name, an object containing information about the plugin is returned.',
                          parameters=[PLUGIN_NAME])
    @aiohttp_apispec.querystring_schema(BaseGetOneQuerySchema)
    @aiohttp_apispec.response_schema(PluginDisplaySchema(partial=True),
                                     description='Returns a plugin in `PluginDisplaySchema` format with the requested name, if it exists.')
    async def get_plugin_by_name(self, request: web.Request):
        """Answer with one plugin.

        :param request: the request, with the name of the plugin in its address, and `include` and `exclude` in its query
        :return: json response with the plugin
        :raises JsonHttpNotFound: there is no plugin with this name
        :raises JsonHttpForbidden: the caller may not see it
        """
        plugin = await self.get_object(request)
        return web.json_response(plugin)

    @aiohttp_apispec.docs(tags=['plugins'],
                          summary='Turn a plugin on or off',
                          description='Turns a plugin on or off while the server runs, and saves the choice for the next start. Only the '
                          'choice is saved when `live` of the plugin does not list the change; `state` is then `needs_restart` and '
                          '`reasons` says why. It also names each file or folder of the plugin that could not be loaded completely when the plugin '
                          'was turned on. `not_loaded` names the objects of the plugin that were left out, because something '
                          'that you cannot see has their id. For red users only. A plugin that is in use is not turned off (409). One that does not '
                          'list `on` and that the settings file did not name is not turned on (409): its start may install software.',
                          parameters=[PLUGIN_NAME, body_of(PluginUpdateSchema)])
    @aiohttp_apispec.response_schema(PluginChangeResultSchema, 200, description='The plugin after the change.')
    async def update_plugin(self, request: web.Request):
        """Turn a plugin on or off, for red users. The answer has the form of PluginChangeResultSchema.

        :param request: the request, with the name of the plugin in its address and `enabled` in its body
        :return: json response with the plugin after the change
        :raises JsonHttpForbidden: the caller may not change plugins
        :raises JsonHttpNotFound: there is no plugin with this name
        :raises JsonHttpConflict: the change is refused, for example because the plugin is in use; nothing was changed
        :raises JsonHttpInternalServerError: the change was tried and failed
        """
        return await self._change_plugin(request, 'change', PluginUpdateSchema())

    @aiohttp_apispec.docs(tags=['plugins'],
                          summary='Reload a plugin',
                          description='Turns a plugin off and on again with the code that is on disk now, while the server runs. When the '
                          'new code does not start, the old code is started again (500). `reasons` names each file or folder of the plugin that '
                          'could not be loaded completely. For red users only. A plugin that is in use, or '
                          'whose `live` does not list `reload`, is not touched (409).',
                          parameters=[PLUGIN_NAME, body_of(PluginReloadSchema)])
    @aiohttp_apispec.response_schema(PluginChangeResultSchema, 200, description='The plugin after the reload.')
    async def reload_plugin(self, request: web.Request):
        """Turn a plugin off and on again with the code that is on the disk now, for red users. The answer has the form of PluginChangeResultSchema.

        :param request: the request, with the name of the plugin in its address and an empty object as its body
        :return: json response with the plugin after the reload
        :raises JsonHttpForbidden: the caller may not change plugins
        :raises JsonHttpNotFound: there is no plugin with this name
        :raises JsonHttpConflict: the reload is refused, for example because the plugin is in use; nothing was changed
        :raises JsonHttpInternalServerError: the reload was tried and failed
        """
        return await self._change_plugin(request, 'reload', PluginReloadSchema())

    async def _change_plugin(self, request, action, schema):
        """Do what update_plugin and reload_plugin have in common: check the caller and the body, change the plugin and log the result.

        :param request: the request, with the name of the plugin in its address
        :param action: 'reload', or 'change' to turn the plugin on or off as `enabled` in the body says
        :param schema: schema instance that checks the body
        :return: json response with the plugin after the change
        :raises Exception: whatever refused or stopped the change, after it was logged
        """
        name, access = request.match_info['name'], {'access': ()}
        try:
            access = await self._get_access_to_change(request)
            self._api_manager.check_may_change_plugins(access)
            require_same_site(request)
            data = schema.load(await self._read_json(request))
            if action == 'reload':
                plugin = await self._api_manager.reload_plugin(name, access)
            else:
                action = 'on' if data['enabled'] else 'off'
                plugin = await self._api_manager.switch_plugin(name, data['enabled'], access)
        except Exception as e:
            await self._log_change(request, access, action, e)
            raise
        await self._log_change(request, access, action)
        return web.json_response(plugin)

    async def _get_access_to_change(self, request):
        """Return the access of the caller of this request as {'access': (...)}.

        It is empty for a user in a group that core does not know, who is then refused like anybody without red access.
        """
        try:
            return await self.get_request_permissions(request)
        except KeyError:  # a user in a group that core does not know
            return {'access': ()}

    @staticmethod
    async def _read_json(request):
        """Return the parsed json body of the request. A body that cannot be read as json raises JsonHttpBadRequest."""
        try:
            return await request.json()
        except (ValueError, LookupError, RecursionError):  # not json, not text, an unknown charset, or nested too deep
            raise JsonHttpBadRequest('Unexpected error occurred while parsing json')

    async def _log_change(self, request, access, action, error=None):
        """Write one line to the server log about a plugin change: who asked, from where, for which plugin, and how it ended.

        :param request: the request, for the user, the sender and the name of the plugin
        :param access: access of the caller; names the team when the request came with an API key and not from a user
        :param action: 'on', 'off', 'reload' or 'change', as the line shows it
        :param error: what ended the change, or None if it was done. A refusal is logged as a warning, a failure of the server as an error
        """
        user = await authorized_userid(request)
        if not user:
            team = next((a.name.lower() for a in access['access'] if a is not self._api_manager.Access.APP), 'unknown')
        # The server's log reads square brackets as formatting, and a line break would look like a second entry
        who, sender, plugin = (re.sub(r'[^A-Za-z0-9_.:@-]', '?', str(value))[:64] for value in (
            f'user:{user}' if user else f'key:{team}', request.remote, request.match_info['name']))
        entry = f'Plugin change: who={who} from={sender} plugin={plugin} action={action}'
        if error is None:
            self.log.info('%s result=done', entry)
        elif isinstance(error, ma.ValidationError) or getattr(error, 'status', 500) < 500:
            self.log.warning('%s result=refused reason=%s', entry, self._reason_of(error))
        else:
            self.log.error('%s result=failed reason=%s', entry, self._reason_of(error))

    @staticmethod
    def _reason_of(error):
        """Return why error ended a change, for one line of the log: the message of an HTTP error, else the name of its class.

        The text has at most 120 characters, and '?' stands for each unusual one.
        """
        reason = type(error).__name__
        if isinstance(error, web.HTTPException):
            reason = json.loads(error.text)['error'] if error.content_type == 'application/json' else error.reason
        return re.sub(r'[^A-Za-z0-9_.:@ -]', '?', reason)[:120]
