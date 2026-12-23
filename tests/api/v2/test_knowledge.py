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

import pytest
from aiohttp import web
from aiohttp_security import SessionIdentityPolicy, setup as setup_security
from aiohttp_session import SimpleCookieStorage, setup as setup_session
from http import HTTPStatus

from app.service.app_svc import AppService
from app.service.auth_svc import AuthService, CONFIG_API_KEY_RED, DictionaryAuthorizationPolicy
from app.service.file_svc import FileSvc
from app.service.data_svc import DataService
from app.service.event_svc import EventService
from app.service.contact_svc import ContactService
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld
from app.api.v2.handlers.fact_api import FactApi
from app.api.v2.responses import json_request_validation_middleware
from app.api.v2.security import authentication_required_middleware_factory
from app.objects.c_operation import Operation
from app.objects.secondclass.c_fact import Fact, OriginType, WILDCARD_STRING
from app.objects.secondclass.c_relationship import Relationship
from app.service.knowledge_svc import KnowledgeService

cakr = 'abc123'
headers = {'key': cakr, 'Content-Type': 'application/json'}


@pytest.fixture
def base_world():

    BaseWorld.apply_config(
        name='main',
        config={
            CONFIG_API_KEY_RED: cakr,

            'users': {
                'red': {'reduser': 'redpass'},
                'blue': {'blueuser': 'bluepass'}
            },

            'crypt_salt': 'thisisdefinitelynotkosher',  # Salt for file service instantiation
            'encryption_key': 'andneitheristhis',  # fake encryption key for file service instantiation
        },
        apply_hash=True
    )

    yield BaseWorld
    BaseWorld.clear_config()


@pytest.fixture
async def knowledge_webapp(base_world, data_svc):
    app_svc = AppService(web.Application())
    app_svc.add_service('auth_svc', AuthService())
    app_svc.add_service('knowledge_svc', KnowledgeService())
    app_svc.add_service('data_svc', DataService())
    app_svc.add_service('event_svc', EventService())
    app_svc.add_service('contact_svc', ContactService())
    app_svc.add_service('file_svc', FileSvc())  # This needs to be done this way, or it we won't have a valid BaseWorld
    services = app_svc.get_services()
    app = web.Application(
        middlewares=[
            authentication_required_middleware_factory(services['auth_svc']),
            json_request_validation_middleware
        ]
    )
    setup_session(app, SimpleCookieStorage())
    setup_security(app, SessionIdentityPolicy(), DictionaryAuthorizationPolicy(services['auth_svc'].user_map))
    FactApi(services).add_routes(app)
    await app_svc.register_contacts()
    return app


async def test_display_facts(knowledge_webapp, aiohttp_client, fire_event_mock):
    client = await aiohttp_client(knowledge_webapp)
    fact_data = {
        'trait': 'demo',
        'value': 'test'
    }
    await client.post('/facts', json=fact_data, headers=headers)
    resp = await client.get('/facts', json=fact_data, headers=headers)
    data = await resp.json()
    response = data['found']

    assert len(response) == 1
    assert response[0]['trait'] == 'demo'
    assert response[0]['value'] == 'test'
    assert response[0]['source'] == WILDCARD_STRING


async def test_display_operation_facts(knowledge_webapp, aiohttp_client, fire_event_mock):
    client = await aiohttp_client(knowledge_webapp)
    op_id_test = 'this_is_a_valid_operation_id'

    fact_data = {
        'trait': 'demo',
        'value': 'test',
        'source': op_id_test
    }
    await client.post('/facts', json=fact_data, headers=headers)
    resp = await client.get(f'/facts/{op_id_test}', headers=headers)
    data = await resp.json()
    response = data['found']

    assert len(response) == 1
    assert response[0]['trait'] == 'demo'
    assert response[0]['value'] == 'test'
    assert response[0]['source'] == op_id_test


