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

import asyncio
import itertools
import re
from types import SimpleNamespace

import pytest
from aiohttp import ClientConnectionError, WSCloseCode, WSMsgType, hdrs, web
from yarl import URL

from app.service.auth_svc import check_authorization
from app.utility.base_service import BaseService
from app.utility.plugin_routes import PluginApiRoutes, PluginRoutes


class DemoPages:
    def __init__(self, services, version, static):
        self.auth_svc = services.get('auth_svc')
        self.version = version
        self.static = static
        self.hold = asyncio.Event()

    @check_authorization
    async def gui(self, request):
        return web.Response(text=self.version)

    @check_authorization
    async def item(self, request):
        return web.Response(text=request.match_info['name'])

    @check_authorization
    async def slow(self, request):
        await self.hold.wait()
        return web.Response(text=self.version)

    @check_authorization
    async def socket(self, request):
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        async for message in ws:
            await ws.send_str(message.data)
        return ws

    def register(self, app):
        app.router.add_static('/demo', self.static, append_version=True)
        app.router.add_route('GET', '/plugin/demo/gui', self.gui)
        app.router.add_route('GET', '/plugin/demo/item/{name}', self.item)
        app.router.add_route('GET', '/plugin/demo/slow', self.slow)
        app.router.add_route('GET', '/plugin/demo/socket', self.socket)


GET_PATHS = {'/plugin/demo/gui': 'v1', '/plugin/demo/item/a%20b': 'a b', '/demo/a.js': 'js'}


class DemoPlugin:
    """Does what core does when a plugin is turned on and off, without the plugin."""

    def __init__(self, app_svc, pages, name, enable, expansion):
        self.app_svc, self.pages, self.name = app_svc, pages, name
        self.hooks = [hook for hook in (enable or self.register, expansion) if hook]

    async def register(self, services):
        self.pages.register(services.get('app_svc').application)

    async def on(self):
        application = web.Application()
        for hook in self.hooks:
            await self.app_svc.run_plugin_hook(hook, application)
        assert await self.app_svc.plugin_routes.swap(self.name, application) == 0

    async def off(self):
        return await self.app_svc.plugin_routes.swap(self.name)


@pytest.fixture
async def app_svc(api_v2_client):
    app_svc = BaseService.get_service('app_svc')
    app_svc.plugin_routes.drain_timeout = 0.2
    # As in the running server, when core's contacts have started.
    await asyncio.sleep(0.01)
    app_svc.application.router.freeze()
    with pytest.raises(RuntimeError):
        app_svc.application.router.add_route('GET', '/late', app_svc.start_sniffer_untrusted_agents)
    return app_svc


@pytest.fixture
def make_plugin(app_svc, tmp_path):
    (tmp_path / 'a.js').write_text('js')

    def make(version='v1', name='demo', enable=None, expansion=None):
        return DemoPlugin(app_svc, DemoPages(app_svc.get_services(), version, tmp_path), name, enable, expansion)
    return make


async def fetch(client, path, **kwargs):
    async with client.get(path, allow_redirects=False, **kwargs) as resp:
        return resp.status, await resp.text()


async def test_every_page_follows_the_plugin(api_v2_client, api_cookies, app_svc, make_plugin):
    async def pages():
        return {path: await fetch(api_v2_client, path, cookies=api_cookies) for path in GET_PATHS}
    before = await pages()
    plugin = make_plugin()
    await plugin.on()
    assert await pages() == {path: (200, text) for path, text in GET_PATHS.items()}
    assert await plugin.off() == 0
    assert await pages() == before
    await plugin.on()
    await make_plugin('v2').on()
    assert (await fetch(api_v2_client, '/plugin/demo/gui', cookies=api_cookies)) == (200, 'v2')


async def test_pages_still_need_a_login(api_v2_client, app_svc, make_plugin):
    await make_plugin().on()
    api_v2_client.session.cookie_jar.clear()
    async with api_v2_client.get('/plugin/demo/gui', allow_redirects=False) as resp:
        assert (resp.status, resp.headers['Location']) == (302, '/login')


