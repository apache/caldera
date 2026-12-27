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

import pytest

from http import HTTPStatus
from base64 import b64encode, b64decode
from unittest.mock import AsyncMock

from app.api.v2.schemas.operation_steps_schemas import OperationStepsSchema
from app.objects.c_adversary import Adversary
from app.objects.c_agent import Agent
from app.objects.c_objective import Objective
from app.objects.c_obfuscator import Obfuscator
from app.objects.c_operation import Operation
from app.objects.c_source import Source, SourceSchema
from app.objects.secondclass.c_executor import Executor
from app.objects.secondclass.c_fact import Fact
from app.objects.secondclass.c_link import Link
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld


@pytest.mark.usefixtures(
    "setup_operations_api_test"
)
class TestOperationsApi:
    async def test_get_operations(self, api_v2_client, api_cookies, test_operation):
        resp = await api_v2_client.get('/api/v2/operations', cookies=api_cookies)
        operations_list = await resp.json()
        assert len(operations_list) == 1
        operation_dict = operations_list[0]
        assert operation_dict['name'] == test_operation['name']
        assert operation_dict['id'] == test_operation['id']
        assert operation_dict['group'] == test_operation['group']
        assert operation_dict['state'] == test_operation['state']

    async def test_unauthorized_get_operations(self, api_v2_client):
        resp = await api_v2_client.get('/api/v2/operations')
        assert resp.status == HTTPStatus.UNAUTHORIZED

    async def test_get_operation_by_id(self, api_v2_client, api_cookies, test_operation):
        resp = await api_v2_client.get('/api/v2/operations/123', cookies=api_cookies)
        operation_dict = await resp.json()
        assert operation_dict['name'] == test_operation['name']
        assert operation_dict['id'] == test_operation['id']

    async def test_unauthorized_get_operation_by_id(self, api_v2_client):
        resp = await api_v2_client.get('/api/v2/operations/123')
        assert resp.status == HTTPStatus.UNAUTHORIZED

    async def test_nonexistent_operation_get_operation_by_id(self, api_v2_client, api_cookies):
        resp = await api_v2_client.get('/api/v2/operations/999', cookies=api_cookies)
        assert resp.status == HTTPStatus.NOT_FOUND

    async def test_get_operations_summary(self, api_v2_client, api_cookies, test_operation):
        resp = await api_v2_client.get('/api/v2/operations/summary', cookies=api_cookies)
        assert resp.status == HTTPStatus.OK
        operations_list = await resp.json()
        assert len(operations_list) == 1
        operation_dict = operations_list[0]
        assert operation_dict['name'] == test_operation['name']
        assert operation_dict['id'] == test_operation['id']
        assert 'agents' in operation_dict
        assert 'hosts' in operation_dict
        assert 'chain' not in operation_dict
        assert 'host_group' not in operation_dict

    async def test_get_operations_summary_links_with_no_paw_skipped(
            self, api_v2_client, api_cookies, test_operation):
        """Regression test for issue #3181: links with missing/null paw must not cause HTTP 500."""
        # Inject a link with paw=None to exercise the guard introduced by the fix
        data_svc = BaseService.get_service('data_svc')
        ops = await data_svc.locate('operations', match=dict(id=test_operation['id']))
        assert ops, 'Test operation not found in data store'
        null_paw_link = Link(command='dGVzdA==', paw=None, id='null-paw-test-link')
        ops[0].chain.append(null_paw_link)

        resp = await api_v2_client.get('/api/v2/operations/summary', cookies=api_cookies)
        assert resp.status == HTTPStatus.OK

    @pytest.mark.parametrize('team, key', [(BaseWorld.Access.RED, 'ADMIN123'), (BaseWorld.Access.BLUE, 'BLUEADMIN123')])
    async def test_summary_describes_a_host_by_an_agent_the_caller_can_use(self, api_v2_client, team, key):
        """The agent of the link is gone. Each team has a newer one on a host with the same name."""
        data_svc = BaseService.get_service('data_svc')
        for owner in (BaseWorld.Access.RED, BaseWorld.Access.BLUE):
            agent = Agent(paw='new %s' % owner.name, host='host', platform='platform of %s' % owner.name)
            operation = Operation(id='of %s' % owner.name, name='test', adversary=Adversary(name='test'))
            operation.chain.append(Link(command='dGVzdA==', paw='gone', host='host', id='link of %s' % owner.name))
            agent.access = operation.access = owner
            await data_svc.store(agent)
            await data_svc.store(operation)
        resp = await api_v2_client.get('/api/v2/operations/summary', headers=dict(KEY=key))
        hosts = {operation['id']: operation['hosts'] for operation in await resp.json()}
        assert hosts['of %s' % team.name]['host']['platform'] == 'platform of %s' % team.name.lower()

    async def test_unauthorized_get_operations_summary(self, api_v2_client):
        resp = await api_v2_client.get('/api/v2/operations/summary')
        assert resp.status == HTTPStatus.UNAUTHORIZED

    async def test_get_operation_report_no_payload(self, api_v2_client, api_cookies, mocker, async_return,
                                                   test_operation):
        with mocker.patch('app.objects.c_operation.Operation.all_facts') as mock_all_facts:
            mock_all_facts.return_value = async_return([])
            resp = await api_v2_client.post('/api/v2/operations/123/report', cookies=api_cookies)
            report = await resp.json()
            assert report['name'] == test_operation['name']
            assert report['jitter'] == test_operation['jitter']
            assert report['planner'] == test_operation['planner']['name']
            assert report['adversary']['name'] == test_operation['adversary']['name']
            assert report['start']

    async def test_get_operation_report_agent_output_disabled(self, api_v2_client, api_cookies, mocker, async_return,
                                                              test_operation):
        with mocker.patch('app.objects.c_operation.Operation.all_facts') as mock_all_facts:
            mock_all_facts.return_value = async_return([])
            payload = {'enable_agent_output': False}
            resp = await api_v2_client.post('/api/v2/operations/123/report', cookies=api_cookies, json=payload)
            report = await resp.json()
            assert report['name'] == test_operation['name']
            assert report['jitter'] == test_operation['jitter']
            assert report['planner'] == test_operation['planner']['name']
            assert report['adversary']['name'] == test_operation['adversary']['name']
            assert report['start']

    async def test_get_operation_report_agent_output_enabled(self, api_v2_client, api_cookies, mocker, async_return,
                                                             test_operation, expected_link_output):
        with mocker.patch('app.objects.c_operation.Operation.all_facts') as mock_all_facts:
            mock_all_facts.return_value = async_return([])
            with mocker.patch('app.objects.c_operation.Operation.decode_bytes') as mock_decode:
                expected_link_output_dict = json.dumps(dict(stdout=expected_link_output, stderr=""))
                mock_decode.return_value = expected_link_output_dict
                with mocker.patch('app.service.file_svc.FileSvc.read_result_file') as mock_readfile:
                    mock_readfile.return_value = ''
                    payload = {'enable_agent_output': True}
                    resp = await api_v2_client.post('/api/v2/operations/123/report', cookies=api_cookies, json=payload)
                    report = await resp.json()
                    assert report['name'] == test_operation['name']
                    assert report['jitter'] == test_operation['jitter']
                    assert report['planner'] == test_operation['planner']['name']
                    assert report['adversary']['name'] == test_operation['adversary']['name']
                    assert report['start']

    async def test_unauthorized_get_operation_report(self, api_v2_client):
        resp = await api_v2_client.post('/api/v2/operations/123/report')
        assert resp.status == HTTPStatus.UNAUTHORIZED

    async def test_nonexistent_operation_get_operation_report(self, api_v2_client, api_cookies):
        resp = await api_v2_client.post('/api/v2/operations/999/report', cookies=api_cookies)
        assert resp.status == HTTPStatus.NOT_FOUND

    async def test_get_operation_event_logs_no_payload(self, api_v2_client, api_cookies, mocker, async_return,
                                                       test_operation, finished_link, test_agent):
        resp = await api_v2_client.post('/api/v2/operations/123/event-logs', cookies=api_cookies)
        event_logs = await resp.json()
        assert event_logs[1]['command'] == str(b64decode(finished_link['command']), 'utf-8')
        assert event_logs[1]['agent_metadata']['paw'] == test_agent.schema.dump(test_agent)['paw']
        assert event_logs[1]['operation_metadata']['operation_name'] == test_operation['name']
        assert not event_logs[1].get('output')

    async def test_get_operation_event_logs_agent_output_disabled(self, api_v2_client, api_cookies, mocker,
                                                                  async_return, test_operation, finished_link,
                                                                  test_agent):
        payload = {'enable_agent_output': False}
        resp = await api_v2_client.post('/api/v2/operations/123/event-logs', cookies=api_cookies, json=payload)
        event_logs = await resp.json()
        assert event_logs[1]['command'] == str(b64decode(finished_link['command']), 'utf-8')
        assert event_logs[1]['agent_metadata']['paw'] == test_agent.schema.dump(test_agent)['paw']
        assert event_logs[1]['operation_metadata']['operation_name'] == test_operation['name']
        assert not event_logs[1].get('output')

    async def test_get_operation_event_logs_agent_output_enabled(self, api_v2_client, api_cookies, mocker, async_return,
                                                                 test_operation, finished_link, test_agent,
                                                                 expected_link_output):
        expected_link_output_dict = dict(stdout=expected_link_output, stderr="")
        with mocker.patch('app.service.file_svc.FileSvc.read_result_file') as mock_readfile:
            mock_readfile.return_value = b64encode(json.dumps(expected_link_output_dict).encode())
            payload = {'enable_agent_output': True}
            resp = await api_v2_client.post('/api/v2/operations/123/event-logs', cookies=api_cookies, json=payload)
            event_logs = await resp.json()
            assert event_logs[1]['command'] == str(b64decode(finished_link['command']), 'utf-8')
            assert event_logs[1]['agent_metadata']['paw'] == test_agent.schema.dump(test_agent)['paw']
            assert event_logs[1]['operation_metadata']['operation_name'] == test_operation['name']
            assert event_logs[1]['output'] == expected_link_output_dict
            assert not event_logs[0].get('output')

    async def test_unauthorized_get_operation_event_logs(self, api_v2_client):
        resp = await api_v2_client.post('/api/v2/operations/123/event-logs')
        assert resp.status == HTTPStatus.UNAUTHORIZED

    async def test_nonexistent_operation_get_operation_event_logs(self, api_v2_client, api_cookies):
        resp = await api_v2_client.post('/api/v2/operations/999/event-logs', cookies=api_cookies)
        assert resp.status == HTTPStatus.NOT_FOUND

    async def test_create_operation(self, api_v2_client, api_cookies):
        payload = dict(name='post_test', planner={'id': '123'},
                       adversary={'adversary_id': 'ad-hoc', 'name': 'ad-hoc'}, source={'id': '123'})
        resp = await api_v2_client.post('/api/v2/operations', cookies=api_cookies, json=payload)
        assert resp.status == HTTPStatus.OK
        op_exists = await BaseService.get_service('data_svc').locate('operations', {'name': 'post_test'})
        assert op_exists
        op_data = await resp.json()
        assert op_data['name'] == payload['name']
        assert op_data['start']
        assert op_data['planner']['id'] == payload['planner']['id']
        assert op_data['adversary']['name'] == payload['adversary']['name']
        assert op_data['source']['id'] == payload['source']['id']

    async def test_duplicate_create_operation(self, api_v2_client, api_cookies, test_operation):
        payload = dict(name='post_test', id=test_operation['id'], planner={'id': '123'},
                       adversary={'adversary_id': 'ad-hoc'}, source={'id': '123'})
        resp = await api_v2_client.post('/api/v2/operations', cookies=api_cookies, json=payload)
        assert resp.status == HTTPStatus.BAD_REQUEST

    async def test_create_operation_existing_relationships(self, api_v2_client, api_cookies,
                                                           test_source_existing_relationships):
        payload = dict(name='op_existing_relationships', id='456', planner={'id': '123'},
                       adversary={'adversary_id': 'ad-hoc'},
                       source=SourceSchema().dump(test_source_existing_relationships))
        resp = await api_v2_client.post('/api/v2/operations', cookies=api_cookies, json=payload)
        assert resp.status == HTTPStatus.OK
        op_data = await resp.json()
        assert op_data['name'] == payload['name']
        assert op_data['start']
        assert op_data['planner']['id'] == payload['planner']['id']
        assert op_data['source']['id'] == payload['source']['id']
        assert len(op_data['source']['relationships']) == len(payload['source']['relationships'])

    async def test_create_finished_operation(self, api_v2_client, api_cookies, test_operation):
        payload = dict(name='post_test', id='111', planner={'id': '123'},
                       adversary={'adversary_id': 'ad-hoc'}, source={'id': '123'}, state='finished')
        resp = await api_v2_client.post('/api/v2/operations', cookies=api_cookies, json=payload)
        assert resp.status == HTTPStatus.BAD_REQUEST

    @pytest.mark.parametrize('resource', ['operations', 'schedules'])
    @pytest.mark.parametrize('supports_steps, extra, reason', [
        (True, {}, None), (False, {}, 'does not support steps'), (True, {'note': 'x'}, 'does not know: note')])
    async def test_create_operation_with_steps(self, api_v2_client, api_cookies, test_adversary, test_planner, resource,
                                               supports_steps, extra, reason):
        test_planner.supports_steps = supports_steps
        test_adversary.atomic_ordering = [dict(ability_id='123', metadata=dict(step_id='a'), **extra)]
        payload = dict(name='steps_test', planner={'id': test_planner.planner_id},
                       adversary={'adversary_id': test_adversary.adversary_id}, source={'id': '123'})
        if resource == 'schedules':
            payload = dict(schedule='0 0 1 1 *', id='steps_test', task=payload)
        stored = BaseService.get_service('data_svc').ram[resource]
        count = len(stored)
        resp = await api_v2_client.post(f'/api/v2/{resource}', cookies=api_cookies, json=payload)
        assert resp.status == (HTTPStatus.BAD_REQUEST if reason else HTTPStatus.OK)
        assert len(stored) == count + (0 if reason else 1)
        if reason:
            assert reason in await resp.text()
        else:
            adversary = getattr(stored[-1], 'task', stored[-1]).adversary
            assert adversary.atomic_ordering == test_adversary.atomic_ordering
            assert adversary.atomic_ordering[0] is not test_adversary.atomic_ordering[0]

    async def test_unauthorized_create_operation(self, api_v2_client):
        payload = dict(name='post_test', planner={'id': '123'},
                       adversary={'adversary_id': 'ad-hoc'}, source={'id': '123'})
        resp = await api_v2_client.post('/api/v2/operations', json=payload)
        assert resp.status == HTTPStatus.UNAUTHORIZED

    async def test_update_operation(self, api_v2_client, api_cookies, mocker, async_return, test_operation):
        op_manager_path = 'app.api.v2.managers.operation_api_manager.OperationApiManager.validate_operation_state'
        with mocker.patch(op_manager_path) as mock_validate:
            mock_validate.return_value = async_return(True)
            payload = dict(state='running', obfuscator='base64')
            resp = await api_v2_client.patch('/api/v2/operations/123', cookies=api_cookies, json=payload)
            assert resp.status == HTTPStatus.OK
            op = (await BaseService.get_service('data_svc').locate('operations', {'id': '123'}))[0]
            assert op.state == payload['state']
            assert op.obfuscator == payload['obfuscator']
            assert op.id == test_operation['id']
            assert op.name == test_operation['name']
            assert op.planner.planner_id == test_operation['planner']['id']

    async def test_unauthorized_update_operation(self, api_v2_client):
        payload = dict(state='running', obfuscator='base64')
        resp = await api_v2_client.patch('/api/v2/operations/123', json=payload)
        assert resp.status == HTTPStatus.UNAUTHORIZED

    async def test_nonexistent_operation_update(self, api_v2_client, api_cookies):
        payload = dict(state='running', obfuscator='base64')
        resp = await api_v2_client.patch('/api/v2/operations/999', json=payload, cookies=api_cookies)
        assert resp.status == HTTPStatus.NOT_FOUND

    async def test_disallowed_fields_update_operation(self, api_v2_client, api_cookies, mocker, async_return, test_operation):
        op_manager_path = 'app.api.v2.managers.operation_api_manager.OperationApiManager.validate_operation_state'
        with mocker.patch(op_manager_path) as mock_validate:
            mock_validate.return_value = async_return(True)
            payload = dict(name='new operation', id='500')
            resp = await api_v2_client.patch('/api/v2/operations/123', cookies=api_cookies, json=payload)
            assert resp.status == HTTPStatus.OK
            op = (await BaseService.get_service('data_svc').locate('operations', {'id': '123'}))[0]
            assert op.id == test_operation['id']
            assert op.name == test_operation['name']
            assert op.planner.name == test_operation['planner']['name']

    async def test_update_finished_operation(self, api_v2_client, api_cookies, setup_finished_operation,
                                             finished_operation_payload):
        payload = dict(state='running', obfuscator='base64')
        op_id = finished_operation_payload['id']
        resp = await api_v2_client.patch(f'/api/v2/operations/{op_id}', cookies=api_cookies, json=payload)
        assert resp.status == HTTPStatus.BAD_REQUEST

    async def test_get_operation_steps(self, api_v2_client, api_cookies, test_operation, test_agent):
        operation = (await BaseService.get_service('data_svc').locate('operations', {'id': '123'}))[0]
        operation.adversary.atomic_ordering = [dict(ability_id='123', metadata=dict(step_id='a')), 'no-such-ability']
        operation.chain[0].step_id = 'a'
        operation.chain[1].finish = '2026-01-01T00:00:00Z'
        operation.note_step(None, 'no-such-ability', test_agent.paw, 'ability_not_found', 'This ability is not on the server')
        operation.steps_at_start = await operation._describe_steps(BaseService.get_service('data_svc'))
        resp = await api_v2_client.get('/api/v2/operations/123/steps', cookies=api_cookies)
        assert resp.status == HTTPStatus.OK
        answer = await resp.json()
        assert set(answer) == set(OperationStepsSchema().fields)
        assert (answer['operation']['name'], answer['operation']['state']) == (test_operation['name'], 'paused')
        assert [(step['step_id'], [run['result']['state'] for run in step['runs']], [entry['code'] for entry in step['not_run']])
                for step in answer['steps']] == [('a', ['queued'], []), (None, [], ['ability_not_found'])]
        assert [(run['link_id'], run['result']['state'], run['name']) for run in answer['other_runs']] == \
            [('789', 'worked', 'Manual Command')]

    @pytest.mark.parametrize('method, path, body', [
        ('POST', '/api/v2/operations', dict(planner=dict(id='123'), adversary=dict(adversary_id='ad-hoc'), source=dict(id='given'))),
        ('PUT', '/api/rest', dict(index='operations', planner='test planner', adversary_id='ad-hoc', source='given'))])
    @pytest.mark.parametrize('load', [Source.load, lambda data: Source(**dict(data, facts=[Fact(**fact) for fact in data['facts']]))])
    async def test_steps_know_the_values_given_at_the_start(self, api_v2_client, api_cookies, monkeypatch, test_adversary,
                                                            test_ability, test_agent, method, path, body, load):
        """Whichever API made the operation, and whether the source is from a file or from a plugin."""
        monkeypatch.setattr(Operation, 'run', AsyncMock())
        data_svc = BaseService.get_service('data_svc')
        await data_svc.store(load(dict(id='given', name='given', facts=[dict(trait='file.name', value='known')])))
        await data_svc.store(Obfuscator(name='plain-text', description='', module='app.obfuscators.plain_text'))
        test_adversary.atomic_ordering = ['123']
        next(iter(test_ability.executors)).command = 'cat #{file.name}'
        resp = await api_v2_client.request(method, path, json=dict(body, name='origins'), cookies=api_cookies)
        assert resp.status == HTTPStatus.OK
        operation, = await data_svc.locate('operations', dict(name='origins'))
        operation.agents = [test_agent]
        await operation._init_source()
        link, = await BaseService.get_service('planning_svc').get_links(operation)
        operation.add_link(link)
        answer = await (await api_v2_client.get('/api/v2/operations/%s/steps' % operation.id, cookies=api_cookies)).json()
        assert answer['steps'][0]['runs'][0]['values'] == [{'name': 'file.name', 'value': 'known', 'from': 'start'}]

    async def test_get_links(self, api_v2_client, api_cookies, active_link):
        resp = await api_v2_client.get('/api/v2/operations/123/links', cookies=api_cookies)
        assert resp.status == HTTPStatus.OK
        links = await resp.json()
        assert len(links) == 2
        assert links[0]['id'] == active_link['id']
        assert links[0]['paw'] == active_link['paw']
        assert links[0]['command'] == str(b64decode(active_link['command']), 'utf-8')

    async def test_unauthorized_get_links(self, api_v2_client):
        resp = await api_v2_client.get('/api/v2/operations/123/links')
        assert resp.status == HTTPStatus.UNAUTHORIZED

    async def test_get_operation_link(self, api_v2_client, api_cookies, active_link):
        resp = await api_v2_client.get('/api/v2/operations/123/links/456', cookies=api_cookies)
        assert resp.status == HTTPStatus.OK
        link = await resp.json()
        assert link['id'] == active_link['id']
        assert link['paw'] == active_link['paw']
        assert link['command'] == str(b64decode(active_link['command']), 'utf-8')

    async def test_unauthorized_get_operation_link(self, api_v2_client):
        resp = await api_v2_client.get('/api/v2/operations/123/links/456')
        assert resp.status == HTTPStatus.UNAUTHORIZED

    async def test_nonexistent_operation_get_operation_link(self, api_v2_client, api_cookies):
        resp = await api_v2_client.get('/api/v2/operations/999/links/123', cookies=api_cookies)
        assert resp.status == HTTPStatus.NOT_FOUND

    async def test_nonexistent_link_get_operation_link(self, api_v2_client, api_cookies):
        resp = await api_v2_client.get('/api/v2/operations/123/links/999', cookies=api_cookies)
        assert resp.status == HTTPStatus.NOT_FOUND

    async def test_update_operation_link(self, api_v2_client, api_cookies, active_link):
        original_command = str(b64decode(active_link['command']), 'utf-8')
        payload = dict(command='whoami')
        resp = await api_v2_client.patch('/api/v2/operations/123/links/456', cookies=api_cookies, json=payload)
        assert resp.status == HTTPStatus.OK
        op = (await BaseService.get_service('data_svc').locate('operations', {'id': '123'}))[0]
        assert op.chain[0].command != original_command
        assert op.chain[0].command == op.chain[0].plaintext_command == str(b64encode(payload['command'].encode()), 'utf-8')
        assert op.chain[0].id == active_link['id']
        assert op.chain[0].paw == active_link['paw']

    async def test_a_changed_command_keeps_the_ability_of_the_link(self, api_v2_client, api_cookies, active_link):
        """Only the command where the ability shows its executor changes, and that of nobody else who has the ability."""
        link = (await BaseService.get_service('data_svc').locate('operations', {'id': '123'}))[0].chain[0]
        link.ability.add_executor(Executor(name='psh', platform='windows', command='dir'))
        ability, executor = link.ability, link.executor
        before = ability.display
        resp = await api_v2_client.patch('/api/v2/operations/123/links/456', cookies=api_cookies, json=dict(command='whoami'))
        assert resp.status == HTTPStatus.OK
        after, changed = link.ability.display, link.ability.find_executor(executor.name, executor.platform)
        assert (changed, changed.command) == (link.executor, 'whoami') and ability.display == before
        commands = {(each['name'], each['platform']): each.pop('command') for each in after['executors']}
        assert commands == {(each['name'], each['platform']): each.pop('command') for each in before['executors']} | {(executor.name, executor.platform): 'whoami'}
        assert sorted(after.pop('executors'), key=str) == sorted(before.pop('executors'), key=str) and after == before

    @pytest.mark.parametrize('ability, code', [('text', HTTPStatus.BAD_REQUEST), (dict(name=['text']), HTTPStatus.UNPROCESSABLE_ENTITY)])
    async def test_a_wrong_ability_leaves_the_link(self, api_v2_client, api_cookies, active_link, ability, code):
        link = (await BaseService.get_service('data_svc').locate('operations', {'id': '123'}))[0].chain[0]
        before = link.display
        resp = await api_v2_client.patch('/api/v2/operations/123/links/456', cookies=api_cookies, json=dict(command='whoami', status=-2, ability=ability))
        assert (resp.status, link.display) == (code, before)

    @pytest.mark.parametrize('command, status, code', [('whoami', -2, HTTPStatus.FORBIDDEN), ('', -2, HTTPStatus.BAD_REQUEST), (None, -2, HTTPStatus.OK)])
    async def test_the_command_that_an_agent_has_stays(self, api_v2_client, api_cookies, active_link, command, status, code):
        """Another text would not be what runs. The same one can be sent again, as a page does that sends the whole link back."""
        link = (await BaseService.get_service('data_svc').locate('operations', {'id': '123'}))[0].chain[0]
        link.collect = link.decide
        before = link.display
        body = dict(command=before['command'] if command is None else command, ability=before['ability'], status=status)
        resp = await api_v2_client.patch('/api/v2/operations/123/links/456', cookies=api_cookies, json=body)
        changed = {} if code != HTTPStatus.OK else dict(status=status, decision=link.decision)
        assert (resp.status, link.display) == (code, dict(before, **changed))

    @pytest.mark.parametrize('status, code', [(0, HTTPStatus.OK), (1, HTTPStatus.OK), (7, HTTPStatus.BAD_REQUEST)])
    async def test_update_operation_link_status(self, api_v2_client, api_cookies, active_link, status, code):
        link = (await BaseService.get_service('data_svc').locate('operations', {'id': '123'}))[0].chain[0]
        before = link.status
        resp = await api_v2_client.patch('/api/v2/operations/123/links/456', cookies=api_cookies, json=dict(status=status))
        assert resp.status == code
        assert link.status == (status if code == HTTPStatus.OK else before)

    async def test_refused_status_leaves_the_command_of_the_link(self, api_v2_client, api_cookies, active_link):
        link = (await BaseService.get_service('data_svc').locate('operations', {'id': '123'}))[0].chain[0]
        before = link.display
        resp = await api_v2_client.patch('/api/v2/operations/123/links/456', cookies=api_cookies, json=dict(status=7, command='ls'))
        assert (resp.status, link.display) == (HTTPStatus.BAD_REQUEST, before)

    async def test_unauthorized_update_operation_link(self, api_v2_client):
        payload = dict(command='ls')
        resp = await api_v2_client.patch('/api/v2/operations/123/links/456', json=payload)
        assert resp.status == HTTPStatus.UNAUTHORIZED

    async def test_nonexistent_operation_update_operation_link(self, api_v2_client, api_cookies):
        payload = dict(command='ls')
        resp = await api_v2_client.patch('/api/v2/operations/999/links/123', json=payload, cookies=api_cookies)
        assert resp.status == HTTPStatus.NOT_FOUND

    async def test_nonexistent_link_update_operation_link(self, api_v2_client, api_cookies):
        payload = dict(command='ls')
        resp = await api_v2_client.patch('/api/v2/operations/123/links/999', json=payload, cookies=api_cookies)
        assert resp.status == HTTPStatus.NOT_FOUND

    async def test_update_finished_operation_link(self, api_v2_client, api_cookies):
        payload = dict(command='ls', status=-1)
        resp = await api_v2_client.patch('/api/v2/operations/123/links/789', json=payload, cookies=api_cookies)
        assert resp.status == HTTPStatus.FORBIDDEN

    async def test_approving_a_link_records_who_did_it(self, api_v2_client, api_cookies):
        link = (await BaseService.get_service('data_svc').locate('operations', {'id': '123'}))[0].chain[0]
        link.status = link.states['PAUSE']
        resp = await api_v2_client.patch('/api/v2/operations/123/links/456', cookies=api_cookies, json=dict(status=-3))
        decision = (await resp.json())['decision']
        assert decision.pop('set_at')
        assert decision == dict(state='approved', set_by='admin', set_by_type='account')

    async def test_discarding_a_link_over_the_old_api_records_who_did_it(self, api_v2_client, api_cookies):
        resp = await api_v2_client.put('/api/rest', cookies=api_cookies,
                                       json=dict(index='chain', link_id=Link(id='456').unique, status=-2))
        assert resp.status == HTTPStatus.OK
        link = (await BaseService.get_service('data_svc').locate('operations', {'id': '123'}))[0].chain[0]
        assert (link.status, link.decision['state'], link.decision['set_by']) == (-2, 'discarded', 'admin')

    async def test_mark_a_link_of_a_finished_operation(self, api_v2_client, api_cookies, mocker):
        operation = (await BaseService.get_service('data_svc').locate('operations', {'id': '123'}))[0]
        operation.state = operation.states['FINISHED']
        operation.chain[1].finish = '2026-01-01T00:00:00Z'
        payload = dict(state='detected', note='Alert after 2 minutes', evidence=['ALERT-4711'])
        with mocker.patch.object(BaseService.get_service('event_svc'), 'fire_event', mocker.AsyncMock()) as fire_event:
            resp = await api_v2_client.put('/api/v2/operations/123/links/789/detection', cookies=api_cookies, json=payload)
        assert resp.status == HTTPStatus.OK
        link = await resp.json()
        assert link['status'] == 0
        assert link['detection'].pop('set_at')
        assert link['detection'] == dict(payload, set_by='admin', set_by_type='account')
        fire_event.assert_called_once_with(exchange='link', queue='detection_changed', link='789', state='detected',
                                           set_by='admin')

        resp = await api_v2_client.put('/api/v2/operations/123/links/789/detection', cookies=api_cookies,
                                       json=dict(state='unknown'))
        assert (await resp.json())['detection']['state'] == 'unknown'
        assert [mark['state'] for mark in operation.chain[1].detections] == ['detected', 'unknown']

    async def test_mark_with_an_api_key(self, api_v2_client):
        operation = (await BaseService.get_service('data_svc').locate('operations', {'id': '123'}))[0]
        operation.access = operation.Access.RED
        operation.chain[1].finish = '2026-01-01T00:00:00Z'
        url, body = '/api/v2/operations/123/links/789/detection', dict(state='not_detected')
        resp = await api_v2_client.put(url, headers=dict(KEY='BLUEADMIN123'), json=body)
        assert resp.status == HTTPStatus.FORBIDDEN
        assert not operation.chain[1].detections
        resp = await api_v2_client.put(url, headers=dict(KEY='ADMIN123'), json=body)
        assert resp.status == HTTPStatus.OK
        mark = (await resp.json())['detection']
        assert (mark['set_by'], mark['set_by_type']) == ('red', 'api_key')

    async def test_mark_is_set_when_its_event_cannot_be_delivered(self, api_v2_client, api_cookies, mocker):
        operation = (await BaseService.get_service('data_svc').locate('operations', {'id': '123'}))[0]
        operation.chain[1].finish = '2026-01-01T00:00:00Z'
        with mocker.patch.object(BaseService.get_service('event_svc'), 'fire_event',
                                 mocker.AsyncMock(side_effect=ConnectionRefusedError)):
            resp = await api_v2_client.put('/api/v2/operations/123/links/789/detection', cookies=api_cookies,
                                           json=dict(state='detected'))
        assert resp.status == HTTPStatus.OK

    async def test_mark_a_link_no_agent_collected(self, api_v2_client, api_cookies):
        resp = await api_v2_client.put('/api/v2/operations/123/links/456/detection', cookies=api_cookies,
                                       json=dict(state='detected'))
        assert resp.status == HTTPStatus.BAD_REQUEST

    @pytest.mark.parametrize('body', [
        dict(),
        dict(state='seen'),
        dict(state='detected', set_by='somebody'),
        dict(state='detected', set_at='2026-01-01T00:00:00Z'),
        dict(state='detected', note='x' * 2001),
        dict(state='detected', evidence=['x'] * 11),
        dict(state='detected', evidence=['x' * 501]),
        ['detected'],
    ])
    async def test_mark_with_a_wrong_body(self, api_v2_client, api_cookies, body):
        operation = (await BaseService.get_service('data_svc').locate('operations', {'id': '123'}))[0]
        operation.chain[1].finish = '2026-01-01T00:00:00Z'
        resp = await api_v2_client.put('/api/v2/operations/123/links/789/detection', cookies=api_cookies, json=body)
        assert resp.status in (HTTPStatus.BAD_REQUEST, HTTPStatus.UNPROCESSABLE_ENTITY)
        assert not operation.chain[1].detections

    @pytest.mark.parametrize('path', ['999/links/789', '123/links/999'])
    async def test_mark_something_that_does_not_exist(self, api_v2_client, api_cookies, path):
        resp = await api_v2_client.put(f'/api/v2/operations/{path}/detection', cookies=api_cookies,
                                       json=dict(state='detected'))
        assert resp.status == HTTPStatus.NOT_FOUND

    async def test_unauthorized_mark(self, api_v2_client):
        resp = await api_v2_client.put('/api/v2/operations/123/links/789/detection', json=dict(state='detected'))
        assert resp.status == HTTPStatus.UNAUTHORIZED

    async def test_get_potential_links(self, api_v2_client, api_cookies, mocker, async_return):
        BaseService.get_service('rest_svc').build_potential_abilities = mocker.Mock()
        BaseService.get_service('rest_svc').build_potential_abilities.return_value = async_return([])
        expected_link = Link(command='d2hvYW1p', paw='123456', id='789')
        BaseService.get_service('rest_svc').build_potential_links = mocker.Mock()
        BaseService.get_service('rest_svc').build_potential_links.return_value = async_return([expected_link])
        resp = await api_v2_client.get('/api/v2/operations/123/potential-links', cookies=api_cookies)
        result = await resp.json()
        assert len(result) == 1
        assert result[0]['id'] == expected_link.id
        assert result[0]['paw'] == expected_link.paw
        assert result[0]['command'] == str(b64decode(expected_link.command), 'utf-8')

    async def test_unauthorized_get_potential_links(self, api_v2_client):
        resp = await api_v2_client.get('/api/v2/operations/123/potential-links')
        assert resp.status == HTTPStatus.UNAUTHORIZED

    async def test_nonexistent_operation_get_potential_links(self, api_v2_client, api_cookies):
        resp = await api_v2_client.get('/api/v2/operations/999/potential-links', cookies=api_cookies)
        assert resp.status == HTTPStatus.NOT_FOUND

    async def test_get_potential_links_by_paw(self, api_v2_client, api_cookies, mocker, async_return, ability, executor):
        BaseService.get_service('rest_svc').build_potential_abilities = mocker.Mock()
        BaseService.get_service('rest_svc').build_potential_abilities.return_value = async_return([])
        expected_link = Link(command='d2hvYW1p', paw='123', id='789')
        BaseService.get_service('rest_svc').build_potential_links = mocker.Mock()
        BaseService.get_service('rest_svc').build_potential_links.return_value = async_return([expected_link])
        resp = await api_v2_client.get('/api/v2/operations/123/potential-links/123', cookies=api_cookies)
        result = await resp.json()
        assert len(result) == 1
        assert result[0]['id'] == expected_link.id
        assert result[0]['paw'] == expected_link.paw
        assert result[0]['command'] == str(b64decode(expected_link.command), 'utf-8')

    async def test_unauthorized_get_potential_links_by_paw(self, api_v2_client):
        resp = await api_v2_client.get('/api/v2/operations/123/potential-links/123')
        assert resp.status == HTTPStatus.UNAUTHORIZED

    async def test_nonexistent_operation_get_potential_links_by_paw(self, api_v2_client, api_cookies):
        resp = await api_v2_client.get('/api/v2/operations/999/potential-links/123', cookies=api_cookies)
        assert resp.status == HTTPStatus.NOT_FOUND

    async def test_nonexistent_agent_get_potential_links_by_paw(self, api_v2_client, api_cookies):
        resp = await api_v2_client.get('/api/v2/operations/123/potential-links/999', cookies=api_cookies)
        assert resp.status == HTTPStatus.NOT_FOUND

    async def test_create_potential_link_with_globals(self, api_v2_client, api_cookies, mocker, async_return):
        with mocker.patch('app.objects.c_operation.Operation.apply') as mock_apply:
            mock_apply.return_value = async_return(None)
            payload = {
                "paw": "123",
                "executor": {
                    "platform": "linux",
                    "name": "sh",
                    "command": "#{server} #{paw}"
                },
                "status": -1
            }
            resp = await api_v2_client.post('/api/v2/operations/123/potential-links', cookies=api_cookies, json=payload)
            result = await resp.json()
            assert result['paw'] == payload['paw']
            assert result['id']
            assert result['ability']['name'] == 'Manual Command'
            assert result['command'] == "://None:None 123"

    async def test_create_potential_link(self, api_v2_client, api_cookies, mocker, async_return):
        with mocker.patch('app.objects.c_operation.Operation.apply') as mock_apply:
            mock_apply.return_value = async_return(None)
            payload = {
                "paw": "123",
                "executor": {
                    "platform": "linux",
                    "name": "sh",
                    "command": "ls -a"
                },
                "status": -1
            }
            resp = await api_v2_client.post('/api/v2/operations/123/potential-links', cookies=api_cookies, json=payload)
            result = await resp.json()
            assert result['paw'] == payload['paw']
            assert result['id']
            assert result['ability']['name'] == 'Manual Command'
            assert result['executor']['platform'] == payload['executor']['platform']

    async def test_unauthorized_create_potential_links(self, api_v2_client):
        payload = {
            "paw": "123",
            "executor": {
                "platform": "linux",
                "name": "sh",
                "command": "ls -a"
            },
            "status": -1
        }
        resp = await api_v2_client.post('/api/v2/operations/123/potential-links', json=payload)
        assert resp.status == HTTPStatus.UNAUTHORIZED

    async def test_nonexistent_operation_create_potential_links(self, api_v2_client, api_cookies):
        payload = {
            "paw": "123",
            "executor": {
                "platform": "linux",
                "name": "sh",
                "command": "ls -a"
            },
            "status": -1
        }
        resp = await api_v2_client.post('/api/v2/operations/999/potential-links', json=payload, cookies=api_cookies)
        assert resp.status == HTTPStatus.NOT_FOUND

    async def test_get_operation_link_result(self, api_v2_client, api_cookies, finished_link, mocker):
        with mocker.patch('app.service.file_svc.FileSvc.read_result_file') as mock_read_result:
            encoded_result = str(b64encode('user'.encode()), 'utf-8')
            mock_read_result.return_value = encoded_result
            resp = await api_v2_client.get('/api/v2/operations/123/links/789/result', cookies=api_cookies)
            assert resp.status == HTTPStatus.OK
            output = await resp.json()
            assert output['link']['id'] == finished_link['id']
            assert output['link']['paw'] == finished_link['paw']
            assert output['link']['command'] == str(b64decode(finished_link['command']), 'utf-8')
            assert output['result'] == encoded_result

    async def test_unauthorized_get_operation_link_result(self, api_v2_client, finished_link):
        resp = await api_v2_client.get('/api/v2/operations/123/links/789/result')
        assert resp.status == HTTPStatus.UNAUTHORIZED

    async def test_get_operation_link_no_result(self, api_v2_client, api_cookies, active_link):
        resp = await api_v2_client.get('/api/v2/operations/123/links/456/result', cookies=api_cookies)
        assert resp.status == HTTPStatus.OK
        output = await resp.json()
        assert output['result'] == ''
        assert output['link']['paw'] == active_link['paw']
        assert output['link']['id'] == active_link['id']
        assert output['link']['command'] == str(b64decode(active_link['command']), 'utf-8')

    async def test_nonexistent_get_operation_link_result(self, api_v2_client, api_cookies):
        resp = await api_v2_client.get('/api/v2/operations/123/links/999/result', cookies=api_cookies)
        assert resp.status == HTTPStatus.NOT_FOUND

    async def _get_operation(self):
        return (await BaseService.get_service('data_svc').locate('operations', {'id': '123'}))[0]

    async def test_operation_with_a_missing_objective_is_not_created(self, api_v2_client, api_cookies):
        data_svc = BaseService.get_service('data_svc')
        await data_svc.store(Adversary(adversary_id='no-objective', name='no objective', objective='gone'))
        payload = dict(name='post_test', planner={'id': '123'}, adversary={'adversary_id': 'no-objective'}, source={'id': '123'})
        resp = await api_v2_client.post('/api/v2/operations', cookies=api_cookies, json=payload)
        assert resp.status == HTTPStatus.BAD_REQUEST
        assert 'gone' in (await resp.json())['error']
        assert len(await data_svc.locate('operations')) == 1

    async def test_limits_can_only_become_tighter(self, api_v2_client, api_cookies):
        operation = await self._get_operation()
        operation.objective = Objective(id='123', name='test', limits=dict(max_steps=5))
        for limits, status, expected in (
                (dict(max_steps=6), HTTPStatus.FORBIDDEN, dict(max_steps=5)),
                (dict(max_steps=4, max_minutes=60), HTTPStatus.OK, dict(max_steps=4, max_minutes=60)),
                (dict(max_steps=3, max_minutes=61), HTTPStatus.FORBIDDEN, dict(max_steps=4, max_minutes=60)),
                (dict(max_steps=None), HTTPStatus.BAD_REQUEST, dict(max_steps=4, max_minutes=60)),
                (dict(max_steps='3'), HTTPStatus.BAD_REQUEST, dict(max_steps=4, max_minutes=60)),
                (None, HTTPStatus.BAD_REQUEST, dict(max_steps=4, max_minutes=60)),
                ({}, HTTPStatus.OK, dict(max_steps=4, max_minutes=60))):
            resp = await api_v2_client.patch('/api/v2/operations/123', cookies=api_cookies,
                                             json=dict(objective=dict(limits=limits, goals=[], id='other')))
            assert resp.status == status, limits
            assert operation.objective.limits == expected
            assert operation.objective.id == '123'
        shown = await (await api_v2_client.get('/api/v2/operations/123', cookies=api_cookies)).json()
        assert shown['objective']['limits'] == dict(max_steps=4, max_minutes=60)
        assert shown['progress'] == dict(steps_used=0, minutes_used=0, goals=[])

    async def test_limits_of_an_objective_that_cannot_be_read(self, api_v2_client, api_cookies):
        operation = await self._get_operation()
        operation.objective = Objective(id='123', name='test')
        operation.objective.limits = None
        shown = await (await api_v2_client.get('/api/v2/operations/123', cookies=api_cookies)).json()
        for objective, status in ((shown['objective'], HTTPStatus.OK), (dict(limits=dict(max_steps=1)), HTTPStatus.BAD_REQUEST)):
            resp = await api_v2_client.patch('/api/v2/operations/123', cookies=api_cookies, json=dict(objective=objective))
            assert resp.status == status
            assert operation.objective.limits is None
        assert 'cannot be read' in (await resp.json())['error']

    async def test_step_outside_the_limits_is_refused_and_not_added(self, api_v2_client, api_cookies, mocker):
        operation = await self._get_operation()
        operation.objective = Objective(id='123', name='test', limits=dict(max_steps=1))
        steps = len(operation.chain)
        payload = dict(paw='123', executor=dict(platform='linux', name='sh', command='ls -a'))
        for used, cleanup in ((0, 1), (1, 0)):
            with mocker.patch('app.objects.c_operation.Operation.steps_used', used):
                resp = await api_v2_client.post('/api/v2/operations/123/potential-links', cookies=api_cookies,
                                                json=dict(payload, executor=dict(payload['executor']), cleanup=cleanup))
                assert resp.status == HTTPStatus.FORBIDDEN
                assert 'limit' in (await resp.json())['error']
        assert len(operation.chain) == steps
