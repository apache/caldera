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

"""A plugin can have routes of its own below /api/v2/plugins/<its name>/. They come and go with the plugin, and the API does for them what
it does for each of its routes. That they answer in every other way like routes of core: tests/utility/test_plugin_routes.py.

The routes that a plugin must not take over come from the app."""

import asyncio
import re
from http import HTTPStatus
from unittest import mock

import pytest
from aiohttp import ClientPayloadError, FormData, web

from app.api.v2 import DEFAULT_UPLOAD_MAX_SIZE_MB, make_app
from app.service.auth_svc import HEADER_API_KEY
from tests.api.v2.changes_page import KEYS

MIB = 1024 * 1024
OTHER_PAGE = 'http://other.example'
VERSION = web.AppKey('version', int)


class Demo:
    """The plugin `demo`, turned on and off as core does it."""

    place = '/api/v2/plugins/demo'

    def __init__(self, server):
        self.app_svc = server.services['app_svc']
        self.app_svc.plugin_routes.drain_timeout = 0.2
        self.version, self.go_on, self.reached = 0, asyncio.Event(), []

    async def on(self, enable=None):
        self.version += 1
        application = web.Application()
        await self.app_svc.run_plugin_hook(enable or self.enable, application)
        assert await self.app_svc.plugin_routes.swap('demo', application) == 0

    async def off(self):
        assert await self.app_svc.plugin_routes.swap('demo') == 0

    async def enable(self, services):
        application = services.get('app_svc').application
        application[VERSION], router = self.version, application.router

        async def say_version(request):
            return web.json_response(request.app[VERSION])

        async def take_json(request):
            return web.json_response(await request.json())

        async def take_file(request):
            return web.json_response(len((await request.post())['file'].file.read()))

        router.add_get(self.place + '/version', say_version)
        router.add_post(self.place + '/things', take_json)
        router.add_post(self.place + '/files', take_file)
        router.add_get(self.place + '/pieces', self.send_pieces)
        router.add_put(self.place, say_version)
        router.add_get('/api/v2/plugins/other/version', say_version)
        router.add_get('/api/v2/demo', say_version)

    async def send_pieces(self, request):
        answer = web.StreamResponse()
        await answer.prepare(request)
        await answer.write(b'first')
        await self.go_on.wait()
        await answer.write(b'second')
        return answer

    async def reach(self, request):
        self.reached.append((request.method, request.path))
        return web.Response()


@pytest.fixture
async def server(start_server):
    return await start_server()


@pytest.fixture
def demo(server):
    return Demo(server)


@pytest.mark.parametrize('team', KEYS)
async def test_routes_come_and_go_with_the_plugin(server, demo, team):
    async def ask():
        return await server.request('GET', demo.place + '/version', team)

    assert (await ask())[0] == HTTPStatus.NOT_FOUND
    for version in (1, 2, 3):
        await demo.on()
        assert await ask() == (HTTPStatus.OK, version)
        if version == 2:
            await demo.off()
            assert (await ask())[0] == HTTPStatus.NOT_FOUND


async def test_a_plugin_answers_only_below_its_own_name(server, demo):
    await demo.on()
    for path in ('/api/v2/plugins/other/version', '/api/v2/demo', demo.place, demo.place + '/', demo.place + '/unknown', '/api/v2/plugins/Demo/version'):
        assert (await server.request('GET', path))[0] == HTTPStatus.NOT_FOUND, path
    for method, path in (('DELETE', demo.place + '/version'), ('PUT', demo.place)):  # the second is the address of the plugin itself, which core has
        assert (await server.request(method, path))[0] == HTTPStatus.METHOD_NOT_ALLOWED, path


async def test_a_plugin_takes_no_request_that_core_answers(server, demo):
    routes = {(route.method, '/api/v2' + re.sub(r'{\w+[^/]*}', 'demo', route.resource.canonical))
              for route in make_app(mock.MagicMock()).router.routes()}
    assert len(routes) >= 127 and ('POST', demo.place + '/reload') in routes

    async def enable(services):
        for path in {address for _, address in routes} | {demo.place + '/own'}:
            services.get('app_svc').application.router.add_route('*', path, demo.reach)
    await demo.on(enable)
    for method, path in sorted(routes) + [('GET', demo.place + '/own')]:
        await server.request(method, path, json={})
    assert demo.reached == [('GET', demo.place + '/own')]


async def test_every_route_of_a_plugin_needs_a_login(server, demo):
    """And a change with the login of a user has to come from a page of this server."""
    await demo.on()
    routes = {(route.method, route.resource.canonical) for route in demo.app_svc.plugin_routes if route.resource.canonical.startswith(demo.place + '/')}
    page = str(server.client.make_url('')).rstrip('/')
    assert {method for method, _ in routes} == {'GET', 'HEAD', 'POST'}
    for method, path in routes:
        for headers in ({}, {HEADER_API_KEY: 'wrong'}):
            async with server.client.request(method, path, headers=headers, json={}, allow_redirects=False) as answer:
                assert answer.status == HTTPStatus.UNAUTHORIZED, (method, path)

    await server.client.post('/enter', data=dict(username='red', password=KEYS['red']), headers=dict(Origin=page), allow_redirects=False)
    for path in {address for method, address in routes if method == 'POST'}:
        async with server.client.post(path, headers=dict(Origin=OTHER_PAGE), json={}) as answer:
            assert answer.status == HTTPStatus.FORBIDDEN, path
    async with server.client.post(demo.place + '/things', headers=dict(Origin=page), json=[1]) as answer:
        assert (answer.status, await answer.json()) == (HTTPStatus.OK, [1])


async def test_a_body_that_cannot_be_read_is_refused(server, demo):
    await demo.on()
    for body in ('{', '', b'\xff{}'):
        status, answer = await server.request('POST', demo.place + '/things', data=body)
        assert (status, answer['error']) == (HTTPStatus.BAD_REQUEST, 'Unexpected error occurred while parsing json'), body


async def test_an_upload_has_the_limit_of_the_api(server, demo):
    await demo.on()
    statuses = {}
    for size in (2 * MIB, DEFAULT_UPLOAD_MAX_SIZE_MB * MIB):  # the other pages of this server take 1 MiB
        form = FormData()
        form.add_field('file', bytes(size), filename='file')
        statuses[size] = (await server.request('POST', demo.place + '/files', data=form))[0]
    assert list(statuses.values()) == [HTTPStatus.OK, HTTPStatus.REQUEST_ENTITY_TOO_LARGE]


@pytest.mark.parametrize('turned_off', [False, True])
async def test_an_answer_in_pieces(server, demo, turned_off):
    """Each piece arrives when it is sent. Turning the plugin off ends an answer that would go on."""
    await demo.on()
    async with server.client.get(demo.place + '/pieces', headers={HEADER_API_KEY: KEYS['red']}) as answer:
        assert await answer.content.readexactly(5) == b'first'
        if turned_off:
            await demo.off()
            with pytest.raises(ClientPayloadError):
                await asyncio.wait_for(answer.read(), 5)
        else:
            demo.go_on.set()
            assert await answer.content.read() == b'second'
