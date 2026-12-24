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
"""An agent gets the same bytes of a payload, whichever way the payload came to the server: uploaded, or put into the folder
by hand.

The routes that store a payload are found by sending a file to each route. The endings of a name that have a meaning are
found in the code and in the plugins, and the encodings in app/data_encoders."""

import ast
import inspect
from importlib import import_module
from pathlib import Path

import aiohttp
import pytest

import app
from app.service import file_svc
from app.utility.base_service import BaseService
from app.utility.payload_encoder import xor_bytes

APP = Path(app.__file__).parent
PAYLOADS = Path('data/payloads')
CONTENTS = [b'', b'text\r\n', bytes(range(256)), b'more than one part ' * 1000]


def _endings():
    """The endings that file_svc.py names, those that a plugin names for special payloads, and one without a meaning."""
    named = {node.value for node in ast.walk(ast.parse(inspect.getsource(file_svc)))
             if isinstance(node, ast.Constant) and isinstance(node.value, str) and
             node.value[:1] == '.' and node.value[1:].isalnum()}
    for hook in APP.parent.glob('plugins/*/hook.py'):
        named |= {node.args[0].value for node in ast.walk(ast.parse(hook.read_text()))
                  if isinstance(node, ast.Call) and getattr(node.func, 'attr', '') == 'add_special_payload'}
    return ['.txt', *sorted(named)]


def _encoders():
    return [import_module('app.data_encoders.%s' % path.stem).load() for path in sorted((APP / 'data_encoders').glob('*.py'))
            if path.stem != '__init__']


@pytest.fixture
async def client(web_client):
    PAYLOADS.mkdir(parents=True)
    for encoder in _encoders():
        await BaseService.get_service('data_svc').store(encoder)
    return web_client


async def _upload(client, method, path, name, content):
    form = aiohttp.FormData()
    form.add_field('file', content, filename=name)
    async with client.request(method, path, data=form, headers=dict(Directory='payloads'), allow_redirects=False) as answer:
        await answer.read()


def _take_away():
    files = list(PAYLOADS.iterdir())
    for path in files:
        path.unlink()
    return files


async def _routes_that_store(client):
    found = []
    routes = {(route.method, route.resource.canonical) for route in client.app.router.routes() if route.resource}
    assert len(routes) >= 100
    for method, path in sorted(routes):
        if method in ('*', 'POST', 'PUT', 'PATCH'):
            route = method.replace('*', 'POST'), path.replace('{', '').replace('}', '')
            await _upload(client, *route, 'payload.txt', b'text')
            if _take_away():
                found.append(route)
    return found


async def _download(client, name):
    """The answers to an agent that asks for the payload, in each form in which it can ask."""
    ways = [{}, dict(xor_key='key'), dict(name='other'), *({'x-file-encoding': encoder.name} for encoder in _encoders())]
    assert len(ways) >= 5
    answers = []
    for headers in ways:
        async with client.get('/file/download', headers=dict(headers, file=name)) as answer:
            answers.append((answer.status, answer.headers.get('FILENAME'), await answer.read()))
    return answers


async def test_uploaded_payload_is_the_one_put_there_by_hand(client):
    routes, endings = await _routes_that_store(client), _endings()
    assert len(routes) >= 2 and '.xored' in endings
    different = []
    for ending in endings:
        name = 'payload.exe' + ending
        for asked in {name, name.removesuffix('.xored')}:
            for content in CONTENTS:
                (PAYLOADS / name).write_bytes(content)
                by_hand = await _download(client, asked)
                _take_away()
                assert {status for status, _, _ in by_hand} == {200}
                for route in routes:
                    await _upload(client, *route, name, content)
                    if await _download(client, asked) != by_hand:
                        different.append((route, name, asked, content[:20]))
                    assert [path.name for path in _take_away()] == [name]
    assert different == []


async def test_encoded_payload_is_decoded_for_the_agent(client):
    """The ending says that the file is encoded, see payload_encoder.py."""
    for route in await _routes_that_store(client):
        await _upload(client, *route, 'tool.exe.xored', xor_bytes(b'the tool'))
        [(status, name, content), *_] = await _download(client, 'tool.exe')
        assert (status, name, content) == (200, 'tool.exe', b'the tool'), route
        _take_away()


NO_TEXT = {'latin-1': 'é'.encode('latin-1'), 'program': b'\x7fELF\xff', 'cut in a letter': 'é'.encode()[:1]}


def _ability(code):
    return dict(index='abilities', id='ability-1', name='test', tactic='discovery', description='test',
                technique=dict(attack_id='T1', name='test'), platforms=dict(windows=dict(csharp=dict(code=code, build_target='a.exe'))))


def _stored_code():
    [ability] = BaseService.get_service('data_svc').ram['abilities']
    return [executor.code for executor in ability.executors], Path('data/abilities/discovery/ability-1.yml').read_text()


@pytest.mark.parametrize('content', NO_TEXT.values(), ids=NO_TEXT)
async def test_code_of_an_ability_in_a_file_that_is_no_text(client, content):
    """The ability is refused with the name of the file, and the one before it stays."""
    route, *_ = await _routes_that_store(client)
    await _upload(client, *route, 'good.cs', 'class é {}'.encode())
    await _upload(client, *route, 'bad.cs', content)
    async with client.put('/api/rest', json=_ability('good.cs')) as answer:
        assert answer.status == 200, await answer.text()
    before = _stored_code()
    assert before[0] == ['class é {}']
    async with client.put('/api/rest', json=_ability('bad.cs')) as answer:
        assert (answer.status, 'bad.cs' in await answer.text()) == (400, True)
    assert _stored_code() == before


async def test_no_route_fails_because_a_body_is_no_text(client):
    """A route that can say something about text, in a file or as the whole body, can also say something about other bytes."""
    async def status(route, content, as_file):
        body = dict(data=content, headers={'Content-Type': 'application/json'})
        if as_file:
            form = aiohttp.FormData()
            form.add_field('file', content, filename='file.json')
            body = dict(data=form, headers=dict(Directory='payloads'))
        async with client.request(*route, **body, allow_redirects=False) as answer:
            return answer.status

    routes = {(route.method.replace('*', 'POST'), route.resource.canonical.replace('{', '').replace('}', ''))
              for route in client.app.router.routes() if route.resource and route.method in ('*', 'POST', 'PUT', 'PATCH')}
    took_text, failed = set(), []
    for route in sorted(routes):
        for as_file in (True, False):
            if await status(route, b'text', as_file) < 500:
                took_text.add((route, as_file))
                failed += [(route, as_file, name) for name, content in NO_TEXT.items() if await status(route, content, as_file) >= 500]
    assert len(took_text) >= 54  # those found when the test was written; a lower number needs a reason
    assert failed == [], took_text
