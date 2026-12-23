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

from http import HTTPStatus

from app.objects.c_adversary import AdversarySchema, Adversary
from app.utility.base_service import BaseService


def adversary_file_cleanup(adversary_id):
    file_path = f'data/adversaries/{adversary_id}.yml'
    if os.path.exists(file_path):
        try:
            os.remove(file_path)
        except OSError:
            pass


@pytest.fixture
def updated_adversary_payload():
    return {
        'name': 'test updated adversary',
        'description': 'an updated adversary',
        'objective': '00000000-0000-0000-0000-000000000000',
        'tags': ['test tag'],
        'atomic_ordering': ['123']
    }


@pytest.fixture
def invalid_updated_adversary_payload(updated_adversary_payload):
    payload = updated_adversary_payload.copy()
    payload['id'] = '000'
    return payload


@pytest.fixture
def expected_updated_adversary_dump(test_adversary, updated_adversary_payload):
    adversary_dict = test_adversary.schema.dump(test_adversary)
    adversary_dict.update(updated_adversary_payload)
    return adversary_dict


@pytest.fixture
def new_adversary_payload():
    yield {
        'name': 'test new adversary',
        'description': 'a new adversary',
        'adversary_id': '456',
        'objective': '495a9828-cab1-44dd-a0ca-66e58177d8cc',
        'tags': [],
        'atomic_ordering': [],
        'plugin': ''
    }

    adversary_file_cleanup('456')


@pytest.fixture
def expected_new_adversary_dump(new_adversary_payload):
    adversary = Adversary.load(new_adversary_payload)
    return adversary.schema.dump(adversary)


@pytest.fixture
def new_adversary_duplicate_id_payload():
    yield {
        'name': 'test new adversary',
        'description': 'a new adversary with an invalid payload',
        'adversary_id': '456',
        'id': '000',
        'objective': '495a9828-cab1-44dd-a0ca-66e58177d8cc',
        'tags': [],
        'atomic_ordering': [],
        'plugin': ''
    }

    adversary_file_cleanup('456')


@pytest.fixture
def expected_new_duplicate_id_adversary_dump(new_adversary_duplicate_id_payload):
    payload = new_adversary_duplicate_id_payload.copy()
    payload.pop('id')
    adversary = Adversary.load(payload)
    return adversary.schema.dump(adversary)


@pytest.fixture
def test_adversary(event_loop):
    expected_adversary = {'name': 'test',
                          'description': 'an empty adversary profile',
                          'adversary_id': '123',
                          'objective': '495a9828-cab1-44dd-a0ca-66e58177d8cc',
                          'tags': [],
                          'atomic_ordering': [],
                          'plugin': ''}
    test_adversary = AdversarySchema().load(expected_adversary)
    event_loop.run_until_complete(BaseService.get_service('data_svc').store(test_adversary))
    yield test_adversary

    adversary_file_cleanup(test_adversary.adversary_id)


