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

import aiohttp_apispec
from aiohttp import web

from app.api.v2.handlers.base_api import BaseApi
from app.api.v2.responses import JsonHttpForbidden, JsonHttpNotFound
from app.api.v2.schemas.config_schemas import ConfigUpdateSchema, AgentConfigUpdateSchema
from app.api.v2.managers.config_api_manager import (
    CHANGEABLE_CONFIG_PROPS, ConfigApiManager, ConfigNotFound, ConfigUpdateNotAllowed
)


class ConfigApi(BaseApi):
    def __init__(self, services):
        super().__init__(auth_svc=services['auth_svc'])
        self._api_manager = ConfigApiManager(data_svc=services['data_svc'], file_svc=services['file_svc'])

    def add_routes(self, app: web.Application):
        router = app.router
        router.add_get('/config/{name}', self.get_config_with_name)
        router.add_patch('/config/main', self.update_main_config)
        router.add_patch('/config/agents', self.update_agents_config)

    @aiohttp_apispec.docs(tags=['config'], summary='Retrieve Config',
                          parameters=[{
                              'in': 'path',
                              'name': 'name',
                              'schema': {'type': 'string'},
                              'required': 'true',
                              'description': 'Name of the configuration file to be retrieved.'
                          }],
                          description='Retrieves configuration by name, as specified by {name} in the request url.')
    async def get_config_with_name(self, request):
        config_name = request.match_info['name']

        try:
            config = self._api_manager.get_filtered_config(config_name)
        except ConfigNotFound:
            raise JsonHttpNotFound(f'Config not found: {config_name}')
        return web.json_response(config)

    @aiohttp_apispec.docs(tags=['config'], summary='Update Agent Config',
                          description='Use fields from the AgentConfigUpdateSchema in the request body to '
                                      'update the Agent Configuration file. You can add and remove the abilities you '
                                      'can see. An ability of another team stays in its list.')
    @aiohttp_apispec.request_schema(AgentConfigUpdateSchema)
    @aiohttp_apispec.response_schema(AgentConfigUpdateSchema,
                                     description='The response consists of data from the Agent configuration file '
                                                 'dumped in the AgentConfigUpdateSchema format.')
    async def update_agents_config(self, request):
        schema = AgentConfigUpdateSchema()
        data = await self.parse_json_body(request, schema)
        access = await self.get_request_permissions(request)

        await self._api_manager.update_global_agent_config(access, **data)
        agents_config = self._api_manager.get_filtered_config('agents')
        return web.json_response(schema.dump(agents_config))

    @aiohttp_apispec.docs(tags=['config'], summary='Update Main Config',
                          description='Use fields from the ConfigUpdateSchema in the request body to '
                                      'update the main configuration file. "prop" is plugin, with the name of a plugin '
                                      'to enable, or one of these settings: ' + ', '.join(CHANGEABLE_CONFIG_PROPS) + '. '
                                      'The server uses new values of ability_refresh, app.contact.http, '
                                      'objects.planners.default and reachable_host_traits at once, and the others after '
                                      'a restart. Commands, agents built from now on and web pages have the new app.contact '
                                      'values at once. reachable_host_traits takes names with commas between them, and '
                                      'app.contact.websocket an IP address of this server with a port. A value the server '
                                      'cannot use is answered with 400. Every other setting, and one that is not in the '
                                      'configuration, is answered with 403: change it in the configuration file while the '
                                      'server is stopped.')
    @aiohttp_apispec.request_schema(ConfigUpdateSchema)
    async def update_main_config(self, request):
        data = await self.parse_json_body(
            request,
            schema=ConfigUpdateSchema()
        )

        try:
            self._api_manager.update_main_config(
                prop=data['prop'],
                value=data['value']
            )
        except ConfigUpdateNotAllowed as ex:
            raise JsonHttpForbidden(
                error='Update not allowed',
                details={'property': ex.property}
            )

        return web.json_response(self._api_manager.get_filtered_config('main'))