async def test_root_router_is_not_touched(app_svc, make_plugin):
    router = app_svc.application.router
    before = list(router.resources())
    plugin = make_plugin()
    await plugin.on()
    assert list(router.resources()) == before
    assert len(app_svc.plugin_routes) > 0
    await plugin.off()
    assert len(app_svc.plugin_routes) == 0


async def test_core_pages_win_over_plugin_pages(api_v2_client, api_cookies, app_svc, make_plugin):
    async def steal(request):
        return web.Response(text='stolen')

    routes = {('GET' if route.method == '*' else route.method, route.resource.canonical)
              for route in app_svc.application.router.routes()
              if '{' not in route.resource.canonical and route.resource.canonical != '/'}
    assert routes

    async def enable(services):
        for core_path in {path for _, path in routes}:
            services.get('app_svc').application.router.add_route('*', core_path, steal)
    await make_plugin(enable=enable).on()
    for method, path in routes:
        async with api_v2_client.request(method, path, allow_redirects=False, cookies=api_cookies) as resp:
            assert 'stolen' not in await resp.text(), (method, path)


@pytest.mark.parametrize('wait', [False, True])
async def test_requests_in_flight(api_v2_client, api_cookies, app_svc, make_plugin, wait):
    plugin = make_plugin()
    await plugin.on()
    request = asyncio.ensure_future(fetch(api_v2_client, '/plugin/demo/slow', cookies=api_cookies))
    ws = await api_v2_client.ws_connect('/plugin/demo/socket')
    await ws.send_str('hello')
    assert await ws.receive_str() == 'hello'
    if wait:
        asyncio.get_running_loop().call_later(0.05, plugin.pages.hold.set)
    assert await plugin.off() == 0
    if wait:
        assert await request == (200, 'v1')
    else:
        with pytest.raises(ClientConnectionError):
            await request
    assert (await ws.receive(timeout=1)).type in (WSMsgType.CLOSE, WSMsgType.CLOSED, WSMsgType.ERROR)


async def test_plugin_closes_its_own_websockets(api_v2_client, api_cookies, app_svc, make_plugin):
    sockets = set()

    async def socket(request):
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        sockets.add(ws)
        async for _ in ws:
            pass
        return ws

    async def close(app):
        for ws in sockets:
            await ws.close(code=WSCloseCode.GOING_AWAY)

    async def enable(services):
        application = services.get('app_svc').application
        application.router.add_route('GET', '/plugin/demo/socket', socket)
        application.on_shutdown.append(close)
    plugin = make_plugin(enable=enable)
    await plugin.on()
    ws = await api_v2_client.ws_connect('/plugin/demo/socket')
    off = asyncio.ensure_future(plugin.off())
    assert (await ws.receive(timeout=1)).data == WSCloseCode.GOING_AWAY
    assert await off == 0


async def test_request_that_does_not_end_is_reported(api_v2_client, app_svc, make_plugin):
    began, release = asyncio.Event(), asyncio.Event()

    async def stubborn(request):
        began.set()
        while not release.is_set():
            try:
                await asyncio.sleep(0.01)
            except asyncio.CancelledError:
                pass

    async def enable(services):
        services.get('app_svc').application.router.add_route('GET', '/plugin/demo/stubborn', stubborn)
    plugin = make_plugin(enable=enable)
    await plugin.on()
    request = asyncio.ensure_future(fetch(api_v2_client, '/plugin/demo/stubborn'))
    await began.wait()
    assert await plugin.off() == 1
    release.set()
    await asyncio.gather(request, return_exceptions=True)


async def test_middleware_of_a_plugin_runs_on_its_pages_only(api_v2_client, api_cookies, app_svc, make_plugin):
    @web.middleware
    async def refuse(request, handler):
        raise web.HTTPForbidden()

    async def enable(services):
        application = services.get('app_svc').application
        application.middlewares.append(refuse)
        plugin.pages.register(application)
    plugin = make_plugin(enable=enable)
    await plugin.on()
    assert {(await fetch(api_v2_client, path))[0] for path in GET_PATHS} == {403}
    assert (await fetch(api_v2_client, '/api/v2/health', cookies=api_cookies))[0] == 200


