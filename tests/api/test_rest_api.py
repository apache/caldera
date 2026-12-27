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
requests for the other team's objects are refused or change nothing. Also tests the steps of a profile there."""
import ast
import asyncio
import glob
import os
import pathlib
import uuid
from datetime import datetime, timezone
from http import HTTPStatus
from unittest.mock import AsyncMock, patch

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
STEP = {'ability_id': '123', 'metadata': {'step_id': 'a', 'executor_facts': {'linux': [{'trait': 'a.b', 'value': 'c'}]}}}
FULL_STEP = {'ability_id': '123', 'name': 'own name', 'note': 'own note',
             'metadata': {'step_id': 'b', 'group': 'files', 'later': 'kept', 'executor_facts': {
                 'linux': [{'trait': 'a.b', 'value': 'café'}, {'trait': 'a.c', 'value': '\\'}], 'windows': [], 'darwin': []}}}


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


def _add_potential_link(objects):
    """A command that a user can add to the operation of a team."""
    link = Link.load(dict(command='', paw=objects['agent'].paw, ability=objects['ability'], executor=objects['executor'],
                          id=objects['link'].id + '-potential'))
    objects['operation'].potential_links.append(link)
    return link


def _ask_agent(operation, link, status):
    """The request for a command that the agent has too, as one that it got without an operation."""
    agent = next(agent for agent in BaseService.get_service('data_svc').ram['agents'] if agent.paw == link.paw)
    agent.links.append(link)
    return 'PATCH', f'/api/v2/agents/{agent.paw}/links/{link.id}', dict(status=status)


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

    # Every function that sets the status of a link for somebody, and the request that ends there.
    DECIDES = dict(
        update_chain_data=lambda operation, link, status: ('PUT', '/api/rest', dict(index='chain', link_id=link.id, status=status)),
        update_operation_link=lambda operation, link, status: ('PATCH', f'/api/v2/operations/{operation.id}/links/{link.id}',
                                                               dict(status=status)),
        update_agent_link=_ask_agent,
        apply_potential_link=lambda operation, link, status: ('PUT', '/api/rest', dict(link.schema.dump(link), index='link', status=status)))
    ADDS = {'apply_potential_link'}  # The others change a link that the operation has already.
    # The statuses with which a command still waits for its agent or for a user. With any other one, nobody may ever report on it.
    STILL_OPEN = {'EXECUTE', 'PAUSE'}
    # A command that a user added and has not approved yet is no reason to keep an operation open whose own steps have ended.
    NOT_AWAITED = {('apply_potential_link', 'PAUSE')}

    def test_every_way_to_decide_is_in_the_table(self):
        """Also one that sets the status without change_status(), where the code answers a request."""
        answering = {*pathlib.Path('app/api').rglob('*.py'), pathlib.Path('app/service/rest_svc.py')}
        found = {node.name for path in pathlib.Path('app').rglob('*.py') for node in ast.walk(ast.parse(path.read_text()))
                 if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and any(
                     isinstance(part, ast.Attribute) and (part.attr == 'change_status' or path in answering and (
                         part.attr == 'set_result' or part.attr == 'status' and isinstance(part.ctx, ast.Store))) for part in ast.walk(node))}
        assert found == set(self.DECIDES)

    @pytest.mark.parametrize('caller', list(KEYS))
    @pytest.mark.parametrize('way', sorted(set(DECIDES) - ADDS))
    @pytest.mark.parametrize('status, state', [('EXECUTE', 'approved'), ('DISCARD', 'discarded')])
    async def test_who_decided_is_recorded(self, api_v2_client, teams, caller, way, status, state):
        link = teams[caller]['link']
        link.status = link.states['PAUSE']
        method, url, data = self.DECIDES[way](teams[caller]['operation'], link, link.states[status])
        resp = await api_v2_client.request(method, url, headers=KEYS[caller], json=data)
        assert resp.status == HTTPStatus.OK
        assert link.status == link.states[status]
        given = {key: value for key, value in link.decision.items() if key != 'set_at'}
        assert given == dict(state=state, set_by=caller, set_by_type='api_key')

    @pytest.mark.parametrize('way', list(DECIDES))
    @pytest.mark.parametrize('status', list(Link.states.fget(Link)))
    @pytest.mark.parametrize('collected', [False, True], ids=['queued', 'running'])
    async def test_operation_goes_on_after_any_status_that_a_user_sets(self, api_v2_client, teams, monkeypatch, way, status, collected):
        """The agent never answers. So all that the operation learns about its step, and then about the clean-up of the step, is
        the status that somebody sets. The same holds for a command that a user adds with a status, while the others succeed."""
        operation, sleep, sent = teams['red']['operation'], asyncio.sleep, {}
        operation.adversary.atomic_ordering = [teams['red']['ability'].ability_id]
        executor = next(teams['red']['ability'].executors)
        executor.cleanup.append('clean up')
        executor.timeout = 24 * 60 * 60  # seconds: longer than the test takes, because the operation stops waiting after it
        operation.chain.clear()
        operation.state = 'running'
        for name in ('_save_new_source', 'write_event_logs_to_disk'):
            monkeypatch.setattr(Operation, name, AsyncMock())
        monkeypatch.setattr(BaseService.get_service('app_svc'), 'save_state', AsyncMock())
        monkeypatch.setattr(asyncio, 'sleep', lambda delay, *args: sleep(min(delay, 0.001), *args))
        run = asyncio.ensure_future(operation.run(BaseService.get_services()))
        for _ in range(150):
            for link in [link for link in operation.chain if link.id not in sent]:
                link.collect = datetime.now(timezone.utc) if collected else None
                asked = {link.id: (way, status)}
                if way in self.ADDS:  # once, while the operation waits for its step
                    asked = {} if sent else {_add_potential_link(teams['red']).id: (way, status)}
                    asked[link.id] = 'update_chain_data', 'SUCCESS'
                for link_id, (name, wanted) in asked.items():
                    link = next(link for link in (*operation.chain, *operation.potential_links) if link.id == link_id)
                    method, url, data = self.DECIDES[name](operation, link, link.states[wanted])
                    resp = await api_v2_client.request(method, url, headers=KEYS['red'], json=data)
                    sent[link_id] = link = next(link for link in operation.chain if link.id == link_id)
                    assert (resp.status, link.status) == (HTTPStatus.OK, link.states[wanted])
            await sleep(0.01)
        ended = run.done()
        run.cancel()

        assert sent
        assert ended == ((way, status) in self.NOT_AWAITED or all(
            link.status not in [link.states[name] for name in self.STILL_OPEN] for link in sent.values()))
        for report in ('report', 'event-logs'):
            resp = await api_v2_client.post(f'/api/v2/operations/{operation.id}/{report}', headers=KEYS['red'], json={})
            assert resp.status == HTTPStatus.OK
        resp = await api_v2_client.get(f'/api/v2/operations/{operation.id}', headers=KEYS['red'])
        assert {link['id']: link['status'] for link in (await resp.json())['chain']} == {link.id: link.status for link in sent.values()}

    @pytest.mark.parametrize('way', list(DECIDES))
    @pytest.mark.parametrize('status', ['approved', '-2', 7, 0.0, True, [0], {}, None])
    async def test_status_that_no_link_has_is_refused(self, api_v2_client, teams, way, status):
        operation, link = teams['red']['operation'], teams['red']['link']
        operation.state = 'running'
        if way in self.ADDS:
            link = _add_potential_link(teams['red'])
        before = [held.display for held in operation.chain]
        method, url, data = self.DECIDES[way](operation, link, status)
        resp = await api_v2_client.request(method, url, headers=KEYS['red'], json=data)
        if way in self.ADDS and status in ('-2', 0.0):  # a whole link is read by its schema, which knows a number in these forms
            assert (resp.status, operation.chain[-1].id, operation.chain[-1].status) == (HTTPStatus.OK, link.id, int(status))
        else:
            assert resp.status in (HTTPStatus.BAD_REQUEST, HTTPStatus.UNPROCESSABLE_ENTITY)
            assert [held.display for held in operation.chain] == before

    async def test_command_that_cannot_be_shown_is_refused(self, api_v2_client, teams):
        """The legacy API takes the command of a link in base64."""
        operation, link = teams['red']['operation'], teams['red']['link']
        before = operation.display
        for data in (dict(index='chain', link_id=link.id, status=-2, command='who am i'),
                     *(dict(link.schema.dump(link), index='link', **{name: 'who am i'}) for name in ('command', 'plaintext_command'))):
            resp = await api_v2_client.put('/api/rest', headers=KEYS['red'], json=data)
            assert (resp.status, await resp.json()) == (HTTPStatus.BAD_REQUEST, dict(command=['Not a text in base64.']))
        assert operation.display == before
        resp = await api_v2_client.put('/api/rest', headers=KEYS['red'], json=dict(index='chain', link_id=link.id, status=-3, command='aWQ='))
        assert (resp.status, link.display['command']) == (HTTPStatus.OK, 'id')

    @pytest.mark.parametrize('before, state, status', [
        *(('running', state, HTTPStatus.OK) for state in Operation.get_states()),
        *(('running', state, HTTPStatus.BAD_REQUEST) for state in ('Paused', '', 0, True, ['paused'], {})),
        *((ended, 'running', HTTPStatus.BAD_REQUEST) for ended in Operation.get_finished_states()),
    ])
    async def test_state_of_an_operation(self, api_v2_client, teams, before, state, status):
        """An operation gets only a state that there is, and an ended one stays as it is, with all else that the request names."""
        operation = teams['red']['operation']
        operation.state, autonomous = before, operation.autonomous
        resp = await api_v2_client.post('/api/rest', headers=KEYS['red'],
                                        json=dict(index='operation', op_id=operation.id, state=state, autonomous=1))
        assert resp.status == status
        accepted = status == HTTPStatus.OK
        assert (operation.state, operation.autonomous) == ((state, int(not autonomous)) if accepted else (before, autonomous))
        assert bool(operation.finish) == (accepted and state == 'finished')

    async def test_queued_command_is_answered(self, api_v2_client, teams):
        agent, data = teams['red']['agent'], dict(index='task', ability_id=teams['red']['ability'].ability_id, obfuscator='plain-text')
        next(teams['red']['ability'].executors).command = 'whoami #{host.user.name}'
        for facts, status, commands in ([dict(trait='host.user.name', value='dana')], HTTPStatus.OK, ['whoami dana']), \
                (['dana'], HTTPStatus.BAD_REQUEST, []), ('dana', HTTPStatus.BAD_REQUEST, []), (None, HTTPStatus.BAD_REQUEST, []):
            agent.links.clear()
            with patch.object(BaseService.get_service('app_svc'), 'save_state', new_callable=AsyncMock) as save_state:
                resp = await api_v2_client.post('/api/rest', headers=KEYS['red'], json=dict(data, paw=agent.paw, facts=facts))
            answer = await resp.json()
            assert (resp.status, [link.display['command'] for link in agent.links]) == (status, commands), answer
            if commands:
                assert answer == [link.display for link in agent.links]
                save_state.assert_awaited_once()
        found = await BaseService.get_service('knowledge_svc').get_facts(dict(source=agent.paw))
        assert [(fact.trait, fact.value, fact.access) for fact in found] == [('host.user.name', 'dana', ACCESS['red'])]

    async def test_exfiltrated_files_of_an_operation(self, api_v2_client, teams):
        for operation_id, status in ((teams['red']['operation'].id, HTTPStatus.OK), ('unknown', HTTPStatus.NOT_FOUND)):
            resp = await api_v2_client.post('/api/rest', headers=KEYS['red'], json=dict(index='exfil_files', operation_id=operation_id))
            assert resp.status == status

    @pytest.mark.parametrize('caller, other', PAIRS)
    async def test_applying_a_link_needs_the_callers_team(self, api_v2_client, teams, caller, other):
        for team, expected in ((other, HTTPStatus.FORBIDDEN), (caller, HTTPStatus.OK)):
            operation = teams[team]['operation']
            operation.state = 'running'
            potential = _add_potential_link(teams[team])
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

    @pytest.mark.parametrize('missing', [('ability',), ('executor',), ('ability', 'executor')])
    @pytest.mark.parametrize('sent_as', ['left out', 'null'])
    async def test_link_needs_an_ability_and_an_executor(self, api_v2_client, teams, missing, sent_as):
        operation = teams['red']['operation']
        operation.state = 'running'
        own = operation.chain[0]
        sent = {name: value for name, value in own.display.items() if name in ('id', 'paw', 'command', 'ability', 'executor')}
        incomplete = {name: value for name, value in sent.items() if name not in missing}
        if sent_as == 'null':
            incomplete.update(dict.fromkeys(missing))
        resp = await api_v2_client.put('/api/rest', headers=KEYS['red'], json=dict(index='link', **incomplete))
        assert resp.status == HTTPStatus.BAD_REQUEST
        assert set((await resp.json())) == set(missing)
        assert operation.chain == [own]
        resp = await api_v2_client.put('/api/rest', headers=KEYS['red'], json=dict(index='link', **sent))
        assert (resp.status, len(operation.chain)) == (HTTPStatus.OK, 2)


