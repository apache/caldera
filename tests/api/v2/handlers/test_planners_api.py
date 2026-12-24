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

import os
import pytest
import yaml

from http import HTTPStatus
from unittest.mock import AsyncMock, patch

from app.objects.c_planner import Planner
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld


@pytest.fixture
def test_planner(event_loop, api_v2_client):
    planner = Planner(name="123test planner", planner_id="123", description="a test planner", plugin="planner")
    event_loop.run_until_complete(BaseService.get_service('data_svc').store(planner))
    yield planner

    # Planner cleanup
    if os.path.exists('data/planners/123.yml'):
        try:
            os.remove('data/planners/123.yml')
        except OSError:
            pass


@pytest.fixture
def test_planner_2(event_loop, api_v2_client):
    planner = Planner(name="atomic", planner_id="456", description="an alphabetically superior test planner (fake)",
                      plugin="planner")
    event_loop.run_until_complete(BaseService.get_service('data_svc').store(planner))
    return planner


@pytest.fixture
def expected_test_planner_dump(test_planner):
    return test_planner.display_schema.dump(test_planner)


@pytest.fixture
def updated_planner(test_planner):
    planner_dict = test_planner.schema.dump(test_planner)
    planner_dict.update(dict(description="a test planner with updated description"))
    return planner_dict