async def test_display_relationships(knowledge_webapp, aiohttp_client, fire_event_mock):
    client = await aiohttp_client(knowledge_webapp)
    op_id_test = 'this_is_a_valid_operation_id'
    fact_data_a = {
        'trait': 'a',
        'value': '1',
    }
    fact_data_b = {
        'trait': 'b',
        'value': '2'
    }
    relationship_data = {
        'source': fact_data_a,
        'edge': 'gamma',
        'target': fact_data_b,
        'origin': op_id_test
    }
    await client.post('/relationships', json=relationship_data, headers=headers)
    resp = await client.get('/relationships', json=relationship_data, headers=headers)
    data = await resp.json()
    response = data['found']

    assert len(response) == 1
    assert response[0]['source']['trait'] == 'a'
    assert response[0]['source']['value'] == '1'
    assert response[0]['edge'] == 'gamma'
    assert response[0]['origin'] == 'this_is_a_valid_operation_id'
    assert response[0]['source']['source'] == 'this_is_a_valid_operation_id'


async def test_display_operation_relationships(knowledge_webapp, aiohttp_client, fire_event_mock):
    client = await aiohttp_client(knowledge_webapp)
    op_id_test = 'this_is_a_valid_operation_id'
    fact_data_a = {
        'trait': 'a',
        'value': '1',
        'source': op_id_test
    }
    fact_data_b = {
        'trait': 'b',
        'value': '2',
        'source': op_id_test
    }
    relationship_data = {
        'source': fact_data_a,
        'edge': 'gamma',
        'target': fact_data_b,
        'origin': op_id_test
    }
    await client.post('/relationships', json=relationship_data, headers=headers)
    resp = await client.get(f'/relationships/{op_id_test}', headers=headers)
    data = await resp.json()
    response = data['found']

    assert len(response) == 1
    assert response[0]['source']['trait'] == fact_data_a['trait']
    assert response[0]['source']['value'] == fact_data_a['value']
    assert response[0]['target']['trait'] == fact_data_b['trait']
    assert response[0]['target']['value'] == fact_data_b['value']
    assert response[0]['edge'] == relationship_data['edge']
    assert response[0]['origin'] == op_id_test
    assert response[0]['source']['source'] == op_id_test
    assert response[0]['target']['source'] == op_id_test


async def test_remove_fact(knowledge_webapp, aiohttp_client, fire_event_mock):
    client = await aiohttp_client(knowledge_webapp)
    fact_data = {
        'trait': 'demo',
        'value': 'test'
    }
    init = await client.post('/facts', json=fact_data, headers=headers)
    pre = await init.json()
    subs = await client.delete('/facts', json=fact_data, headers=headers)
    post = await subs.json()
    tmp = await client.get('/facts', json=fact_data, headers=headers)
    cur = await tmp.json()
    current = cur['found']
    start = pre['added']
    end = post['removed']
    assert len(start) == 1
    assert len(end) == 1
    assert len(current) == 0
    assert start == end


async def test_remove_relationship(knowledge_webapp, aiohttp_client, fire_event_mock):
    client = await aiohttp_client(knowledge_webapp)
    op_id_test = 'this_is_a_valid_operation_id'
    fact_data_a = {
        'trait': 'a',
        'value': '1',
    }
    fact_data_b = {
        'trait': 'b',
        'value': '2'
    }
    relationship_data = {
        'source': fact_data_a,
        'edge': 'alpha',
        'target': fact_data_b,
        'origin': op_id_test
    }
    init = await client.post('/relationships', json=relationship_data, headers=headers)
    pre = await init.json()
    subs = await client.delete('/relationships', json=dict(edge='alpha'), headers=headers)
    post = await subs.json()
    resp = await client.get('/relationships', json=relationship_data, headers=headers)
    cur = await resp.json()
    start = pre['added']
    end = post['removed']
    current = cur['found']
    assert len(start) == 1
    assert len(end) == 1
    assert len(current) == 0
    assert start == end


async def test_add_fact(knowledge_webapp, aiohttp_client, fire_event_mock):
    client = await aiohttp_client(knowledge_webapp)

    fact_data = {
        'trait': 'demo',
        'value': 'test'
    }
    resp = await client.post('/facts', json=fact_data, headers=headers)
    data = await resp.json()
    response = data['added']
    assert len(response) == 1
    assert response[0]['trait'] == 'demo'
    assert response[0]['value'] == 'test'

    tmp = await client.get('/facts', json=fact_data, headers=headers)
    cur = await tmp.json()
    current = cur['found']
    assert current == response


