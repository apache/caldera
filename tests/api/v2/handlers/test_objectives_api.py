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

import pathlib

import pytest
import yaml

from http import HTTPStatus

from app.objects.c_adversary import DEFAULT_OBJECTIVE_ID
from app.objects.c_objective import Objective, ObjectiveSchema
from app.objects.secondclass.c_goal import Goal
from app.utility.base_service import BaseService


@pytest.fixture
def new_objective_payload():
    test_goal = Goal(target='new goal', value='in_progress')
    return {
        'id': '456',
        'name': 'new test objective',
        'description': 'a new test objective',
        'goals': [test_goal.schema.dump(test_goal)]
    }


@pytest.fixture
def expected_new_objective_dump(new_objective_payload):
    objective = ObjectiveSchema().load(new_objective_payload)
    return objective.schema.dump(objective)


@pytest.fixture
def updated_objective_payload(test_objective, test_goal):
    objective_data = test_objective.schema.dump(test_objective)
    updated_goal = Goal(target='updated target', value='complete')
    objective_data.update(dict(name='an updated test objective',
                               description='a test objective that has been updated',
                               goals=[updated_goal.schema.dump(updated_goal)]))
    return objective_data


@pytest.fixture
def replaced_objective_payload(test_objective):
    objective_data = test_objective.schema.dump(test_objective)
    test_goal = Goal(target='replaced target', value='in_progress')
    objective_data.update(dict(name='replaced test objective',
                               description='a test objective that has been replaced',
                               goals=[test_goal.schema.dump(test_goal)]))
    return objective_data


@pytest.fixture
def test_goal():
    return Goal(target='test target', value='in_progress')


@pytest.fixture
def test_objective(event_loop, test_goal):
    objective = Objective(id='123', name='test objective', description='a test objective', goals=[test_goal])
    event_loop.run_until_complete(BaseService.get_service('data_svc').store(objective))
    return objective


@pytest.fixture
def expected_test_objective_dump(test_objective):
    return test_objective.schema.dump(test_objective)