@pytest.fixture
async def data_svc_with_profile(api_v2_client):
    data_svc = BaseService.get_service('data_svc')
    for obj in (Ability(ability_id='123', name='test'), Objective(id='495a9828-cab1-44dd-a0ca-66e58177d8cc', name='default'),
                Adversary(adversary_id='with-steps', name='with steps', atomic_ordering=['123', STEP]),
                Planner(planner_id='able', name='able', module='test', supports_steps=True),
                Planner(planner_id='unable', name='unable', module='test'), Source(id='basic', name='basic')):
        await data_svc.store(obj)
    before = set(glob.glob('data/adversaries/*.yml'))
    yield data_svc
    for file_path in set(glob.glob('data/adversaries/*.yml')) - before:
        os.remove(file_path)


class TestLegacyApiSteps:
    async def _send(self, client, cookies, method, **data):
        return await getattr(client, method)('/api/rest', cookies=cookies, json=data)

    async def test_steps_are_read_and_saved_without_loss(self, api_v2_client, api_cookies, data_svc_with_profile):
        shown = (await (await self._send(api_v2_client, api_cookies, 'post', index='adversaries', adversary_id='with-steps')).json())[0]
        assert [entry['name'] for entry in shown['atomic_ordering']] == ['test', 'test']
        resp = await self._send(api_v2_client, api_cookies, 'put', index='adversaries', id='saved', name='saved', description='',
                                atomic_ordering=shown['atomic_ordering'] + [{'id': '123'}])
        assert resp.status == HTTPStatus.OK
        assert (await resp.json())[0]['atomic_ordering'] == ['123', STEP, '123']

    async def test_a_step_keeps_every_field(self, api_v2_client, api_cookies, data_svc_with_profile):
        steps = [FULL_STEP, {'ability_id': '123', 'name': 'own name'}]
        for _ in range(2):  # as written by hand, then as the API shows it
            resp = await self._send(api_v2_client, api_cookies, 'put', index='adversaries', id='full', name='full', description='',
                                    atomic_ordering=steps)
            assert resp.status == HTTPStatus.OK
            assert (await resp.json())[0]['atomic_ordering'] == [FULL_STEP, {'ability_id': '123', 'name': 'own name'}]
            steps = (await (await self._send(api_v2_client, api_cookies, 'post', index='adversaries', adversary_id='full')).json())[0][
                'atomic_ordering']

    @pytest.mark.parametrize('bad', [5, {}, {'metadata': {}}, STEP, {'ability_id': '1', 'metadata': {'executor_facts': {'linux': [{}]}}},
                                     {'id': '123', 'note': 'x'}], ids=repr)
    async def test_a_bad_step_is_refused_and_nothing_is_stored(self, api_v2_client, api_cookies, data_svc_with_profile, bad):
        def stored():
            return [adversary.display for adversary in data_svc_with_profile.ram['adversaries']], glob.glob('data/adversaries/*')
        before = stored()
        resp = await self._send(api_v2_client, api_cookies, 'put', index='adversaries', bulk=[
            dict(id=name, name=name, description='', atomic_ordering=steps)
            for name, steps in (('good', [STEP]), ('bad', [STEP, bad]))])
        assert resp.status == HTTPStatus.BAD_REQUEST
        assert 'atomic_ordering' in await resp.text()
        assert stored() == before

    @pytest.mark.parametrize('index, ram_key', [('operations', 'operations'), ('schedule', 'schedules')])
    @pytest.mark.parametrize('planner', ['able', 'unable'])
    async def test_a_planner_without_the_mark_is_refused(self, api_v2_client, api_cookies, data_svc_with_profile, index, ram_key,
                                                         planner):
        data = dict(name='steps', adversary_id='with-steps', planner=planner, group='nobody', state='finished')
        if index == 'schedule':
            data = dict(operation=data, schedule=dict(hour=1, minute=0))
        resp = await self._send(api_v2_client, api_cookies, 'put', index=index, **data)
        able = planner == 'able'
        assert resp.status == (HTTPStatus.OK if able else HTTPStatus.BAD_REQUEST)
        assert able or 'The planner \\"unable\\" does not support steps' in await resp.text()
        assert len(data_svc_with_profile.ram[ram_key]) == int(able)