async def test_add_fact_to_operation(knowledge_webapp, aiohttp_client, test_operation, setup_empty_operation, fire_event_mock):
    client = await aiohttp_client(knowledge_webapp)

    fact_data = {
        'trait': 'demo',
        'value': 'test',
        'source': test_operation['id']
    }
    resp = await client.post('/facts', json=fact_data, headers=headers)
    data = await resp.json()
    response = data['added']
    assert len(response) == 1
    assert response[0]['trait'] == 'demo'
    assert response[0]['value'] == 'test'
    assert response[0]['source'] == test_operation['id']

    tmp = await client.get('/facts', json=fact_data, headers=headers)
    cur = await tmp.json()
    current = cur['found']
    assert current == response
    data_svc = BaseService.get_service('data_svc')
    file_svc = BaseService.get_service('file_svc')
    matched_operations = await data_svc.locate('operations', {'id': test_operation['id']})
    report = await matched_operations[0].report(file_svc, data_svc)
    assert response[0] in report['facts']


async def test_add_fact_to_finished_operation(knowledge_webapp, aiohttp_client, setup_finished_operation,
                                              finished_operation_payload, fire_event_mock):
    client = await aiohttp_client(knowledge_webapp)
    op_id = finished_operation_payload['id']
    matched_operations = await BaseService.get_service('data_svc').locate('operations', {'id': op_id})
    assert await matched_operations[0].is_finished()

    fact_data = {
        'trait': 'demo',
        'value': 'test',
        'source': op_id
    }
    resp = await client.post('/facts', json=fact_data, headers=headers)
    data = await resp.json()
    assert 'error' in data
    assert 'Cannot add fact to finished operation.' in data['error']


@pytest.mark.parametrize('op_id', ['a3f1c2d4-5b6e-4f7a-8c9d-0e1f2a3b4c5d', 'a3f1c2d4-5b6e-4f7a-8c9d-0e1f2a3b4c5d-extra', 'text', '1'])
@pytest.mark.parametrize('state', [state.value for state in Operation.States])
async def test_state_of_the_operation_decides_whether_it_takes_a_fact(knowledge_webapp, aiohttp_client, fire_event_mock, op_id, state):
    client = await aiohttp_client(knowledge_webapp)
    await BaseService.get_service('data_svc').store(Operation(id=op_id, name='op', agents=[], state=state))
    resp = await client.post('/facts', json=dict(trait='demo', value='test', source=op_id), headers=headers)
    assert resp.status == (400 if state in Operation.get_finished_states() else 200)


async def test_add_relationship(knowledge_webapp, aiohttp_client, fire_event_mock):
    client = await aiohttp_client(knowledge_webapp)
    fact_data_a = {
        'trait': 'a',
        'value': '1',
    }
    fact_data_b = {
        'trait': 'b',
        'value': '2'
    }
    relationship_data = {
        'source': fact_data_a,
        'edge': 'tango',
        'target': fact_data_b
    }
    expected_response = f"{fact_data_a['trait']}({fact_data_a['value']}) : " \
                        f"tango : {fact_data_b['trait']}({fact_data_b['value']})"
    resp = await client.post('/relationships', json=relationship_data, headers=headers)
    data = await resp.json()
    response = data['added']
    assert len(response) == 1
    assert response[0]['source']['trait'] == fact_data_a['trait']
    assert response[0]['target']['value'] == fact_data_b['value']
    assert response[0]['edge'] == 'tango'
    assert response[0]['source']['relationships'] == response[0]['target']['relationships']
    assert response[0]['source']['relationships'][0] == expected_response

    resp = await client.get('/relationships', json=relationship_data, headers=headers)
    cur = await resp.json()
    current = cur['found']
    assert current == response


async def test_patch_fact(knowledge_webapp, aiohttp_client, fire_event_mock):
    client = await aiohttp_client(knowledge_webapp)
    fact_data = {
        'trait': 'domain.user.name',
        'value': 'thomas'
    }
    patch_data = {
        "criteria": {
            "trait": "domain.user.name",
            "value": "thomas"},
        "updates": {
            "value": "jacobson"
        }
    }
    await client.post('/facts', json=fact_data, headers=headers)
    resp = await client.patch('/facts', json=patch_data, headers=headers)
    message = await resp.json()
    patched = message['updated']
    assert len(patched) == 1
    assert patched[0]['value'] == 'jacobson'

    tmp = await client.get('/facts', json=dict(trait='domain.user.name'), headers=headers)
    cur = await tmp.json()
    current = cur['found']
    assert len(current) == 1
    assert patched == current