class TestObjectivesApi:
    async def test_get_objectives(self, api_v2_client, api_cookies, test_objective, expected_test_objective_dump):
        resp = await api_v2_client.get('/api/v2/objectives', cookies=api_cookies)
        objectives_list = await resp.json()
        assert len(objectives_list) == 1
        objective_dict = objectives_list[0]
        assert objective_dict == expected_test_objective_dump

    async def test_unauthorized_get_objectives(self, api_v2_client, test_objective):
        resp = await api_v2_client.get('/api/v2/objectives')
        assert resp.status == HTTPStatus.UNAUTHORIZED

    async def test_get_objective_by_id(self, api_v2_client, api_cookies, test_objective, expected_test_objective_dump):
        resp = await api_v2_client.get('/api/v2/objectives/123', cookies=api_cookies)
        objective_dict = await resp.json()
        assert objective_dict == expected_test_objective_dump

    async def test_unauthorized_get_objective_by_id(self, api_v2_client, test_objective):
        resp = await api_v2_client.get('/api/v2/objectives/123')
        assert resp.status == HTTPStatus.UNAUTHORIZED

    async def test_get_nonexistent_objective_by_id(self, api_v2_client, api_cookies):
        resp = await api_v2_client.get('/api/v2/objectives/999', cookies=api_cookies)
        assert resp.status == HTTPStatus.NOT_FOUND

    async def test_create_objective(self, api_v2_client, api_cookies, new_objective_payload,
                                    expected_new_objective_dump):
        resp = await api_v2_client.post('/api/v2/objectives', cookies=api_cookies, json=new_objective_payload)
        assert resp.status == HTTPStatus.OK
        objective_data = await resp.json()
        assert objective_data == expected_new_objective_dump
        stored_objective = (await BaseService.get_service('data_svc').locate('objectives', {'id': '456'}))[0]
        assert stored_objective.schema.dump(stored_objective) == expected_new_objective_dump

    async def test_unauthorized_create_objective(self, api_v2_client, new_objective_payload):
        resp = await api_v2_client.post('/api/v2/objectives', json=new_objective_payload)
        assert resp.status == HTTPStatus.UNAUTHORIZED

    async def test_create_duplicate_objective(self, api_v2_client, api_cookies, test_objective):
        payload = test_objective.schema.dump(test_objective)
        resp = await api_v2_client.post('/api/v2/objectives', cookies=api_cookies, json=payload)
        assert resp.status == HTTPStatus.BAD_REQUEST

    async def test_update_objective(self, api_v2_client, api_cookies, test_objective, updated_objective_payload,
                                    mocker):
        with mocker.patch('app.api.v2.managers.base_api_manager.BaseApiManager.strip_yml') as mock_strip_yml:
            mock_strip_yml.return_value = [test_objective.schema.dump(test_objective)]
            resp = await api_v2_client.patch('/api/v2/objectives/123', cookies=api_cookies,
                                             json=updated_objective_payload)
            assert resp.status == HTTPStatus.OK
            objective = await resp.json()
            assert objective == updated_objective_payload
            stored_objective = (await BaseService.get_service('data_svc').locate('objectives', {'id': '123'}))[0]
            assert stored_objective.schema.dump(stored_objective) == updated_objective_payload

    async def test_unauthorized_update_objective(self, api_v2_client, test_objective, updated_objective_payload):
        resp = await api_v2_client.patch('/api/v2/objectives/123', json=updated_objective_payload)
        assert resp.status == HTTPStatus.UNAUTHORIZED

    async def test_update_nonexistent_objective(self, api_v2_client, api_cookies, updated_objective_payload):
        resp = await api_v2_client.patch('/api/v2/objectives/999', cookies=api_cookies, json=updated_objective_payload)
        assert resp.status == HTTPStatus.NOT_FOUND

    async def test_replace_objective(self, api_v2_client, api_cookies, test_objective, replaced_objective_payload):
        resp = await api_v2_client.put('/api/v2/objectives/123', cookies=api_cookies, json=replaced_objective_payload)
        assert resp.status == HTTPStatus.OK
        objective = await resp.json()
        assert objective == replaced_objective_payload
        stored_objective = (await BaseService.get_service('data_svc').locate('objectives', {'id': '123'}))[0]
        assert stored_objective.schema.dump(stored_objective) == replaced_objective_payload

    async def test_unauthorized_replace_objective(self, api_v2_client, test_objective, replaced_objective_payload):
        resp = await api_v2_client.put('/api/v2/objectives/123', json=replaced_objective_payload)
        assert resp.status == HTTPStatus.UNAUTHORIZED

    async def test_replace_nonexistent_objective(self, api_v2_client, api_cookies, new_objective_payload,
                                                 expected_new_objective_dump):
        resp = await api_v2_client.put('/api/v2/objectives/456', cookies=api_cookies, json=new_objective_payload)
        assert resp.status == HTTPStatus.OK
        objective = await resp.json()
        assert objective == expected_new_objective_dump
        stored_objective = (await BaseService.get_service('data_svc').locate('objectives', {'id': '456'}))[0]
        assert stored_objective.schema.dump(stored_objective) == expected_new_objective_dump

    @pytest.mark.parametrize('method, url', [('post', '/api/v2/objectives'), ('put', '/api/v2/objectives/limited'),
                                             ('patch', '/api/v2/objectives/123')])
    @pytest.mark.parametrize('limits', [dict(max_steps=0), dict(max_minutes='ten'), dict(max_hosts=2), None])
    async def test_limits_that_cannot_be_read_are_refused(self, api_v2_client, api_cookies, test_objective, method, url,
                                                          limits):
        resp = await api_v2_client.request(method, url, cookies=api_cookies, json=dict(name='limited', limits=limits))
        assert resp.status == HTTPStatus.UNPROCESSABLE_ENTITY
        assert [o.limits for o in await BaseService.get_service('data_svc').locate('objectives')] == [{}]

    @pytest.mark.parametrize('method, url', [('post', '/api/v2/objectives'), ('put', '/api/v2/objectives/456'),
                                             ('patch', '/api/v2/objectives/123')])
    async def test_unknown_operator_is_refused(self, api_v2_client, api_cookies, test_objective, new_objective_payload, method, url):
        before = [o.display for o in await BaseService.get_service('data_svc').locate('objectives')]
        for operator in ('=>', '', 'IN', '===', ' =='):
            new_objective_payload['goals'][0]['operator'] = operator
            resp = await api_v2_client.request(method, url, cookies=api_cookies, json=new_objective_payload)
            assert resp.status == HTTPStatus.UNPROCESSABLE_ENTITY
            assert f'Unknown operator "{operator}". Use one of these' in (await resp.json())['json']['goals']['0']['operator'][0]
        assert [o.display for o in await BaseService.get_service('data_svc').locate('objectives')] == before

    async def test_only_put_removes_limits(self, api_v2_client, api_cookies, new_objective_payload):
        for method, limits, expected in (
                ('put', dict(max_steps=5, max_minutes=60), dict(max_steps=5, max_minutes=60)),
                ('patch', dict(max_steps=3), dict(max_steps=3, max_minutes=60)),
                ('patch', dict(max_minutes=90), dict(max_steps=3, max_minutes=90)),
                ('patch', {}, dict(max_steps=3, max_minutes=90)),
                ('patch', None, dict(max_steps=3, max_minutes=90)),
                ('put', dict(max_steps=2), dict(max_steps=2)),
                ('put', None, {})):
            payload = dict(new_objective_payload, **({} if limits is None else dict(limits=limits)))
            resp = await api_v2_client.request(method, '/api/v2/objectives/456', cookies=api_cookies, json=payload)
            assert resp.status == HTTPStatus.OK
            assert (await resp.json())['limits'] == expected

    async def test_objective_without_a_file_can_be_changed(self, api_v2_client, api_cookies, monkeypatch, tmp_path):
        """The default objective is made by the server, so it has no file at first."""
        monkeypatch.chdir(tmp_path)
        pathlib.Path('data/objectives').mkdir(parents=True)
        data_svc = BaseService.get_service('data_svc')
        await data_svc._verify_default_objective_exists()
        objective = (await data_svc.locate('objectives'))[0]
        objective.access, objective.limits = data_svc.Access.RED, dict(max_minutes=90)
        url = '/api/v2/objectives/' + DEFAULT_OBJECTIVE_ID
        expected = await (await api_v2_client.get(url, cookies=api_cookies)).json()
        for change in (dict(limits=dict(max_steps=3)), dict(description='changed'), dict(limits=dict(max_minutes=60))):
            resp = await api_v2_client.patch(url, cookies=api_cookies, json=change)
            assert resp.status == HTTPStatus.OK
            expected.update({**change, 'limits': {**expected['limits'], **change.get('limits', {})}})
            assert await resp.json() == expected
        stored = yaml.safe_load(pathlib.Path('data/objectives', DEFAULT_OBJECTIVE_ID + '.yml').read_text())
        assert stored['limits'] == dict(max_steps=3, max_minutes=60)
        assert not {'percentage', 'run_every_step'} & set(stored)
        assert [objective.run_every_step for objective in await data_svc.locate('objectives')] == [True]

    @pytest.mark.parametrize('content', ['id: "123"\nname: [\n', '', 'text', 'id: "123"\nlimits: {max_steps: ten, max_minutes: 5}\n', None])
    async def test_objective_with_an_unreadable_file(self, api_v2_client, api_cookies, test_objective, monkeypatch, tmp_path, content):
        """PATCH is refused and leaves the file alone, as long as the result could not be read. PUT repairs it."""
        monkeypatch.chdir(tmp_path)
        path = pathlib.Path('data/objectives/123.yml')
        path.parent.mkdir(parents=True)
        if content is not None:
            path.write_text(content)
        test_objective.access, test_objective.limits = BaseService.Access.RED, None
        for change in (dict(name='new'), dict(limits=dict(max_minutes=9))):
            resp = await api_v2_client.patch('/api/v2/objectives/123', cookies=api_cookies, json=change)
            assert resp.status == HTTPStatus.BAD_REQUEST
            assert 'PUT' in (await resp.json())['error']
            assert (path.read_text() if path.exists() else None) == content
            assert test_objective.limits is None
        resp = await api_v2_client.put('/api/v2/objectives/123', cookies=api_cookies, json=dict(name='new', limits=dict(max_steps=3)))
        assert resp.status == HTTPStatus.OK
        assert test_objective.limits == yaml.safe_load(path.read_text())['limits'] == dict(max_steps=3)
