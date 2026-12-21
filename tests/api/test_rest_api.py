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

"""Tests for the legacy REST API handlers (RestApi.rest_core and RestApi.rest_core_info) with two teams, through
the routes of the real application: each request acts with the access that the caller's API key grants, so a
team reads, changes and deletes its own agents, operations, abilities, adversaries and links, and the same
requests for the other team's objects are refused or change nothing."""
import uuid
from http import HTTPStatus

import pytest

from app.objects.c_ability import Ability
from app.objects.c_adversary import Adversary
from app.objects.c_agent import Agent
from app.objects.c_obfuscator import Obfuscator
from app.objects.c_objective import Objective
from app.objects.c_operation import Operation
from app.objects.c_planner import Planner
from app.objects.c_source import Source
from app.objects.secondclass.c_executor import Executor
from app.objects.secondclass.c_link import Link
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld

KEYS = dict(red={'KEY': 'ADMIN123'}, blue={'KEY': 'BLUEADMIN123'})
ACCESS = dict(red=BaseWorld.Access.RED, blue=BaseWorld.Access.BLUE)
PAIRS = [('red', 'blue'), ('blue', 'red')]


@pytest.fixture
async def teams(api_v2_client):
    """Stores, for each team, an agent, an ability and an adversary of that team, and an operation of that team
    that holds the agent and one link run by it -> {team: {kind: object}}. Removes them afterwards."""
    data_svc = BaseService.get_service('data_svc')
    added_obfuscator = not await data_svc.locate('obfuscators', match=dict(name='plain-text'))
    if added_obfuscator:
        await data_svc.store(Obfuscator(name='plain-text', description='', module='app.obfuscators.plain_text'))
    planner = Planner(planner_id='rest-api-planner', name='rest api planner', module='app.planners.atomic',
                      params={}, description='')
    stored = {}
    for team in ('red', 'blue'):
        name = 'rest-api-%s-%s' % (team, uuid.uuid4().hex[:8])
        executor = Executor(name='sh', platform='linux', command='whoami')
        ability = Ability(ability_id=name, name=name, tactic='discovery', technique_id='T1033',
                          technique_name='System Owner/User Discovery', executors=[executor], access=ACCESS[team])
        adversary = Adversary(adversary_id=name, name=name, description='', atomic_ordering=[])
        adversary.access = ACCESS[team]
        agent = Agent(paw=name, group=team, sleep_min=2, sleep_max=8, watchdog=0, executors=['sh'],
                      platform='linux')
        operation = Operation(id=name, name=name, agents=[agent], adversary=adversary, planner=planner,
                              source=Source(id=name, name=name, facts=[]), access=ACCESS[team], state='paused')
        operation.objective = Objective(id=name, name=name)
        operation.set_start_details()
        link = Link.load(dict(command='', paw=agent.paw, ability=ability, executor=executor, id=name))
        operation.add_link(link)
        for obj in (ability, adversary, agent, operation):
            await data_svc.store(obj)
        stored[team] = dict(ability=ability, adversary=adversary, agent=agent, operation=operation, link=link,
                            executor=executor)
    yield stored
    for objects in stored.values():
        await data_svc.remove('operations', dict(id=objects['operation'].id))
        await data_svc.remove('agents', dict(paw=objects['agent'].paw))
        await data_svc.remove('abilities', dict(ability_id=objects['ability'].ability_id))
        await data_svc.remove('adversaries', dict(adversary_id=objects['adversary'].adversary_id))
    if added_obfuscator:
        await data_svc.remove('obfuscators', dict(name='plain-text'))


async def _stored(ram_key, **match):
    return await BaseService.get_service('data_svc').locate(ram_key, match=match)