async def test_patch_fact_allowed_fields(knowledge_webapp, aiohttp_client, fire_event_mock):
    client = await aiohttp_client(knowledge_webapp)
    await client.post('/facts', json=dict(trait='host.name', value='alpha'), headers=headers)
    patch_data = dict(criteria=dict(trait='host.name', value='alpha'),
                      updates=dict(value='beta', score=5, source='updated-source'))
    resp = await client.patch('/facts', json=patch_data, headers=headers)
    assert resp.status == 200
    patched = (await resp.json())['updated']
    assert len(patched) == 1
    assert patched[0]['value'] == 'beta'
    assert patched[0]['score'] == 5
    assert patched[0]['source'] == 'updated-source'


@pytest.mark.parametrize('target', [None, Fact('c.d', '2')])
async def test_patch_learned_relationship_as_it_is_shown(knowledge_webapp, aiohttp_client, fire_event_mock, target):
    """A parser learns relationships whose facts have no origin type, and some without a target."""
    client = await aiohttp_client(knowledge_webapp)
    knowledge_svc = BaseService.get_service('knowledge_svc')
    await knowledge_svc.add_relationship(Relationship(source=Fact('a.b', '1'), edge='learned', target=target))
    shown, = (await (await client.get('/relationships', json=dict(edge='learned'), headers=headers)).json())['found']
    resp = await client.patch('/relationships', headers=headers,
                              json=dict(criteria=dict(edge='learned'), updates=dict(shown, score=5)))
    assert resp.status == 200
    assert (await resp.json())['updated'] == [dict(shown, score=5)]
    # learned again, it is the same relationship
    await knowledge_svc.add_relationship(Relationship(source=Fact('a.b', '1'), edge='learned', target=target, origin=''))
    assert len(await knowledge_svc.get_relationships(criteria=dict(edge='learned'))) == 1


async def test_delete_fact_without_a_source_as_it_is_shown(knowledge_webapp, aiohttp_client, fire_event_mock):
    client = await aiohttp_client(knowledge_webapp)
    knowledge_svc = BaseService.get_service('knowledge_svc')
    for source in (None, 'other'):
        await knowledge_svc.add_fact(Fact('a.b', '1', source=source))
    shown, = [fact for fact in (await (await client.get('/facts', json=dict(trait='a.b'), headers=headers)).json())['found']
              if fact['source'] != 'other']
    resp = await client.delete('/facts', json=shown, headers=headers)
    assert (resp.status, await resp.json()) == (200, dict(removed=[shown]))
    assert [fact.source for fact in await knowledge_svc.get_facts(criteria=dict(trait='a.b'))] == ['other']


async def test_patch_fact_ignores_read_only_fields(knowledge_webapp, aiohttp_client, fire_event_mock):
    client = await aiohttp_client(knowledge_webapp)
    await client.post('/facts', json=dict(trait='host.name', value='alpha'), headers=headers)
    before = (await (await client.get('/facts', json=dict(trait='host.name'), headers=headers)).json())['found']
    patch_data = dict(criteria=dict(trait='host.name'),
                      updates=dict(value='beta', name='other.name', created='2000-01-01T00:00:00Z'))
    resp = await client.patch('/facts', json=patch_data, headers=headers)
    assert resp.status == 200
    patched = (await resp.json())['updated']
    assert len(patched) == 1
    assert patched[0]['value'] == 'beta'
    assert patched[0]['trait'] == 'host.name'
    assert patched[0]['name'] == 'host.name'
    assert patched[0]['created'] == before[0]['created']


async def test_patch_fact_ignores_internal_fields(knowledge_webapp, aiohttp_client, fire_event_mock):
    client = await aiohttp_client(knowledge_webapp)
    await client.post('/facts', json=dict(trait='host.name', value='alpha'), headers=headers)
    knowledge_svc = BaseService.get_service('knowledge_svc')
    stored = (await knowledge_svc.get_facts(criteria=dict(trait='host.name')))[0]
    knowledge_id = stored._knowledge_id
    patch_data = dict(criteria=dict(trait='host.name'), updates=dict(value='beta', _knowledge_id='replaced'))
    resp = await client.patch('/facts', json=patch_data, headers=headers)
    assert resp.status == 200
    assert stored.value == 'beta'
    assert stored._knowledge_id == knowledge_id