async def test_application_that_cannot_start_changes_nothing(api_v2_client, api_cookies, app_svc, make_plugin):
    ended = []

    async def fail(app):
        raise ValueError('not this time')

    async def open_and_close(app):
        yield
        ended.append(app)

    async def enable(services):
        application = services.get('app_svc').application
        application.cleanup_ctx.append(open_and_close)
        application.on_startup.append(fail)
    await make_plugin().on()
    with pytest.raises(ValueError):
        await make_plugin('v2', enable=enable).on()
    assert len(ended) == 1
    assert (await fetch(api_v2_client, '/plugin/demo/gui', cookies=api_cookies)) == (200, 'v1')


async def test_shutdown_handler_that_does_not_end_is_reported(app_svc, make_plugin):
    release = asyncio.Event()

    async def stubborn(app):
        while not release.is_set():
            try:
                await asyncio.sleep(0.01)
            except asyncio.CancelledError:
                pass

    async def enable(services):
        services.get('app_svc').application.on_shutdown.append(stubborn)
    plugin = make_plugin(enable=enable)
    await plugin.on()
    assert await plugin.off() == 1
    release.set()


async def test_hooks_running_together_keep_their_own_routes(api_v2_client, app_svc, make_plugin):
    def enable_for(name):
        async def page(request):
            return web.Response(text=name)

        async def enable(services):
            await asyncio.sleep(0)
            BaseService.get_service('app_svc').application.router.add_route('GET', '/plugin/%s/gui' % name, page)
            await asyncio.sleep(0)

        async def expansion(services):
            api = web.Application()
            api.router.add_route('GET', '/more', page)
            services.get('app_svc').register_subapp('/plugin/%s/sub' % name, api)
        return dict(enable=enable, expansion=expansion)
    plugins = [make_plugin(name=name, **enable_for(name)) for name in ('one', 'two', 'three')]
    await asyncio.gather(*(p.on() for p in plugins))
    await plugins[1].off()
    for page in ('gui', 'sub/more'):
        answers = [await fetch(api_v2_client, '/plugin/%s/%s' % (p.name, page)) for p in plugins]
        assert answers == [(200, 'one'), (404, '404: Not Found'), (200, 'three')]


async def _echo(request):
    """What a page can see of its request."""
    return web.json_response(dict(method=request.method, match=dict(request.match_info), route=request.match_info.route.resource.canonical),
                             headers={'X-Page': 'demo'})


class _View(web.View):
    async def get(self):
        return await _echo(self.request)

    async def delete(self):
        return await _echo(self.request)


def _sub_application(place=''):
    application = web.Application()
    application.router.add_get(place + '/page/{name}', _echo)
    return application


# Every way in which aiohttp lets an application add pages, here all below one address. The names are the methods of aiohttp.
WAYS_TO_ADD = {
    'add_delete': lambda app, place: app.router.add_delete(place + '/delete/{name}', _echo),
    'add_get': lambda app, place: app.router.add_get(place + r'/get/{number:\d+}', _echo),
    'add_head': lambda app, place: app.router.add_head(place + '/head', _echo),
    'add_options': lambda app, place: app.router.add_options(place + '/options', _echo),
    'add_patch': lambda app, place: app.router.add_patch(place + '/patch', _echo),
    'add_post': lambda app, place: app.router.add_post(place + '/several', _echo),
    'add_put': lambda app, place: app.router.add_put(place + '/several', _echo),
    'add_resource': lambda app, place: app.router.add_resource(place + '/resource/{rest:.*}', name='resource').add_route('GET', _echo),
    'add_route': lambda app, place: app.router.add_route('*', place + '/any', _echo),
    'add_routes': lambda app, place: app.router.add_routes([web.get(place + '/listed', _echo), web.view(place + '/listed-view', _View)]),
    'add_static': lambda app, place: app.router.add_static(place + '/static-files', 'static', name='static-files', append_version=True),
    'add_view': lambda app, place: app.router.add_view(place + '/view', _View),
    'add_subapp': lambda app, place: app.add_subapp(place + '/sub/', _sub_application()),
    'add_domain': lambda app, place: app.add_domain('other.example', _sub_application(place)),
}
METHODS = sorted(hdrs.METH_ALL - {hdrs.METH_CONNECT})
VALUES = {'name': 'a%20b', 'number': '12', 'rest': 'deep/er%2Fpath', 'filename': 'a.js'}
API = '/api/v2'


