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

import inspect
import json

import pytest
from aiohttp import web


from app.api.v2 import errors, responses
from app.utility.base_world import BaseWorld


@pytest.fixture
def base_world():
    BaseWorld.clear_config()

    BaseWorld.apply_config(
        name='main',
        config={
            'users': {
                'red': {'reduser': 'redpass'},
                'blue': {'blueuser': 'bluepass'}
            }
        },
        apply_hash=True
    )

    yield BaseWorld
    BaseWorld.clear_config()


@pytest.fixture
def simple_webapp(event_loop, base_world):
    async def raise_validation_error(request):
        raise errors.RequestValidationError(
            errors={
                'foo': 'invalid type',
                'bar': 'invalid value'
            }
        )

    async def raise_request_unparsable_json_error(request):
        raise errors.RequestUnparsableJsonError

    async def success(request):
        return web.Response(status=200, text='OK')

    app = web.Application(
        middlewares=[
            responses.json_request_validation_middleware
        ]
    )

    app.router.add_get('/validation-error', raise_validation_error)
    app.router.add_get('/unparsable-json-error', raise_request_unparsable_json_error)
    app.router.add_get('/success', success)

    return app


async def test_middleware_passes_with_no_error(simple_webapp, aiohttp_client):
    client = await aiohttp_client(simple_webapp)
    resp = await client.get('/success')
    assert resp.status == 200


async def test_middleware_transforms_marshmallow_validation_error(simple_webapp, aiohttp_client):
    client = await aiohttp_client(simple_webapp)
    resp = await client.get('/validation-error')
    assert resp.status == 400

    json_body = await resp.json()
    expected_keys = ['error', 'details']

    for key in expected_keys:
        assert key in json_body


async def test_middleware_transforms_json_decode_error(simple_webapp, aiohttp_client):
    client = await aiohttp_client(simple_webapp)
    resp = await client.get('/unparsable-json-error')
    assert resp.status == 400

    json_body = await resp.json()
    assert 'error' in json_body


def test_error_responses_are_json():
    found = [c for _, c in inspect.getmembers(responses, inspect.isclass)
             if issubclass(c, responses.JsonHttpErrorResponse) and issubclass(c, web.HTTPException)]
    assert len(found) >= 5
    for response in found:
        error = response('no', dict(reasons=['a']))
        assert error.content_type == 'application/json', response
        assert json.loads(error.text) == dict(error='no', details=dict(reasons=['a'])), response


@pytest.mark.parametrize('error, message', [
    (TypeError("missing 1 required argument: 'trait'"), "missing 1 required argument: 'trait'"),
    (AttributeError("'str' object has no attribute 'items'"), "'str' object has no attribute 'items'"),
    (json.JSONDecodeError('Expecting value', 'x', 0), 'Expecting value: line 1 column 1 (char 0)'),
])
async def test_middleware_answers_an_error_in_the_request_with_400(aiohttp_client, error, message):
    async def raise_error(request):
        raise error

    app = web.Application(middlewares=[responses.apispec_request_validation_middleware])
    app.router.add_post('/error', raise_error)
    client = await aiohttp_client(app)
    resp = await client.post('/error')
    assert resp.status == 400
    json_body = await resp.json()
    assert json_body['error']
    assert json_body['details'] == {'message': message}


@pytest.mark.parametrize('body, status', [
    (r'{"command": "half a pair \ud800"}', 400), (r'{"command": "a whole pair \ud83d\ude00"}', 500), ('{"command": "text"}', 500), ('no json', 500), ('', 500)])
async def test_a_text_that_utf8_cannot_write_is_an_error_in_the_request_if_it_comes_from_there(aiohttp_client, body, status):
    async def encode(request):
        return web.Response(text='\ud800'.encode())

    app = web.Application(middlewares=[responses.apispec_request_validation_middleware])
    app.router.add_post('/encode', encode)
    resp = await (await aiohttp_client(app)).post('/encode', data=body)
    assert resp.status == status
    if status == 400:
        assert await resp.json() == dict(error='A text in the request has a character that UTF-8 cannot write', details=dict(message='surrogates not allowed'))


@pytest.mark.parametrize('details, expected', [
    (None, {'error': 'Failed'}),
    ({'name': 'value'}, {'error': 'Failed', 'details': {'name': 'value'}}),
    ('reason', {'error': 'Failed', 'details': {'message': 'reason'}}),
    (ValueError('reason'), {'error': 'Failed', 'details': {'message': 'reason'}}),
    (['reason'], {'error': 'Failed', 'details': {'message': "['reason']"}}),
])
def test_error_response_shows_details(details, expected):
    found = [c for _, c in inspect.getmembers(responses, inspect.isclass)
             if issubclass(c, responses.JsonHttpErrorResponse) and issubclass(c, web.HTTPException)]
    assert len(found) >= 5
    for response in found:
        assert json.loads(response('Failed', details=details).text) == expected, response