async def test_patch_fact_ignores_unknown_fields(knowledge_webapp, aiohttp_client, fire_event_mock):
    client = await aiohttp_client(knowledge_webapp)
    await client.post('/facts', json=dict(trait='host.name', value='alpha'), headers=headers)
    knowledge_svc = BaseService.get_service('knowledge_svc')
    stored = (await knowledge_svc.get_facts(criteria=dict(trait='host.name')))[0]
    patch_data = dict(criteria=dict(trait='host.name'), updates=dict(value='beta', not_a_fact_field='x'))
    resp = await client.patch('/facts', json=patch_data, headers=headers)
    assert resp.status == 200
    patched = (await resp.json())['updated']
    assert len(patched) == 1
    assert patched[0]['value'] == 'beta'
    assert 'not_a_fact_field' not in patched[0]
    assert not hasattr(stored, 'not_a_fact_field')


async def test_patch_relationship(knowledge_webapp, aiohttp_client, fire_event_mock):
    client = await aiohttp_client(knowledge_webapp)
    relationship_data = {
        "source": {
            "trait": "domain.user.name",
            "value": "bobross"
        },
        "edge": "has_password",
        "target": {
            "trait": "domain.user.password",
            "value": "12345"
        }
    }
    patch_data = {
        "criteria": {
            "edge": "has_password",
            "source": {
                "value": "bobross"
            }
        },
        "updates": {
            "target": {
                "value": "54321"
            },
            "edge": "has_admin_password"
        }
    }
    await client.post('/relationships', json=relationship_data, headers=headers)
    resp = await client.patch('/relationships', json=patch_data, headers=headers)
    message = await resp.json()
    patched = message['updated']
    assert len(patched) == 1
    assert patched[0]['target']['value'] == '54321'
    assert patched[0]['source']['value'] == 'bobross'
    assert patched[0]['edge'] == 'has_admin_password'

    tmp = await client.get('/relationships', json=dict(edge='has_admin_password'), headers=headers)
    cur = await tmp.json()
    current = cur['found']
    assert len(current) == 1
    assert patched == current


RELATIONSHIP_DATA = dict(source=dict(trait='domain.user.name', value='bobross'), edge='has_password',
                         target=dict(trait='domain.user.password', value='12345'))


async def _stored_relationship(client):
    await client.post('/relationships', json=RELATIONSHIP_DATA, headers=headers)
    knowledge_svc = BaseService.get_service('knowledge_svc')
    stored = await knowledge_svc.get_relationships(criteria=dict(edge='has_password'))
    assert len(stored) == 1
    return stored[0]


async def test_patch_relationship_allowed_fields(knowledge_webapp, aiohttp_client, fire_event_mock):
    client = await aiohttp_client(knowledge_webapp)
    stored = await _stored_relationship(client)
    patch_data = dict(criteria=dict(edge='has_password'),
                      updates=dict(edge='has_admin_password', score=4, origin='updated-origin',
                                   source=dict(score=2), target=dict(value='54321', source='updated-source')))
    resp = await client.patch('/relationships', json=patch_data, headers=headers)
    assert resp.status == 200
    patched = (await resp.json())['updated']
    assert len(patched) == 1
    assert patched[0]['edge'] == 'has_admin_password'
    assert patched[0]['score'] == 4
    assert patched[0]['origin'] == 'updated-origin'
    assert patched[0]['source']['score'] == 2
    assert patched[0]['target']['value'] == '54321'
    assert patched[0]['target']['source'] == 'updated-source'
    assert stored.edge == 'has_admin_password'
    assert stored.target.value == '54321'


async def test_patch_relationship_ignores_read_only_fields(knowledge_webapp, aiohttp_client, fire_event_mock):
    client = await aiohttp_client(knowledge_webapp)
    stored = await _stored_relationship(client)
    created = stored.target.created
    patch_data = dict(criteria=dict(edge='has_password'),
                      updates=dict(edge='has_admin_password', unique='other',
                                   target=dict(value='54321', name='other.name', unique='other',
                                               created='2000-01-01T00:00:00Z')))
    resp = await client.patch('/relationships', json=patch_data, headers=headers)
    assert resp.status == 200
    patched = (await resp.json())['updated']
    assert len(patched) == 1
    assert patched[0]['edge'] == 'has_admin_password'
    assert patched[0]['target']['value'] == '54321'
    assert patched[0]['target']['trait'] == 'domain.user.password'
    assert patched[0]['target']['name'] == 'domain.user.password'
    assert stored.target.name == 'domain.user.password'
    assert stored.target.created == created


