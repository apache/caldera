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

import glob
import os
import pytest

from http import HTTPStatus

from app.objects.c_ability import Ability
from app.objects.c_adversary import Adversary
from app.objects.c_objective import Objective
from app.objects.c_planner import Planner
from app.objects.c_source import Source
from app.utility.base_service import BaseService

STEP = {'ability_id': '123', 'metadata': {'step_id': 'a', 'executor_facts': {'linux': [{'trait': 'a.b', 'value': 'c'}]}}}
FULL_STEP = {'ability_id': '123', 'name': 'own name', 'note': 'own note',
             'metadata': {'step_id': 'b', 'group': 'files', 'later': 'kept', 'executor_facts': {
                 'linux': [{'trait': 'a.b', 'value': 'café'}, {'trait': 'a.c', 'value': '\\'}], 'windows': [], 'darwin': []}}}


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