class TestRestApiTeams:

    @pytest.mark.parametrize('caller, other', PAIRS)
    async def test_reads_answer_only_for_the_callers_team(self, api_v2_client, teams, caller, other):
        own, theirs = teams[caller], teams[other]
        for objects, allowed in ((own, True), (theirs, False)):
            expected = HTTPStatus.OK if allowed else HTTPStatus.FORBIDDEN
            resp = await api_v2_client.post('/api/rest', headers=KEYS[caller],
                                            json=dict(index='result', link_id=objects['link'].id))
            assert resp.status == expected
            resp = await api_v2_client.post('/api/rest', headers=KEYS[caller],
                                            json=dict(index='operation_report', op_id=objects['operation'].id))
            assert resp.status == expected
            resp = await api_v2_client.post('/api/rest', headers=KEYS[caller],
                                            json=dict(index='link', op_id=objects['operation'].id))
            assert resp.status == expected
            resp = await api_v2_client.post('/api/rest', headers=KEYS[caller],
                                            json=dict(index='agent_configuration',
                                                      ability_id=objects['ability'].ability_id))
            assert resp.status == HTTPStatus.OK
            assert len((await resp.json())['abilities']) == (1 if allowed else 0)

    @pytest.mark.parametrize('caller, other', PAIRS)
    async def test_listings_hold_only_the_callers_team(self, api_v2_client, teams, caller, other):
        own, theirs = teams[caller]['operation'].id, teams[other]['operation'].id
        resp = await api_v2_client.get('/api/operations', headers=KEYS[caller])
        assert resp.status == HTTPStatus.OK
        listed = {op['id'] for op in await resp.json()}
        assert own in listed and theirs not in listed
        resp = await api_v2_client.post('/api/rest', headers=KEYS[caller], json=dict(index='operations'))
        assert resp.status == HTTPStatus.OK
        listed = {op['id'] for op in await resp.json()}
        assert own in listed and theirs not in listed

    @pytest.mark.parametrize('caller, other', PAIRS)
    async def test_updates_change_only_the_callers_team(self, api_v2_client, teams, caller, other):
        own, theirs = teams[caller], teams[other]
        resp = await api_v2_client.put('/api/rest', headers=KEYS[caller],
                                       json=dict(index='agents', paw=theirs['agent'].paw, sleep_min=20, sleep_max=40))
        assert resp.status == HTTPStatus.OK
        assert (theirs['agent'].sleep_min, theirs['agent'].sleep_max) == (2, 8)
        resp = await api_v2_client.put('/api/rest', headers=KEYS[caller],
                                       json=dict(index='agents', paw=own['agent'].paw, sleep_min=20, sleep_max=40))
        assert resp.status == HTTPStatus.OK
        assert (own['agent'].sleep_min, own['agent'].sleep_max) == (20, 40)

        status = theirs['link'].status
        resp = await api_v2_client.put('/api/rest', headers=KEYS[caller],
                                       json=dict(index='chain', link_id=theirs['link'].id, status=-2))
        assert resp.status == HTTPStatus.FORBIDDEN
        assert theirs['link'].status == status
        resp = await api_v2_client.put('/api/rest', headers=KEYS[caller],
                                       json=dict(index='chain', link_id=own['link'].id, status=-2))
        assert resp.status == HTTPStatus.OK
        assert own['link'].status == -2

        resp = await api_v2_client.post('/api/rest', headers=KEYS[caller],
                                        json=dict(index='operation', op_id=theirs['operation'].id, state='running'))
        assert resp.status == HTTPStatus.FORBIDDEN
        assert theirs['operation'].state == 'paused'
        resp = await api_v2_client.post('/api/rest', headers=KEYS[caller],
                                        json=dict(index='operation', op_id=own['operation'].id, state='running'))
        assert resp.status == HTTPStatus.OK
        assert own['operation'].state == 'running'

        resp = await api_v2_client.post('/api/rest', headers=KEYS[caller],
                                        json=dict(index='task', paw=theirs['agent'].paw,
                                                  ability_id=theirs['ability'].ability_id, obfuscator='plain-text'))
        assert resp.status == HTTPStatus.OK
        assert await resp.json() == []
        assert not theirs['agent'].links

    @pytest.mark.parametrize('caller, other', PAIRS)
    async def test_applying_a_link_needs_the_callers_team(self, api_v2_client, teams, caller, other):
        for team, expected in ((other, HTTPStatus.FORBIDDEN), (caller, HTTPStatus.OK)):
            objects = teams[team]
            operation = objects['operation']
            operation.state = 'running'
            potential = Link.load(dict(command='', paw=objects['agent'].paw, ability=objects['ability'],
                                       executor=objects['executor'], id=objects['link'].id + '-potential'))
            operation.potential_links.append(potential)
            chain = [link.id for link in operation.chain]
            resp = await api_v2_client.put('/api/rest', headers=KEYS[caller],
                                           json=dict(index='link', **potential.schema.dump(potential)))
            assert resp.status == expected
            added = [potential.id] if expected == HTTPStatus.OK else []
            assert [link.id for link in operation.chain] == chain + added

    @pytest.mark.parametrize('caller, other', PAIRS)
    async def test_deletes_remove_only_the_callers_team(self, api_v2_client, teams, caller, other):
        def requests(objects):
            return (('agents', dict(paw=objects['agent'].paw)),
                    ('operations', dict(id=objects['operation'].id)),
                    ('abilities', dict(ability_id=objects['ability'].ability_id)),
                    ('adversaries', dict(adversary_id=objects['adversary'].adversary_id)))

        for index, match in requests(teams[other]):
            resp = await api_v2_client.delete('/api/rest', headers=KEYS[caller], json=dict(index=index, **match))
            assert resp.status == HTTPStatus.OK
            assert await _stored(index, **match), index
        for index, match in requests(teams[caller]):
            resp = await api_v2_client.delete('/api/rest', headers=KEYS[caller], json=dict(index=index, **match))
            assert resp.status == HTTPStatus.OK
            assert not await _stored(index, **match), index