async def test_patch_relationship_handler_drops_internal_and_unknown_fields(knowledge_webapp, aiohttp_client,
                                                                            fire_event_mock):
    """The handler itself drops them; this app has no request body check (the full server rejects unknown
    relationship fields first, see test_patch_relationship_request_body_check)."""
    client = await aiohttp_client(knowledge_webapp)
    stored = await _stored_relationship(client)
    relationship_id = stored._knowledge_id
    fact_id = stored.target._knowledge_id
    patch_data = dict(criteria=dict(edge='has_password'),
                      updates=dict(edge='has_admin_password', _knowledge_id='replaced', not_a_relationship_field='x',
                                   target=dict(value='54321', _knowledge_id='replaced', not_a_fact_field='x')))
    resp = await client.patch('/relationships', json=patch_data, headers=headers)
    assert resp.status == 200
    patched = (await resp.json())['updated']
    assert len(patched) == 1
    assert patched[0]['edge'] == 'has_admin_password'
    assert patched[0]['target']['value'] == '54321'
    assert 'not_a_fact_field' not in patched[0]['target']
    assert stored._knowledge_id == relationship_id
    assert stored.target._knowledge_id == fact_id
    assert not hasattr(stored, 'not_a_relationship_field')
    assert not hasattr(stored.target, 'not_a_fact_field')


@pytest.mark.parametrize('updates', [dict(edge='has_admin_password', score='high'),
                                     dict(edge='has_admin_password', target=dict(value='54321', score='high'))],
                         ids=['relationship-score', 'fact-score'])
async def test_patch_relationship_rejects_non_numeric_score(knowledge_webapp, aiohttp_client, fire_event_mock,
                                                            updates):
    """The handler answers 400; this app has no request body check (the full server answers 422 first, see
    test_patch_relationship_request_body_check)."""
    client = await aiohttp_client(knowledge_webapp)
    stored = await _stored_relationship(client)
    resp = await client.patch('/relationships', json=dict(criteria=dict(edge='has_password'), updates=updates),
                              headers=headers)
    assert resp.status == 400
    assert stored.edge == 'has_password'
    assert stored.score == 1
    assert stored.target.value == '12345'
    assert stored.target.score == 1


@pytest.mark.parametrize('updates, status', [
    (dict(edge='checked_edge', not_a_relationship_field='x'), HTTPStatus.UNPROCESSABLE_ENTITY),
    (dict(edge='checked_edge', score='high'), HTTPStatus.UNPROCESSABLE_ENTITY),
    (dict(edge='checked_edge', unique='u'), HTTPStatus.OK),
    (dict(edge='checked_edge', target=dict(value='54321', not_a_fact_field='x')), HTTPStatus.OK),
], ids=['unknown-relationship-field', 'non-numeric-score', 'read-only-field', 'unknown-fact-field'])
async def test_patch_relationship_request_body_check(api_v2_client, api_cookies, updates, status):
    """Through the full middleware stack, the request body check rejects unknown relationship fields and a
    non-numeric score with 422 before the handler runs; read-only fields and unknown fact fields are ignored."""
    knowledge_svc = BaseService.get_service('knowledge_svc')
    await knowledge_svc.add_relationship(Relationship(source=Fact(trait='domain.user.name', value='checked'),
                                                      edge='unchecked_edge',
                                                      target=Fact(trait='domain.user.password', value='12345')))
    try:
        resp = await api_v2_client.patch('/api/v2/relationships', cookies=api_cookies,
                                         json=dict(criteria=dict(edge='unchecked_edge'), updates=updates))
        assert resp.status == status
        edges = {r.edge for r in await knowledge_svc.get_relationships(criteria=dict(source=dict(value='checked')))}
        assert edges == ({'checked_edge'} if status == HTTPStatus.OK else {'unchecked_edge'})
    finally:
        for edge in ('unchecked_edge', 'checked_edge'):
            await knowledge_svc.delete_relationship(criteria=dict(edge=edge))