class TestAdversariesApi:
    async def test_get_adversaries(self, api_v2_client, api_cookies, test_adversary):
        resp = await api_v2_client.get('/api/v2/adversaries', cookies=api_cookies)
        assert resp.status == HTTPStatus.OK
        output = await resp.json()
        assert len(output) == 1
        adversary_dict = output[0]
        assert adversary_dict == test_adversary.schema.dump(test_adversary)

    async def test_unauthorized_get_adversaries(self, api_v2_client, test_adversary):
        resp = await api_v2_client.get('/api/v2/adversaries')
        assert resp.status == HTTPStatus.UNAUTHORIZED

    async def test_get_adversary_by_id(self, api_v2_client, api_cookies, test_adversary):
        resp = await api_v2_client.get('/api/v2/adversaries/123', cookies=api_cookies)
        assert resp.status == HTTPStatus.OK
        output = await resp.json()
        assert output == test_adversary.schema.dump(test_adversary)

    async def test_unauthorized_get_adversary_by_id(self, api_v2_client, test_adversary):
        resp = await api_v2_client.get('/api/v2/adversaries/123')
        assert resp.status == HTTPStatus.UNAUTHORIZED

    async def test_get_nonexistent_adversary_by_id(self, api_v2_client, api_cookies, test_adversary):
        resp = await api_v2_client.get('/api/v2/adversaries/999', cookies=api_cookies)
        assert resp.status == HTTPStatus.NOT_FOUND

    async def test_create_adversary(self, api_v2_client, api_cookies, test_adversary, new_adversary_payload,
                                    expected_new_adversary_dump):
        resp = await api_v2_client.post('/api/v2/adversaries', cookies=api_cookies, json=new_adversary_payload)
        assert resp.status == HTTPStatus.OK
        output = await resp.json()
        assert await BaseService.get_service('data_svc').locate('adversaries',
                                                                match={'adversary_id': output['adversary_id']})
        assert output == expected_new_adversary_dump

    async def test_create_adversary_with_invalid_payload(self, api_v2_client, api_cookies, test_adversary,
                                                         new_adversary_duplicate_id_payload,
                                                         expected_new_duplicate_id_adversary_dump):
        resp = await api_v2_client.post('/api/v2/adversaries', cookies=api_cookies,
                                        json=new_adversary_duplicate_id_payload)
        assert resp.status == HTTPStatus.OK
        invalid_id = new_adversary_duplicate_id_payload['id']
        assert not (await BaseService.get_service('data_svc').locate('adversaries',
                                                                     match={'adversary_id': invalid_id}))
        output = await resp.json()
        assert await BaseService.get_service('data_svc').locate('adversaries',
                                                                match={'adversary_id': output['adversary_id']})
        assert output == expected_new_duplicate_id_adversary_dump

    async def test_unauthorized_create_adversary(self, api_v2_client, test_adversary, new_adversary_payload):
        resp = await api_v2_client.post('/api/v2/adversaries', json=new_adversary_payload)
        assert resp.status == HTTPStatus.UNAUTHORIZED

    async def test_create_duplicate_adversary(self, api_v2_client, api_cookies, test_adversary, new_adversary_payload):
        new_adversary_payload['adversary_id'] = test_adversary.adversary_id
        resp = await api_v2_client.post('/api/v2/adversaries', cookies=api_cookies, json=new_adversary_payload)
        assert resp.status == HTTPStatus.BAD_REQUEST

    async def test_update_adversary(self, api_v2_client, api_cookies, test_adversary, updated_adversary_payload,
                                    mocker, expected_updated_adversary_dump):
        with mocker.patch('app.api.v2.managers.adversary_api_manager.AdversaryApiManager.strip_yml') as mock_strip_yml:
            mock_strip_yml.return_value = [test_adversary.schema.dump(test_adversary)]
            with mocker.patch('app.objects.c_adversary.Adversary.verify') as mock_verify:
                mock_verify.return_value = None
                resp = await api_v2_client.patch('/api/v2/adversaries/123', cookies=api_cookies,
                                                 json=updated_adversary_payload)
                assert resp.status == HTTPStatus.OK
                output = await resp.json()
                assert output == expected_updated_adversary_dump

    async def test_update_adversary_invalid_payload(self, api_v2_client, api_cookies, test_adversary,
                                                    updated_adversary_payload, invalid_updated_adversary_payload,
                                                    mocker, expected_updated_adversary_dump):
        with mocker.patch('app.api.v2.managers.adversary_api_manager.AdversaryApiManager.strip_yml') as mock_strip_yml:
            mock_strip_yml.return_value = [test_adversary.schema.dump(test_adversary)]
            with mocker.patch('app.objects.c_adversary.Adversary.verify') as mock_verify:
                mock_verify.return_value = None
                resp = await api_v2_client.patch(f'/api/v2/adversaries/{test_adversary.adversary_id}',
                                                 cookies=api_cookies, json=invalid_updated_adversary_payload)
                assert resp.status == HTTPStatus.OK
                output = await resp.json()
                assert output == expected_updated_adversary_dump
                invalid_id = invalid_updated_adversary_payload['id']
                assert not (await BaseService.get_service('data_svc').locate('adversaries',
                                                                             match={'adversary_id': invalid_id}))

    async def test_unauthorized_update_adversary(self, api_v2_client, test_adversary, updated_adversary_payload):
        resp = await api_v2_client.patch('/api/v2/adversaries/123', json=updated_adversary_payload)
        assert resp.status == HTTPStatus.UNAUTHORIZED

    async def test_update_nonexistent_adversary(self, api_v2_client, api_cookies, updated_adversary_payload):
        resp = await api_v2_client.patch('/api/v2/adversaries/999', json=updated_adversary_payload)
        assert resp.status == HTTPStatus.NOT_FOUND

    async def test_create_or_update_existing_adversary(self, api_v2_client, api_cookies, test_adversary, mocker,
                                                       updated_adversary_payload, expected_updated_adversary_dump):
        with mocker.patch('app.objects.c_adversary.Adversary.verify') as mock_verify:
            mock_verify.return_value = None
            resp = await api_v2_client.put('/api/v2/adversaries/123', cookies=api_cookies,
                                           json=updated_adversary_payload)
            assert resp.status == HTTPStatus.OK
            output = await resp.json()
            assert output == expected_updated_adversary_dump

    async def test_create_or_update_adversary_with_invalid_payload(self, api_v2_client, api_cookies, mocker,
                                                                   new_adversary_duplicate_id_payload,
                                                                   expected_new_duplicate_id_adversary_dump):
        with mocker.patch('app.objects.c_adversary.Adversary.verify') as mock_verify:
            mock_verify.return_value = None
            valid_id = new_adversary_duplicate_id_payload.get('adversary_id')
            invalid_id = new_adversary_duplicate_id_payload.get('id')
            resp = await api_v2_client.put(f'/api/v2/adversaries/{valid_id}', cookies=api_cookies,
                                           json=new_adversary_duplicate_id_payload)
            assert resp.status == HTTPStatus.OK
            output = await resp.json()
            assert output == expected_new_duplicate_id_adversary_dump
            assert not (await BaseService.get_service('data_svc').locate('adversaries',
                                                                         match={'adversary_id': invalid_id}))

    async def test_unauthorized_create_or_update_adversary(self, api_v2_client, test_adversary, new_adversary_payload):
        resp = await api_v2_client.put('/api/v2/adversaries/123', json=new_adversary_payload)
        assert resp.status == HTTPStatus.UNAUTHORIZED

    async def test_create_or_update_nonexistent_adversary(self, api_v2_client, api_cookies, test_adversary,
                                                          new_adversary_payload, expected_new_adversary_dump):
        resp = await api_v2_client.put('/api/v2/adversaries/456', cookies=api_cookies, json=new_adversary_payload)
        assert resp.status == HTTPStatus.OK
        output = await resp.json()
        assert await BaseService.get_service('data_svc').locate('adversaries',
                                                                match={'adversary_id': output['adversary_id']})
        assert output == expected_new_adversary_dump


