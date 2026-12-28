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

from app.api.v2.handlers.base_object_api import BaseObjectApi
from app.api.v2.managers.agent_api_manager import AgentApiManager
from app.api.v2.schemas.agent_link_schemas import AgentLinkRequestSchema
from app.api.v2.schemas.deploy_command_schemas import DeployCommandsSchema
from app.api.v2.schemas.base_schemas import BaseGetAllQuerySchema, BaseGetOneQuerySchema
from app.api.v2.schemas.link_result_schema import LinkResultSchema
from app.objects.c_agent import Agent, AgentSchema
from app.objects.secondclass.c_link import LinkSchema

PAW_AND_LINK_ID = [dict(name=name, description=description, schema=dict(type='string'), required='true', **{'in': 'path'})
                   for name, description in (('paw', 'ID (paw) of the agent that got the command'), ('link_id', 'ID of the link'))]


class AgentApi(BaseObjectApi):
    """Serves `/api/v2/agents`, with the commands that agents get without an operation, and `/api/v2/deploy_commands`."""

    def __init__(self, services):
        """Serves the agent endpoints of the API with the managers behind them.

        :param services: services of the server by name; needs auth_svc, data_svc and file_svc, uses rest_svc and planning_svc if they are there
        """
        super().__init__(description='agent', obj_class=Agent, schema=AgentSchema, ram_key='agents',
                         id_property='paw', auth_svc=services['auth_svc'])
        self._api_manager = AgentApiManager(data_svc=services['data_svc'], file_svc=services['file_svc'],
                                            rest_svc=services.get('rest_svc'), planning_svc=services.get('planning_svc'))

    def add_routes(self, app: web.Application):
        """Register the addresses for agents, for their links and for deploy commands with app, the application of `/api/v2`."""
        router = app.router
        router.add_get('/agents', self.get_agents)
        router.add_get('/agents/{paw}', self.get_agent_by_id)
        router.add_post('/agents', self.create_agent)
        router.add_post('/agents/kill/{paw}', self.kill_agent)
        router.add_patch('/agents/{paw}', self.update_agent)
        router.add_put('/agents/{paw}', self.create_or_update_agent)
        router.add_delete('/agents/{paw}', self.delete_agent)
        router.add_post('/agents/{paw}/links', self.create_agent_links)
        router.add_get('/agents/{paw}/links/{link_id}/result', self.get_agent_link_result)
        router.add_patch('/agents/{paw}/links/{link_id}', self.update_agent_link)

        router.add_get('/deploy_commands', self.get_deploy_commands)
        router.add_get('/deploy_commands/{ability_id}', self.get_deploy_commands_for_ability)

    @aiohttp_apispec.docs(tags=['agents'],
                          summary="Retrieves all agents",
                          description="Retrieves all stored agents.")
    @aiohttp_apispec.querystring_schema(BaseGetAllQuerySchema)
    @aiohttp_apispec.response_schema(AgentSchema(many=True, partial=True),
                                     description="Returns a list of all agents.")
    async def get_agents(self, request: web.Request):
        agents = await self.get_all_objects(request)
        return web.json_response(agents)

    @aiohttp_apispec.docs(tags=['agents'],
                          summary="Retrieve Agent by paw",
                          description="Retrieve information about a specific agent using its ID (paw). Use "
                                      "the paw field in the URL to specify matching criteria for the agent to "
                                      "obtain information about.",
                          parameters=[{
                              'in': 'path',
                              'name': 'paw',
                              'schema': {'type': 'string'},
                              'required': 'true',
                              'description': 'ID of the Agent to retrieve information about'
                          }])
    @aiohttp_apispec.querystring_schema(BaseGetOneQuerySchema)
    @aiohttp_apispec.response_schema(AgentSchema(partial=True), description="Returns JSON response with "
                                                                            "specified Agent")
    async def get_agent_by_id(self, request: web.Request):
        agent = await self.get_object(request)
        return web.json_response(agent)

    @aiohttp_apispec.docs(tags=['agents'],
                          summary="Create a new agent",
                          description="Creates a new agent using the format from 'AgentSchema'.")
    @aiohttp_apispec.request_schema(AgentSchema)
    @aiohttp_apispec.response_schema(AgentSchema, description="Returns a single agent in 'AgentSchema' format")
    async def create_agent(self, request: web.Request):
        agent = await self.create_object(request)
        return web.json_response(agent.display)

    @aiohttp_apispec.docs(tags=['agents'],
                          summary="Kills an agent",
                          description="Marks an agent to stop after the next beacon.")
    async def kill_agent(self, request: web.Request):
        """Tell an agent to stop. It does so after its next beacon, and stays in the list of agents.

        :param request: its path has the paw of the agent
        :return: JSON response that says 'Ok'
        :raises JsonHttpNotFound: the caller has no agent with this paw
        """
        target_paw = request.match_info.get('paw')
        access = await self.get_request_permissions(request)
        kill_resp = await self._api_manager.kill_agent(target_paw, access)
        return web.json_response(kill_resp)

    @aiohttp_apispec.docs(tags=['agents'],
                          summary="Update an Agent",
                          description="Update the attributes of a specific Agent using its ID (paw). Use the paw "
                                      "field in the URL to specify matching criteria and the fields from the "
                                      "AgentSchema in the request body to specify updated field values.",
                          parameters=[{
                              'in': 'path',
                              'name': 'paw',
                              'schema': {'type': 'string'},
                              'required': 'true',
                              'description': 'ID of the Agent to update'
                          }])
    @aiohttp_apispec.request_schema(AgentSchema(partial=True, only=Agent.SETTINGS))
    @aiohttp_apispec.response_schema(AgentSchema, description="Returns JSON response with updated Agent fields")
    async def update_agent(self, request: web.Request):
        """Change the settings of an agent that a user may set, see Agent.SETTINGS.

        :param request: its path has the paw of the agent, its JSON body the new values
        :return: JSON response with the agent
        :raises JsonHttpNotFound: the caller has no agent with this paw
        """
        agent = await self.update_object(request)
        return web.json_response(agent.display)

    @aiohttp_apispec.docs(tags=['agents'],
                          summary="Create or Update an Agent",
                          description="Update an agent, or if a existing agent match cannot be found, "
                                      "create one. Use the paw field in the URL to specify matching "
                                      "criteria and the fields from the AgentSchema in the request body"
                                      " to specify new field values. Of an agent that exists only "
                                      f"{', '.join(Agent.SETTINGS[:-1])} and {Agent.SETTINGS[-1]} are saved. The other "
                                      "fields are ignored, because the agent reports them itself.",
                          parameters=[{
                              'in': 'path',
                              'name': 'paw',
                              'schema': {'type': 'string'},
                              'required': 'true',
                              'description': 'paw of the Agent to be retrieved'
                          }])
    @aiohttp_apispec.request_schema(AgentSchema(partial=True))
    @aiohttp_apispec.response_schema(AgentSchema, description="Json dictionary representation of the created or "
                                                              "updated Agent")
    async def create_or_update_agent(self, request: web.Request):
        """Add an agent, or change the settings of a stored one, see Agent.SETTINGS. Other fields of a stored agent stay as they are.

        :param request: its path has the paw of the agent, its JSON body fields of AgentSchema
        :return: JSON response with the agent
        :raises JsonHttpForbidden: the caller has no access to the stored agent
        """
        agent = await self.create_or_update_object(request)
        return web.json_response(agent.display)

    @aiohttp_apispec.docs(tags=['agents'],
                          summary="Delete an Agent",
                          description="Delete an agent. Use the paw field in the URL to specify matching "
                                      "criteria for the agent(s) to delete.",
                          parameters=[{
                              'in': 'path',
                              'name': 'paw',
                              'schema': {'type': 'string'},
                              'required': 'true',
                              'description': 'paw of the Agent to be deleted'
                          }])
    @aiohttp_apispec.response_schema(AgentSchema(only=[]), description="Returns HTTP 200")
    async def delete_agent(self, request: web.Request):
        await self.delete_object(request)
        return web.HTTPNoContent()

    @aiohttp_apispec.docs(tags=['agents'],
                          summary="Give an Agent the commands of an Ability",
                          description="Give an agent the commands of one ability without an operation. The agent gets them with its "
                                      "next beacon. An ability whose command has variables needs a fact for each of them. If there is "
                                      "no command for the agent, or the obfuscator cannot change one of them, the agent gets none "
                                      "and the answer is an error that says why.",
                          parameters=PAW_AND_LINK_ID[:1])
    @aiohttp_apispec.request_schema(AgentLinkRequestSchema)
    @aiohttp_apispec.response_schema(LinkSchema(many=True, partial=True), description="The links that the agent got.")
    async def create_agent_links(self, request: web.Request):
        """Give an agent the commands of an ability without an operation, and save the state of the server. The agent gets them with its next beacon.

        :param request: its path has the paw of the agent, its JSON body the ability, the obfuscator and the facts, see AgentLinkRequestSchema
        :return: JSON response with the list of the new links
        :raises JsonHttpNotFound: there is no agent with this paw
        :raises JsonHttpForbidden: the caller has no access to the agent
        :raises JsonHttpBadRequest: there is no such ability or obfuscator, or the agent cannot run the ability
        """
        access = await self.get_request_permissions(request)
        data = await self.parse_json_body(request, AgentLinkRequestSchema())
        links = await self._api_manager.create_agent_links(request.match_info['paw'], data, access)
        await self.save_state()
        return web.json_response(links)

    @aiohttp_apispec.docs(tags=['agents'],
                          summary="Retrieve the result of a command of an Agent",
                          description="Retrieve a link that the agent got without an operation, and its result. The result of a "
                                      "link of an operation is at `/operations/{id}/links/{link_id}/result`.",
                          parameters=PAW_AND_LINK_ID)
    @aiohttp_apispec.response_schema(LinkResultSchema(), description="The link and its result, which is empty without an output.")
    async def get_agent_link_result(self, request: web.Request):
        """Answer with a link that an agent got without an operation, and with its result, which is empty as long as there is no output.

        :param request: its path has the paw of the agent and the id of the link
        :return: JSON response with `link` and `result`
        :raises JsonHttpNotFound: there is no such agent, or it has no such link
        :raises JsonHttpForbidden: the caller has no access to the agent or the link
        """
        access = await self.get_request_permissions(request)
        result = await self._api_manager.get_agent_link_result(request.match_info['paw'], request.match_info['link_id'], access)
        return web.json_response(result)

    @aiohttp_apispec.docs(tags=['agents'],
                          summary="Update a command of an Agent",
                          description="Update the `status` (Integer) of a link that the agent got without an operation, or its "
                                      "`command` (String, as plain text) as long as the agent has not collected it. No obfuscator "
                                      "changes the new command.",
                          parameters=PAW_AND_LINK_ID)
    @aiohttp_apispec.request_schema(LinkSchema(partial=True, only=['command', 'status']))
    @aiohttp_apispec.response_schema(LinkSchema, description="The updated link.")
    async def update_agent_link(self, request: web.Request):
        """Change the status of a link that an agent got without an operation, or its command, and save the state of the server.

        :param request: its path has the paw of the agent and the id of the link, its JSON body `status`, `command` or both
        :return: JSON response with the link
        :raises JsonHttpNotFound: there is no such agent, or it has no such link
        :raises JsonHttpForbidden: the caller has no access, the link is finished, or the agent has collected the command already
        :raises JsonHttpBadRequest: the new status is not valid, or the new command is empty
        """
        access = await self.get_request_permissions(request)
        link = await self._api_manager.update_agent_link(request.match_info['paw'], request.match_info['link_id'], self.load_json(await request.text()),
                                                         access, await self._auth_svc.get_requester(request))
        await self.save_state()
        return web.json_response(link)

    @aiohttp_apispec.docs(tags=['agents'],
                          summary="Retrieve deploy commands",
                          description="Retrieve the deploy commands currently configured within Caldera.")
    @aiohttp_apispec.response_schema(DeployCommandsSchema, description="Json dictionary representation of deploy "
                                                                       "commands, sorted by Ability ID")
    async def get_deploy_commands(self, request: web.Request):
        """Answer with the commands that start an agent on a computer: those of the abilities in the `deployments` setting.

        :param request: the request; nothing but its sender is used
        :return: JSON response with `abilities`, one entry for each executor, and `app_config`, the settings that the commands refer to
        """
        access = await self.get_request_permissions(request)
        deploy_commands = await self._api_manager.get_deploy_commands(access)
        return web.json_response(deploy_commands)

    @aiohttp_apispec.docs(tags=['agents'],
                          summary="Retrieve deploy commands for an Ability",
                          description="Retrieve the deploy commands associated with a given ability ID. "
                                      "Use the 'ability_id' field in the URL specify which ability to "
                                      "retrieve deploy commands for.",
                          parameters=[{
                              'in': 'path',
                              'name': 'ability_id',
                              'schema': {'type': 'string'},
                              'required': 'true',
                              'description': 'ID of the ability to retrieve deploy commands for'
                          }])
    @aiohttp_apispec.response_schema(DeployCommandsSchema, description="Json dictionary representation of deploy "
                                                                       "commands for the specified Ability ID")
    async def get_deploy_commands_for_ability(self, request: web.Request):
        """Answer with the commands of one ability that starts an agent, in the form of get_deploy_commands.

        :param request: its path has the id of the ability
        :return: JSON response; the list `abilities` is empty if the caller has no such ability
        """
        ability_id = request.match_info.get('ability_id')
        access = await self.get_request_permissions(request)
        deploy_commands = await self._api_manager.get_deploy_commands(access, ability_id)
        return web.json_response(deploy_commands)