class TestPlannersApi:
    async def test_get_planners(self, api_v2_client, api_cookies, test_planner, expected_test_planner_dump):
        resp = await api_v2_client.get('/api/v2/planners', cookies=api_cookies)
        planners_list = await resp.json()
        assert len(planners_list) == 1
        planner_dict = planners_list[0]
        assert planner_dict == expected_test_planner_dump

    async def test_unauthorized_get_planners(self, api_v2_client, test_planner):
        resp = await api_v2_client.get('/api/v2/planners')
        assert resp.status == HTTPStatus.UNAUTHORIZED

    async def test_get_planner_by_id(self, api_v2_client, api_cookies, test_planner, expected_test_planner_dump):
        resp = await api_v2_client.get('/api/v2/planners/123', cookies=api_cookies)
        planner_dict = await resp.json()
        assert planner_dict == expected_test_planner_dump

    async def test_unauthorized_get_planner_by_id(self, api_v2_client, test_planner):
        resp = await api_v2_client.get('/api/v2/planners/123')
        assert resp.status == HTTPStatus.UNAUTHORIZED

    async def test_get_nonexistent_planner_by_id(self, api_v2_client, api_cookies):
        resp = await api_v2_client.get('/api/v2/planners/999', cookies=api_cookies)
        assert resp.status == HTTPStatus.NOT_FOUND

    async def test_planner_defaults(self, api_v2_client, api_cookies, test_planner, test_planner_2):
        resp = await api_v2_client.get('/api/v2/planners', cookies=api_cookies)
        planners_list = await resp.json()
        assert len(planners_list) == 2
        assert planners_list[0]["id"] == "456"
        assert planners_list[0]["name"][0] > planners_list[1]["name"][0]  # prove that this wasn't an alphabetical sort

    async def test_update_planner(self, api_v2_client, api_cookies, test_planner, updated_planner, mocker):
        with mocker.patch('app.api.v2.managers.base_api_manager.BaseApiManager.strip_yml') as mock_strip_yml:
            mock_strip_yml.return_value = [test_planner.schema.dump(test_planner)]
            resp = await api_v2_client.patch('/api/v2/planners/123', cookies=api_cookies, json=updated_planner)
            assert resp.status == HTTPStatus.OK
            planner = (await BaseService.get_service('data_svc').locate('planners'))[0]
            assert planner.description == updated_planner["description"]

    @pytest.mark.parametrize('name, status, error', [
        ('renamed', HTTPStatus.OK, None),
        ('123test planner', HTTPStatus.OK, None),
        ('atomic', HTTPStatus.BAD_REQUEST, 'another planner is named atomic'),
        ('', HTTPStatus.BAD_REQUEST, 'due to missing name'),
    ])
    async def test_rename_planner(self, api_v2_client, api_cookies, test_planner, test_planner_2, mocker, name, status, error):
        """A planner can have any name that no other planner has."""
        with mocker.patch('app.api.v2.managers.base_api_manager.BaseApiManager.strip_yml',
                          return_value=[test_planner.schema.dump(test_planner)]):
            resp = await api_v2_client.patch('/api/v2/planners/123', cookies=api_cookies, json={'name': name})
            answer = await resp.json()
        assert resp.status == status
        assert error in answer['error'] if error else answer['name'] == name
        names = {p.planner_id: p.name for p in await BaseService.get_service('data_svc').locate('planners')}
        assert names == {'123': '123test planner' if error else name, '456': 'atomic'}

    async def test_rename_one_of_two_planners_with_the_same_id(self, api_v2_client, api_cookies, monkeypatch, tmp_path):
        """The planner of the file with this id gets the new name, also in the saved state. The other one stays, and a refused change
        leaves both as they were."""
        monkeypatch.chdir(tmp_path)
        data_svc, app_svc = BaseService.get_service('data_svc'), BaseService.get_service('app_svc')
        planners = [Planner(name='copy', planner_id='1', module='own'), Planner(name='shipped', planner_id='1', module='app.planners.atomic')]
        for planner in planners:
            planner.access = BaseWorld.Access.RED
            await data_svc.store(planner)
        path = tmp_path / 'data' / 'planners' / '1.yml'
        path.parent.mkdir(parents=True)
        path.write_text(yaml.dump(dict(id='1', name='shipped', module='app.planners.atomic')))
        for sent, status, names in ((dict(name='copy'), HTTPStatus.BAD_REQUEST, ['copy', 'shipped']),
                                    (dict(name='renamed', params={'a': 1}), HTTPStatus.OK, ['copy', 'renamed'])):
            with patch.object(app_svc, 'save_state', new_callable=AsyncMock) as save_state:
                resp = await api_v2_client.patch('/api/v2/planners/1', cookies=api_cookies, json=sent)
            assert resp.status == status
            assert [p.name for p in await data_svc.locate('planners')] == names
            assert yaml.safe_load(path.read_text())['name'] == names[1]
            assert save_state.await_count == (status == HTTPStatus.OK)
        assert (await resp.json())['name'] == 'renamed'
        assert await data_svc.locate('planners') == planners
        assert [(p.module, p.params) for p in planners] == [('own', {}), ('app.planners.atomic', {'a': 1})]
        planners[1].access, before = BaseWorld.Access.BLUE, path.read_text()
        assert (await api_v2_client.patch('/api/v2/planners/1', cookies=api_cookies, json=dict(description='new'))).status == HTTPStatus.NOT_FOUND
        assert path.read_text() == before and not any(p.description for p in planners)
        planners[1].access = BaseWorld.Access.RED
        with patch.object(data_svc, 'load_yaml_file', side_effect=OSError):
            assert (await api_v2_client.patch('/api/v2/planners/1', cookies=api_cookies, json=dict(name='again'))).status >= 500
        assert [p.name for p in planners] == ['copy', 'renamed']

    async def test_update_planner_cannot_set_module(self, api_v2_client, api_cookies, test_planner, mocker):
        # A PATCH keeps the planner's stored `module`, while a legitimate field
        # in the same request still updates.
        disk_data = test_planner.schema.dump(test_planner)
        disk_data['module'] = 'plugins.stockpile.app.planners.atomic'
        with mocker.patch('app.api.v2.managers.base_api_manager.BaseApiManager.strip_yml') as mock_strip_yml:
            mock_strip_yml.return_value = [disk_data]
            resp = await api_v2_client.patch('/api/v2/planners/123', cookies=api_cookies,
                                             json={'module': 'os', 'description': 'a legitimate update'})
            assert resp.status == HTTPStatus.OK

            # The on-disk record (what a future reload/restart picks module up
            # from) must still carry the original module, not the client's.
            with open('data/planners/123.yml') as fle:
                saved_planner = yaml.safe_load(fle)
            assert saved_planner['module'] == 'plugins.stockpile.app.planners.atomic'
            assert saved_planner['module'] != 'os'
            assert saved_planner['description'] == 'a legitimate update'

            planner = (await BaseService.get_service('data_svc').locate('planners'))[0]
            assert planner.description == 'a legitimate update'

    async def test_update_planner_cannot_set_id(self, api_v2_client, api_cookies, test_planner, mocker):
        # `id` is what the on-disk filename and future planner_id lookups key
        # off of, so a PATCH does not change it,
        # even while a legitimate field in the same request still updates.
        disk_data = test_planner.schema.dump(test_planner)
        with mocker.patch('app.api.v2.managers.base_api_manager.BaseApiManager.strip_yml') as mock_strip_yml:
            mock_strip_yml.return_value = [disk_data]
            resp = await api_v2_client.patch('/api/v2/planners/123', cookies=api_cookies,
                                             json={'id': 'client-chosen-id', 'description': 'a legitimate update'})
            assert resp.status == HTTPStatus.OK

            # The on-disk record (what a future reload/restart picks id up
            # from) must still carry the original id, not the client's.
            with open('data/planners/123.yml') as fle:
                saved_planner = yaml.safe_load(fle)
            assert saved_planner['id'] == '123'
            assert saved_planner['id'] != 'client-chosen-id'
            assert saved_planner['description'] == 'a legitimate update'

            planner = (await BaseService.get_service('data_svc').locate('planners'))[0]
            assert planner.planner_id == '123'
            assert planner.description == 'a legitimate update'

    async def test_update_planner_ignores_unknown_fields(self, api_v2_client, api_cookies, test_planner, mocker):
        disk_data = test_planner.schema.dump(test_planner)
        with mocker.patch('app.api.v2.managers.base_api_manager.BaseApiManager.strip_yml') as mock_strip_yml:
            mock_strip_yml.return_value = [disk_data]
            resp = await api_v2_client.patch('/api/v2/planners/123', cookies=api_cookies,
                                             json={'not_a_planner_field': 'x', 'description': 'an update'})
            assert resp.status == HTTPStatus.OK
            with open('data/planners/123.yml') as fle:
                saved_planner = yaml.safe_load(fle)
            assert 'not_a_planner_field' not in saved_planner
            assert saved_planner['description'] == 'an update'

    async def test_unauthorized_update_planner(self, api_v2_client, updated_planner):
        resp = await api_v2_client.patch('/api/v2/planners/123', json=updated_planner)
        assert resp.status == HTTPStatus.UNAUTHORIZED

    async def test_update_nonexistent_planner(self, api_v2_client, api_cookies, updated_planner):
        resp = await api_v2_client.patch('/api/v2/planners/999', cookies=api_cookies, json=updated_planner)
        assert resp.status == HTTPStatus.NOT_FOUND