async def test_patch_fact_with_the_whole_fact(knowledge_webapp, aiohttp_client, fire_event_mock):
    """A client may read a fact, change a value and send the whole fact back."""
    client = await aiohttp_client(knowledge_webapp)
    criteria = dict(trait='host.name')
    await client.post('/facts', json=dict(trait='host.name', value='alpha'), headers=headers)
    before = (await (await client.get('/facts', json=criteria, headers=headers)).json())['found'][0]
    resp = await client.patch('/facts', json=dict(criteria=criteria, updates=dict(before, value='beta')),
                              headers=headers)
    assert resp.status == 200
    expected = dict(before, value='beta', unique='host.namebeta')
    assert (await resp.json())['updated'] == [expected]
    assert (await (await client.get('/facts', json=criteria, headers=headers)).json())['found'] == [expected]
    stored = await BaseService.get_service('knowledge_svc').get_facts(criteria=criteria)
    assert [fact.origin_type for fact in stored] == [OriginType.USER]


async def test_patch_fact_origin_type(knowledge_webapp, aiohttp_client, fire_event_mock):
    client = await aiohttp_client(knowledge_webapp)
    await client.post('/facts', json=dict(trait='host.name', value='alpha'), headers=headers)
    resp = await client.patch('/facts', json=dict(criteria=dict(trait='host.name'), updates=dict(origin_type='LEARNED')),
                              headers=headers)
    assert resp.status == 200
    assert [fact['origin_type'] for fact in (await resp.json())['updated']] == ['LEARNED']


async def test_patch_fact_event_names_the_origin_type(knowledge_webapp, aiohttp_client, fire_event_mock, event_svc):
    """Events are sent as JSON, which cannot carry an OriginType."""
    client = await aiohttp_client(knowledge_webapp)
    await client.post('/facts', json=dict(trait='host.name', value='alpha'), headers=headers)
    updates = dict(value='beta', origin_type='LEARNED')
    await client.patch('/facts', json=dict(criteria=dict(trait='host.name'), updates=updates), headers=headers)
    event_svc.fire_event.assert_called_with(exchange='fact', queue='updated', criteria=dict(trait='host.name'),
                                            updates=updates)


async def test_patch_relationship_with_the_whole_relationship(knowledge_webapp, aiohttp_client, fire_event_mock):
    client = await aiohttp_client(knowledge_webapp)
    stored = await _stored_relationship(client)
    criteria = dict(edge='has_password')
    before = (await (await client.get('/relationships', json=criteria, headers=headers)).json())['found'][0]
    updates = dict(before, target=dict(before['target'], value='54321'))
    resp = await client.patch('/relationships', json=dict(criteria=criteria, updates=updates), headers=headers)
    assert resp.status == 200
    expected = dict(before, target=dict(before['target'], value='54321', unique='domain.user.password54321'))
    assert (await resp.json())['updated'] == [expected]
    assert (await (await client.get('/relationships', json=criteria, headers=headers)).json())['found'] == [expected]
    assert stored.source.origin_type == stored.target.origin_type == OriginType.USER


async def test_operations_after_patching_a_whole_fact(api_v2_client, api_cookies, setup_operations_api_test,
                                                      fire_event_mock):
    """An operation shares the facts of its source with the knowledge service."""
    knowledge_svc = BaseService.get_service('knowledge_svc')
    operation = (await BaseService.get_service('data_svc').locate('operations'))[0]
    fact = Fact(trait='shared.fact', value='alpha', source=operation.source.id, origin_type=OriginType.SEEDED)
    operation.source.facts.append(fact)
    await knowledge_svc.add_fact(fact)
    criteria = dict(trait='shared.fact')
    try:
        resp = await api_v2_client.get('/api/v2/facts', json=criteria, cookies=api_cookies)
        updates = dict((await resp.json())['found'][0], value='beta')
        resp = await api_v2_client.patch('/api/v2/facts', json=dict(criteria=criteria, updates=updates),
                                         cookies=api_cookies)
        assert resp.status == HTTPStatus.OK
        resp = await api_v2_client.get('/api/v2/operations', cookies=api_cookies)
        assert resp.status == HTTPStatus.OK
        facts = {f['trait']: f for f in (await resp.json())[0]['source']['facts']}
        assert facts['shared.fact']['value'] == 'beta'
        assert facts['shared.fact']['origin_type'] == 'SEEDED'
    finally:
        await knowledge_svc.delete_fact(criteria=criteria)
