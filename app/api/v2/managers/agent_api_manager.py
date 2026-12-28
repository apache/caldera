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

from collections.abc import Awaitable

from aiohttp import web

from app.api.v2.managers.base_api_manager import BaseApiManager
from app.api.v2.responses import JsonHttpBadRequest, JsonHttpForbidden, JsonHttpNotFound
from app.objects.c_ability import Ability
from app.objects.c_agent import Agent
from app.objects.secondclass.c_link import Link
from app.utility.config_util import CONTACT_SECRETS


class AgentApiManager(BaseApiManager):
    """Does the work of AgentApi: deploy commands, stopping agents, and the commands that an agent gets without an operation."""

    def __init__(self, data_svc, file_svc, rest_svc=None, planning_svc=None):
        """Keep the services that the agent pages need.

        :param data_svc: holds the agents, abilities and obfuscators
        :param file_svc: passed on to BaseApiManager
        :param rest_svc: gives commands to agents and reads their results; needed only for the links of an agent
        :param planning_svc: explains why an agent cannot run an ability; needed only to create links
        """
        super().__init__(data_svc=data_svc, file_svc=file_svc)
        self._rest_svc = rest_svc
        self._planning_svc = planning_svc

    async def get_deploy_commands(self, access: dict, ability_id: str = None):
        """The commands of the ability with this id if it matches the caller's access. Without an id, those of the abilities
        in the `deployments` setting, which is one for all teams."""
        deployment_abilities = []
        if ability_id:
            deployment_abilities.extend(await self._data_svc.locate('abilities', {'ability_id': ability_id, **access}))
        else:
            for deployment_id in self.get_ids('deployments', name='agents'):
                deployment_abilities.extend(await self._data_svc.locate('abilities', {'ability_id': deployment_id}))

        raw_abilities = []
        for ability in deployment_abilities:
            for executor in ability.executors:
                variations = [{'description': v.description, 'command': v.raw_command} for v in executor.variations]
                raw_abilities.append({'name': ability.name, 'platform': executor.platform, 'executor': executor.name,
                                      'description': ability.description, 'command': executor.command,
                                      'variations': variations})

        app_config = {k: v for k, v in self.get_config().items()
                      if k.startswith('app.') and k not in CONTACT_SECRETS}
        app_config.update({f'agents.{k}': v for k, v in self.get_config(name='agents').items()})

        return dict(abilities=raw_abilities, app_config=app_config)

    async def kill_agent(self, target_paw: str, access: dict):
        """Mark the agent with this paw to stop; 404 when no agent with that paw matches the caller's access."""
        agents = await self._data_svc.locate('agents', {'paw': target_paw, **access})
        if not agents:
            raise JsonHttpNotFound(f'Agent {target_paw} not found.')
        target = agents[0]
        await target.kill()
        return {'response': 'Ok'}

    async def create_agent_links(self, paw: str, data: dict, access: dict) -> list[dict]:
        """Give an agent the commands of an ability without an operation. If it cannot get one, the answer says why and nothing is kept."""
        agent = self._get_agent(paw, access)
        ability = self.find_object('abilities', {'ability_id': data['ability_id'], **access})
        if not ability:
            raise JsonHttpBadRequest('Choose an ability: there is none with the given id')
        if not self.find_object('obfuscators', dict(name=data['obfuscator'])):
            raise JsonHttpBadRequest('obfuscator must be one of {}'.format([o.name for o in self.find_objects('obfuscators')]))
        refusal = await self._explain_refusal(agent, ability, data['facts'])
        if refusal:
            raise JsonHttpBadRequest(f'Agent {paw} cannot run this ability: {refusal}')
        links = await self._rest_svc.task_agent_with_ability(paw, ability.ability_id, data['obfuscator'], data['facts'], access=access)
        return [link.display for link in links]

    async def get_agent_link_result(self, paw: str, link_id: str, access: dict) -> dict:
        """Get a link that an agent got without an operation, and its result.

        :param paw: paw of the agent
        :param link_id: id of the link
        :param access: access of the caller, as {'access': (...)}
        :return: {'link': the link as the API shows it, 'result': its saved result in base64, empty if there is none}
        :raises JsonHttpNotFound: there is no such agent, or it has no such link
        :raises JsonHttpForbidden: the caller has no access to the agent or the link
        """
        link = self._get_agent_link(paw, link_id, access)
        found = await self._ask_as_owner(self._rest_svc.display_result(dict(link_id=link_id), access), link_id)
        return dict(link=link.display, result=found['output'])

    async def update_agent_link(self, paw: str, link_id: str, link_data: dict, access: dict, requester: tuple) -> dict:
        """Change the status of a command that an agent got without an operation, or the command as long as the agent does not have it."""
        link = self._get_agent_link(paw, link_id, access)
        await self._ask_as_owner(self._rest_svc._get_authorized_link(link_id, access, 'Cannot modify link due to insufficient permissions'), link_id)
        # From here on nothing waits, so the agent cannot collect the command between the checks and the change.
        if link.is_finished() or link.can_ignore():
            raise JsonHttpForbidden(f'Cannot update a finished link: {link_id}')
        status = link_data.get('status', link.status)
        if not link.is_valid_status(status):
            raise JsonHttpBadRequest(f'Cannot update link {link_id} due to invalid link status.')
        command = self._read_new_command(link, link_data)
        if command:
            self._change_command(link, command)
        link.change_status(status, requester)
        return link.display

    def _get_agent(self, paw: str, access: dict) -> Agent:
        """Return the agent with this paw. JsonHttpNotFound if there is none, JsonHttpForbidden if it does not match the caller's access."""
        agent = self.find_object('agents', {'paw': paw})
        if not agent:
            raise JsonHttpNotFound(f'Agent not found: {paw}')
        if not agent.match(access):
            raise JsonHttpForbidden(f'Cannot use agent due to insufficient permissions: {paw}')
        return agent

    def _get_agent_link(self, paw: str, link_id: str, access: dict) -> Link:
        """Return the link with the id link_id that the agent with this paw got without an operation.

        :param access: access of the caller, which has to match the agent
        :raises JsonHttpNotFound: there is no such agent, or it has no such link
        :raises JsonHttpForbidden: the caller may not use the agent
        """
        for link in self._get_agent(paw, access).links:
            if str(link.id) == link_id:
                return link
        raise JsonHttpNotFound(f'Link {link_id} was not found in agent {paw}')

    async def _explain_refusal(self, agent: Agent, ability: Ability, facts: list) -> str | None:
        """Why the agent gets no command of the ability, None if it gets one. Agent.task() looks for one in the same way."""
        if not await agent.capabilities([ability]):
            return self._planning_svc.explain_incapable(agent, ability)[1]
        notes = []
        for executor in ability.find_executors(agent.executors, agent.platform):
            if executor.command:
                link = Link.load(dict(command=self._encode_string(executor.test), paw=agent.paw, ability=ability, executor=executor))
                if await self._planning_svc.add_test_variants([link], agent, facts=facts, trim_unset_variables=True, notes=notes):
                    return None
        return notes[0][-1] if notes else 'It has no command for this agent'

    @staticmethod
    async def _ask_as_owner(answer: Awaitable, link_id: str) -> dict | Link:
        """The answer of the rest service, which looks at every owner of a link: an operation can have it too, or another one with its id.
        The link in the answer can be that other one."""
        try:
            return await answer
        except web.HTTPForbidden as e:
            raise JsonHttpForbidden(f'Cannot use link {link_id} due to insufficient permissions') from e