def _addresses(application, place):
    """Addresses of every page of the application, and some beside them."""
    found = set()
    for resource in application.router.resources():
        path = re.sub(r'\{(\w+)[^}]*\}', lambda name: VALUES[name[1]], resource.canonical)
        path += '/a.js' if isinstance(resource, web.StaticResource) else 'page/a%20b' if path.endswith('/') else ''
        path = path if path.startswith('/') else place + '/page/a%20b'  # a domain
        path = place + '/sub/page/a%20b' if path == place + '/sub' else path
        found |= {path, path + '/', path + '/more', path.rsplit('/', 1)[0] or '/', path.replace('12', 'twelve'), path.replace('%2F', '/')}
    return sorted(found)


@web.middleware
async def _mark(request, handler):
    """In the place of what the API does for each of its routes, such as asking for a login."""
    try:
        answer = await handler(request)
    except web.HTTPException as e:
        e.headers['X-Api'] = API
        raise
    answer.headers['X-Api'] = API
    return answer


@pytest.mark.parametrize('in_api', [False, True], ids=['page', 'route of the API'])
async def test_pages_answer_as_if_they_were_core_pages(aiohttp_client, tmp_path, monkeypatch, in_api):
    """A page that a plugin adds in any way answers every request as it does when core itself has it there."""
    names = {name for owner in (web.UrlDispatcher, web.Application) for name in dir(owner) if name.startswith('add_')}
    assert set(WAYS_TO_ADD) == names, 'Add each way in which aiohttp can add a page.'
    monkeypatch.chdir(tmp_path)
    (tmp_path / 'static').mkdir()
    (tmp_path / 'static' / 'a.js').write_text('js')
    direct, of_plugin, root, routes = web.Application(), web.Application(), web.Application(), PluginRoutes()
    place = API + '/plugins/demo' if in_api else ''
    for add in WAYS_TO_ADD.values():
        add(of_plugin, place)
    if in_api:
        in_core, api, domain = [web.Application(middlewares=[_mark]) for _ in range(3)]
        for name, add in WAYS_TO_ADD.items():
            if name != 'add_domain':  # aiohttp does not take it in an application that gets an address
                add(in_core, place.removeprefix(API))
        domain.add_subapp(place, _sub_application())
        direct.add_domain('other.example', domain)
        api.router.register_resource(PluginApiRoutes('/plugins', SimpleNamespace(plugin_routes=routes)))
        direct.add_subapp(API, in_core)
        root.add_subapp(API, api)
    else:
        for add in WAYS_TO_ADD.values():
            add(direct, place)
    root.router.register_resource(routes)
    clients = [await aiohttp_client(application) for application in (direct, root)]
    await routes.swap('demo', of_plugin)

    async def ask(client, method, path, host):
        async with client.request(method, URL(path, encoded=True), headers=dict(Host=host), allow_redirects=False) as answer:
            return (answer.status, {name: answer.headers.get(name) for name in ('Allow', 'Content-Type', 'Location', 'X-Api', 'X-Page')},
                    await answer.text())

    different, statuses, addresses = {}, set(), _addresses(of_plugin, place)
    for path, method, host in itertools.product(addresses, METHODS, ('caldera.example', 'other.example')):
        expected, actual = [await ask(client, method, path, host) for client in clients]
        statuses.add(expected[0])
        if actual != expected:
            different[method, path, host] = expected, actual
    assert len(addresses) >= 40 and statuses >= {200, 404, 405}, (len(addresses), statuses)
    assert different == {}