def step(step_id, **executor_facts):
    return {'ability_id': '123', 'metadata': {'step_id': step_id, 'executor_facts': executor_facts}}


class TestAdversarySteps:
    @pytest.mark.parametrize('method, adversary_id', [('post', ''), ('put', '456'), ('put', '123'), ('patch', '123')])
    @pytest.mark.parametrize('steps', [[5], [{'metadata': {}}], [step('a'), step('a')], [step('a', linx=[])],
                                       [step('a', linux=[{'trait': 'a.b'}])]])
    async def test_a_bad_step_is_refused_and_nothing_is_stored(self, api_v2_client, api_cookies, test_adversary, method,
                                                               adversary_id, steps):
        def stored():
            return [adversary.display for adversary in BaseService.get_service('data_svc').ram['adversaries']], \
                sorted(os.listdir('data/adversaries'))
        before = stored()
        body = {'name': 'bad', 'atomic_ordering': steps} if adversary_id else \
            {'name': 'bad', 'adversary_id': '456', 'atomic_ordering': steps}
        resp = await getattr(api_v2_client, method)(f'/api/v2/adversaries/{adversary_id}'.rstrip('/'), cookies=api_cookies, json=body)
        assert resp.status == HTTPStatus.UNPROCESSABLE_ENTITY
        assert 'atomic_ordering' in await resp.text()
        assert stored() == before

    async def test_steps_survive_export_import_and_other_changes(self, api_v2_client, api_cookies, new_adversary_payload):
        steps = ['123', dict(step('a', linux=[{'trait': 'a.b', 'value': '1'}]), note='kept'), step('b'), 'no-such-ability']
        steps[2]['metadata'].update(group='files', later={'kept': [1]})
        new_adversary_payload.update(tags=['one'], atomic_ordering=steps)
        resp = await api_v2_client.post('/api/v2/adversaries', cookies=api_cookies, json=new_adversary_payload)
        assert resp.status == HTTPStatus.OK
        exported = await (await api_v2_client.get('/api/v2/adversaries/456', cookies=api_cookies)).json()
        assert (exported['atomic_ordering'], exported['tags']) == (steps, ['one'])
        await api_v2_client.delete('/api/v2/adversaries/456', cookies=api_cookies)
        imported = await api_v2_client.post('/api/v2/adversaries', cookies=api_cookies, json=exported)
        assert await imported.json() == exported
        changed = await api_v2_client.patch('/api/v2/adversaries/456', cookies=api_cookies, json={'description': 'new'})
        assert await changed.json() == dict(exported, description='new')
