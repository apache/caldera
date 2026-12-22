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

"""Tests that the RestService functions scoped by a caller's access deny an access mapping that names no group
({}, a mapping without the 'access' key, or an empty one): only access=None, the trusted in-process path, skips the
access check. Each function is also called with the owner's access and with access=None, which still act."""
import uuid
from unittest import mock
from unittest.mock import AsyncMock

import pytest
from aiohttp import web

from app.objects.c_ability import Ability
from app.objects.c_adversary import Adversary
from app.objects.c_obfuscator import Obfuscator
from app.objects.c_objective import Objective
from app.objects.c_operation import Operation
from app.objects.c_planner import Planner
from app.objects.c_source import Source
from app.objects.secondclass.c_executor import Executor
from app.objects.secondclass.c_goal import Goal
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld

A = BaseWorld.Access
OWNER = dict(access=(A.RED, A.APP))
NO_GROUP = {
    'empty-mapping': {},
    'no-access-key': {'groups': (A.RED, A.APP)},
    'empty-tuple': {'access': ()},
    'empty-list': {'access': []},
}
SCOPED = ['delete_agent', 'delete_ability', 'delete_adversary', 'delete_operation', 'update_agent_data',
          'get_agent_configuration', 'task_agent_with_ability', 'update_operation', 'display_operation_report',
          'download_contact_report', 'get_potential_links', 'display_result', 'update_chain_data',
          'apply_potential_link']


def _uid(prefix):
    return '%s-%s' % (prefix, uuid.uuid4().hex[:8])


class _Env:
    """RED-owned objects (agent, ability, adversary, running operation holding a link of that agent)."""

    def __init__(self):
        g = BaseService.get_service
        self.data, self.rest, self.contact = g('data_svc'), g('rest_svc'), g('contact_svc')

    async def seed(self):
        self.planner = Planner(name='atomic', planner_id=_uid('pl'), module='app.planners.atomic', params={},
                               description='', stopping_conditions=[])
        await self.data.store(self.planner)
        self.objective = Objective(id=_uid('obj'), name='never', goals=[Goal(target='never', value='x', count=1)])
        await self.data.store(self.objective)
        await self.data.store(Obfuscator(name='plain-text', description='', module='app.obfuscators.plain_text'))

    async def fresh(self):
        """Stores new RED-owned objects and returns them."""
        agent, _ = await self.contact.handle_heartbeat(paw=_uid('paw'), group='red', platform='linux',
                                                       executors=['sh'], host='h', contact='HTTP',
                                                       server='http://localhost:8888', username='u',
                                                       architecture='amd64', privilege='User')
        ability = Ability(ability_id=_uid('ab'), name=_uid('n'), tactic='collection', technique_id='T1',
                          technique_name='t', executors=[Executor(name='sh', platform='linux', command='whoami')])
        ability.access = A.RED
        await self.data.store(ability)
        adversary = Adversary(adversary_id=_uid('adv'), name=_uid('n'), description='', atomic_ordering=[],
                              objective=self.objective.id)
        adversary.access = A.RED
        await self.data.store(adversary)
        op = Operation(name=_uid('op'), agents=[agent], adversary=adversary, planner=self.planner,
                       source=Source(id=_uid('src'), name=_uid('src'), facts=[]), access=A.RED, state='running')
        op.objective = self.objective
        op.set_start_details()
        await self.data.store(op)
        link = (await self.rest.task_agent_with_ability(agent.paw, ability.ability_id, 'plain-text'))[0]
        op.add_link(link)
        return dict(agent=agent, ability=ability, adversary=adversary, op=op, link=link)

    async def acts(self, name, o, access):
        """Calls the named function with access -> True when it acted (removed, changed or returned the object)."""
        rest, data = self.rest, self.data
        try:
            if name == 'delete_agent':
                await rest.delete_agent(dict(paw=o['agent'].paw), access)
                return not await data.locate('agents', dict(paw=o['agent'].paw))
            if name == 'delete_ability':
                await rest.delete_ability(dict(ability_id=o['ability'].ability_id), access)
                return not await data.locate('abilities', dict(ability_id=o['ability'].ability_id))
            if name == 'delete_adversary':
                await rest.delete_adversary(dict(adversary_id=o['adversary'].adversary_id), access)
                return not await data.locate('adversaries', dict(adversary_id=o['adversary'].adversary_id))
            if name == 'delete_operation':
                await rest.delete_operation(dict(id=o['op'].id), access)
                return not await data.locate('operations', dict(id=o['op'].id))
            if name == 'update_agent_data':
                sleep = o['agent'].sleep_min + 7
                await rest.update_agent_data(dict(paw=o['agent'].paw, sleep_min=sleep, sleep_max=sleep), access)
                return o['agent'].sleep_min == sleep
            if name == 'get_agent_configuration':
                found = await rest.get_agent_configuration(dict(ability_id=o['ability'].ability_id), access=access)
                return bool(found['abilities'])
            if name == 'task_agent_with_ability':
                return bool(await rest.task_agent_with_ability(o['agent'].paw, o['ability'].ability_id, 'plain-text',
                                                               access=access))
            if name == 'update_operation':
                state = 'paused' if o['op'].state != 'paused' else 'running'
                await rest.update_operation(o['op'].id, state=state, access=access)
                return o['op'].state == state
            if name == 'display_operation_report':
                return bool(await rest.display_operation_report(dict(op_id=o['op'].id), access=access))
            if name == 'download_contact_report':
                report = await rest.download_contact_report(dict(contact='HTTP'), access=access)
                return o['agent'].paw in [entry['paw'] for entry in report['contacts']]
            if name == 'get_potential_links':
                return isinstance(await rest.get_potential_links(o['op'].id, access=access), dict)
            if name == 'display_result':
                return bool(await rest.display_result(dict(link_id=o['link'].id), access=access))
            if name == 'update_chain_data':
                status = o['link'].status - 1
                await rest.update_chain_data(dict(link_id=o['link'].id, status=status), access=access)
                return o['link'].status == status
            if name == 'apply_potential_link':
                before = len(o['op'].chain)
                await rest.apply_potential_link(o['link'], access=access)
                return len(o['op'].chain) > before
        except web.HTTPException:
            return False
        raise AssertionError('unknown function %s' % name)


@pytest.fixture
async def env(api_v2_client):
    async def _no_run(self, services):
        return None
    with mock.patch.object(Operation, 'run', _no_run):
        e = _Env()
        BaseService.get_service('event_svc').fire_event = AsyncMock()
        await e.seed()
        yield e


@pytest.mark.parametrize('name', SCOPED)
async def test_access_without_groups_is_denied(env, name):
    acted = {}
    for label, access in NO_GROUP.items():
        objects = await env.fresh()
        acted[label] = await env.acts(name, objects, access)
    assert acted == {label: False for label in NO_GROUP}
    # the owner's access and the trusted in-process path still act
    assert await env.acts(name, await env.fresh(), OWNER)
    assert await env.acts(name, await env.fresh(), None)
