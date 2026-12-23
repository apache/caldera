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
import copy
import errno
import gc
import glob
import inspect
import itertools
import os
import pickle
import socket
import stat
import sys
from unittest.mock import AsyncMock

import pytest
import yaml
from aiohttp import web

from app.objects.c_ability import Ability
from app.objects.c_adversary import Adversary
from app.objects.c_agent import Agent
from app.objects.c_operation import Operation
from app.objects.c_planner import Planner
from app.objects.c_plugin import Plugin
from app.objects.c_schedule import Schedule
from app.objects.c_source import Source
from app.objects.secondclass.c_executor import Executor
from app.objects.secondclass.c_fact import Fact
from app.objects.secondclass.c_link import Link
from app.objects.secondclass.c_parser import Parser
from app.objects.secondclass.c_requirement import Requirement
from app.service.plugin_svc import PluginChangeFailed, PluginChangeRefused, PluginService
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld

ABILITY = 'a0000000-0000-4000-8000-000000000001'

# A plugin that registers one of each kind. It stops with an error after `demo.steps` of them.
PARTS = '''
import asyncio
import types

from aiohttp import web

from app.objects.c_ability import Ability
from app.objects.c_data_encoder import DataEncoder
from app.objects.c_obfuscator import Obfuscator
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld

VERSION = 1
TASKS = []


class DemoService(BaseService):
    def __init__(self):
        self.add_service('demo_svc', self)
        self.server = None

    async def close(self):
        if self.server:
            self.server.close()
            await self.server.wait_closed()

    async def payload(self, headers):
        return 'demo.sh', 'demo.sh'


class DemoEncoder(DataEncoder):
    encode = decode = lambda self, data, **_: data


async def page(request):
    return web.Response(text='version %d' % VERSION)


async def payload(services, args):
    return 'demo.bin', 'demo.bin'


def on_event(event, **kwargs):
    pass


async def work():
    await asyncio.Event().wait()


async def add_service(services):
    DemoService()


async def add_port(services):
    services['demo_svc'].server = await asyncio.start_server(lambda reader, writer: writer.close(), '127.0.0.1', 0)


async def add_page(services):
    services.get('app_svc').application.router.add_route('GET', '/plugin/demo/gui', page)


async def add_folder(services):
    services.get('app_svc').application.router.add_static('/demo', 'plugins/demo/static', append_version=True)


async def add_pages_of_its_own(services):
    more = web.Application()
    more.router.add_route('GET', '/more', page)
    services.get('app_svc').register_subapp('/plugin/demo/sub', more)


async def add_payload(services):
    await services.get('file_svc').add_special_payload('demo.bin', payload)


async def add_packer(services):
    services.get('file_svc').packers['demo'] = types.SimpleNamespace(Packer=DemoService, __module__=__name__)


async def add_websocket(services):
    contact = next(c for c in services.get('contact_svc').contacts if c.name == 'websocket')
    contact.handler.handles.append(types.SimpleNamespace(tag='demo', callback=page))


async def add_listener(services):
    await services.get('event_svc').register_global_event_listener(on_event)


async def add_obfuscator(services):
    await services.get('data_svc').store(Obfuscator(name='demo', description='', module='plugins.demo.app.parts'))


async def add_encoder(services):
    await services.get('data_svc').store(DemoEncoder('demo', ''))


async def add_requirement(services):
    services.get('planning_svc')._cached_requirement_modules['demo'] = DemoEncoder('demo', '')


async def add_ability(services):
    await services.get('data_svc').store(Ability(ability_id='made-in-code', name='made in code', plugin='demo'))


async def add_task(services):
    TASKS.append(asyncio.get_running_loop().create_task(work()))


async def do_nothing(services):
    pass


ENABLE = [add_service, add_port, add_task, add_page, add_folder, add_pages_of_its_own, add_payload, add_packer, add_websocket, add_listener]
EXPAND = [add_obfuscator, add_encoder, add_requirement, add_ability, add_task, do_nothing]


async def run(services, steps, first):
    for number, step in enumerate(steps, first):
        await step(services)
        if BaseWorld.get_config('demo.steps') == number:
            if BaseWorld.get_config('demo.cancelled'):
                raise asyncio.CancelledError
            raise ValueError('stopped after %s' % step.__name__)
'''

HOOK = '''
from plugins.demo.app import parts

name = 'Demo'
description = 'A test plugin'
address = '/plugin/demo/gui'
live = ('on', 'off', 'reload')


async def enable(services):
    await parts.run(services, parts.ENABLE, 1)


async def expansion(services):
    await parts.run(services, parts.EXPAND, len(parts.ENABLE) + 1)


async def destroy(services):
    await services['demo_svc'].close()  # fails when it is called twice for one start
'''

FILES = {
    'hook.py': HOOK,
    'app/parts.py': PARTS,
    'static/a.js': 'js',
    'templates/demo.html': 'demo',
    'data/abilities/discovery/%s.yml' % ABILITY: '- id: %s\n  name: Demo ability\n  tactic: discovery\n  technique: {attack_id: T1033, name: x}\n'
                                                 '  platforms: {linux: {sh: {command: whoami}}}\n' % ABILITY,
    'data/adversaries/demo.yml': 'id: demo-adversary\nname: Demo adversary\ndescription: x\natomic_ordering: [%s]\n' % ABILITY,
    'data/sources/demo.yml': 'id: demo-source\nname: Demo source\nfacts: [{trait: a.b, value: c}]\n',
    'data/planners/demo.yml': 'id: demo-planner\nname: Demo planner\ndescription: x\nmodule: plugins.demo.app.parts\n',
    'data/objectives/demo.yml': 'id: demo-objective\nname: Demo objective\ndescription: x\ngoals: []\n',
    'data/payloads/demo.yml': 'standard_payloads: {demo.txt: {description: x}}\nspecial_payloads: {demo.sh: {service: demo_svc, function: payload}}\n',
}


def core_objects():
    """The stored objects without the collections that plugins add. Those are kept, such as the progress of a student."""
    data_svc = BaseService.get_service('data_svc')
    return {kind: data_svc.ram[kind] for kind in data_svc.kinds_of_core}


def held_code_of(name):
    """Everything that belongs to a plugin's code and is still reachable from a service, by any way at all."""
    ram = BaseService.get_service('data_svc').ram
    found, seen, todo = [], {id(ram)}, [*BaseService.get_services().values(), *core_objects().values()]
    while todo:
        thing = todo.pop()
        if id(thing) in seen or inspect.ismodule(thing) or inspect.isframe(thing):
            continue
        seen.add(id(thing))
        kind = thing if isinstance(thing, type) or inspect.isfunction(thing) or inspect.iscoroutine(thing) else type(thing)
        module = kind.cr_frame.f_globals['__name__'] if inspect.iscoroutine(kind) and kind.cr_frame else getattr(kind, '__module__', None)
        if str(module).startswith('plugins.%s.' % name):
            found.append(thing)
        elif inspect.isfunction(thing):  # its globals would lead to every module
            todo.extend([*(thing.__closure__ or ()), *vars(thing).values()])
        elif not isinstance(thing, asyncio.AbstractEventLoop):
            todo.extend(gc.get_referents(thing))
    assert len(seen) > 1000
    return found


def open_ports():
    """How many TCP ports this process listens on, no matter who opened them."""
    found = set()
    for number in map(int, os.listdir('/dev/fd')):
        try:
            if not stat.S_ISSOCK(os.fstat(number).st_mode):
                continue
            sock = socket.socket(fileno=number)
        except OSError:  # closed since it was listed
            continue
        try:
            if sock.family in (socket.AF_INET, socket.AF_INET6) and sock.type == socket.SOCK_STREAM and sock.getsockname()[1]:
                try:
                    sock.getpeername()
                except OSError as e:  # it has a port and nobody at the other end
                    if e.errno == errno.ENOTCONN:
                        found.add(sock.getsockname())
        finally:
            sock.detach()  # it belongs to somebody else; macOS ends a process that copies or closes a guarded file
    assert found  # the test client's server
    return len(found)


@pytest.fixture
async def app_svc(api_v2_client, plugin_on_disk, monkeypatch):
    app_svc, services = BaseService.get_service('app_svc'), dict(BaseService.get_services())
    app_svc.plugin_routes.drain_timeout = 0.1
    await asyncio.sleep(0.01)  # core's page packs
    app_svc.application.router.freeze()  # as in the running server
    monkeypatch.setitem(BaseWorld._app_configuration, 'main', copy.deepcopy(BaseWorld.get_config()))
    BaseWorld.set_config('main', 'plugins', ['other'])
    data_svc = BaseService.get_service('data_svc')
    monkeypatch.setattr(data_svc, 'kinds_of_core', tuple(data_svc.schema), raising=False)
    ram = data_svc.ram
    ram['sources'].append(Source(id='mine', name='mine', facts=[Fact(trait='only.in', value='memory')]))
    ram['abilities'].append(Ability(ability_id='mine', name='mine', executors=[Executor(name='sh', platform='linux')]))
    await data_svc.create_or_update_everything_adversary()
    yield app_svc
    for plugin in ram['plugins']:
        destroy = plugin.get_hook('destroy') if plugin.started else None
        if destroy:
            await destroy(app_svc.get_services())  # closes the port
    ram['plugins'].clear()  # else the client imports their code again when it ends
    BaseService.get_services().clear()
    BaseService.get_services().update(services)


@pytest.fixture
def settings(tmp_path):
    path = tmp_path / 'settings.yml'
    path.write_text('host: 127.0.0.1\nplugins: [other]\nusers: {red: {red: secret}}\n')
    path.chmod(0o640)
    return path


@pytest.fixture
def plugin_svc(app_svc, settings, monkeypatch):
    for limit, seconds in dict(HOOK_LIMIT=2, GRACE=0.1, SHUTDOWN_WAIT=0.1).items():
        monkeypatch.setattr(PluginService, limit, seconds)
    return PluginService(config_path=str(settings))


@pytest.fixture
async def add_plugin(plugin_svc, plugin_on_disk):
    """Write a plugin to disk and make it known to the server, as the start of the server does."""
    async def add(name='demo', on=True, **files):
        plugin_on_disk(name, **files)
        plugin = Plugin(name=name)
        assert plugin.load_plugin()
        await BaseService.get_service('data_svc').store(plugin)
        if on:
            assert await plugin_svc.switch(plugin, True) == dict(saved=True, reasons=[])
        return plugin
    return add


@pytest.fixture
async def demo(add_plugin):
    return await add_plugin(**FILES)


@pytest.fixture
def start_server(app_svc, plugin_on_disk):
    """Start a plugin the way server.py does it before the server answers its first request."""
    async def start(name='demo', **files):
        data_svc = BaseService.get_service('data_svc')
        plugin_on_disk(name, **files)
        data_svc.ram['plugins'].clear()
        app_svc._loaded_plugins, app_svc._expansions_loaded = [], False  # as in a new process
        BaseWorld.set_config('main', 'plugins', ['other', name])
        await app_svc.load_plugins([name])
        for _ in range(500):
            if app_svc.get_loaded_plugins() and not app_svc.get_loaded_plugins()[0].changing:
                break
            await asyncio.sleep(0.01)
        plugin, = app_svc.get_loaded_plugins()
        enabled = await data_svc.locate('plugins', dict(enabled=True))
        await data_svc.reload_data(enabled)
        await app_svc.load_plugin_expansions(enabled)
        return plugin
    return start


@pytest.fixture
def shape(app_svc):
    """What the server holds and serves now, so that a test can see any difference."""
    def make():
        services = app_svc.get_services()
        file_svc = services['file_svc']
        return dict(
            objects={kind: sorted((str(o.unique), o.display.get('atomic_ordering')) for o in objects)
                     for kind, objects in core_objects().items() if kind != 'plugins'},
            routes=sorted((r.method, r.resource.canonical) for r in app_svc.plugin_routes),
            services=sorted(services),
            payloads=[sorted(file_svc.special_payloads), sorted(file_svc.packers), copy.deepcopy(BaseWorld.get_config(name='payloads'))],
            handlers=len(next(c for c in services['contact_svc'].contacts if c.name == 'websocket').handler.handles),
            listeners=len(services['event_svc'].global_listeners),
            requirements=sorted(services['planning_svc']._cached_requirement_modules),
            templates=app_svc._template_loader().searchpath,
            ports=open_ports(),
            tasks=sorted(t.get_coro().__qualname__ for t in asyncio.all_tasks() if t.get_coro().__qualname__ != 'RequestHandler.start'),
        )
    return make


REFUSED = None  # a list while a test wants to know; Python cannot take an audit hook away again


def _audit(event, args):
    if REFUSED is None:
        return
    if event in ('subprocess.Popen', 'os.system', 'os.posix_spawn', 'os.exec', 'os.fork', 'os.forkpty'):
        what = 'runs %s' % (args[:1],)
    elif event == 'socket.getaddrinfo' and args[0] not in (None, '', 'localhost', '127.0.0.1', '::1'):
        what = 'looks for %s' % args[0]
    elif event == 'socket.connect' and isinstance(args[1], tuple) and args[1][0] not in ('127.0.0.1', '::1'):
        what = 'connects to %s' % args[1][0]
    else:
        return
    REFUSED.append(what)
    raise PermissionError('a change made on a web page %s' % what)


sys.addaudithook(_audit)


@pytest.fixture
def outside(monkeypatch):
    """What was refused in the test, because it runs a program or leaves this machine, as every download and installation does."""
    monkeypatch.setattr(sys.modules[__name__], 'REFUSED', [])
    return REFUSED


def changes(before, after):
    return {part: (before[part], after[part]) for part in before if before[part] != after[part]}


def edit(folder, path, old, new):
    """Change a file, and keep its size and time: Python alone would not see that it changed."""
    file, stat = folder / path, (folder / path).stat()
    text = file.read_text()
    assert old in text
    file.write_text(text.replace(old, new))
    os.utime(file, ns=(stat.st_atime_ns, stat.st_mtime_ns))


async def get(client, path):
    async with client.get(path, allow_redirects=False) as resp:
        return resp.status, await resp.text()


class TestOnOffReload:
    async def test_everything_leaves_and_comes_back(self, api_v2_client, plugin_svc, add_plugin, shape, settings, outside):
        demo = await add_plugin(on=False, **FILES)
        off = shape()
        await plugin_svc.switch(demo, True)
        on = shape()
        parts = sys.modules['plugins.demo.app.parts']
        assert (demo.state, demo.live, demo.enabled_next_start) == ('on', ['on', 'off', 'reload'], True)
        assert await get(api_v2_client, '/plugin/demo/gui') == (200, 'version 1')
        assert set(changes(off, on)) == set(off)
        for _ in range(2):
            assert await plugin_svc.switch(demo, False) == dict(saved=True, reasons=[])
            assert (demo.state, changes(off, shape())) == ('off', {})
            assert (await get(api_v2_client, '/plugin/demo/gui'))[0] == 404
            assert yaml.safe_load(settings.read_text())['plugins'] == ['other']
            assert await plugin_svc.switch(demo, True) == dict(saved=True, reasons=[])
            assert (demo.state, changes(on, shape())) == ('on', {})
            assert yaml.safe_load(settings.read_text())['plugins'] == ['other', 'demo']
        assert await plugin_svc.reload(demo) == dict(saved=True, reasons=[])
        assert (demo.state, changes(on, shape())) == ('on', {})
        assert sys.modules['plugins.demo.app.parts'] is not parts
        assert outside == []

    async def test_after_off_no_service_reaches_its_code(self, plugin_svc, demo):
        parts = sys.modules['plugins.demo.app.parts']
        assert len(held_code_of('demo')) >= len(parts.ENABLE + parts.EXPAND) / 2
        await plugin_svc.switch(demo, False)
        assert held_code_of('demo') == []

    async def test_start_that_fails_at_any_point_leaves_nothing(self, api_v2_client, plugin_svc, add_plugin, shape, settings):
        demo = await add_plugin(on=False, **FILES)
        before, saved, tried = shape(), settings.read_text(), 0
        import plugins.demo.app.parts as parts
        for number, step in enumerate(parts.ENABLE + parts.EXPAND, 1):
            BaseWorld.set_config('main', 'demo.steps', number)
            with pytest.raises(PluginChangeFailed) as e:
                await plugin_svc.switch(demo, True)
            assert e.value.details == dict(reasons=['ValueError: stopped after %s' % step.__name__])
            assert (demo.state, demo.enabled, demo.enabled_next_start) == ('failed', False, False)
            assert changes(before, shape()) == {}, step.__name__
            assert held_code_of('demo') == [], step.__name__
            assert (settings.read_text(), (await get(api_v2_client, '/plugin/demo/gui'))[0]) == (saved, 404)
            if number % 2:  # what was undone is not undone again
                assert await plugin_svc.switch(demo, False) == dict(saved=True, reasons=[]), step.__name__
                assert (demo.state, changes(before, shape())) == ('off', {}), step.__name__
            tried += 1
        assert tried > 10
        BaseWorld.set_config('main', 'demo.steps', 0)
        assert await plugin_svc.switch(demo, True) == dict(saved=True, reasons=[])
        assert demo.state == 'on'

    async def test_own_copy_and_unsaved_facts_stay(self, plugin_svc, demo):
        ram = BaseService.get_service('data_svc').ram
        mine = next(a for a in ram['abilities'] if a.ability_id == ABILITY)
        mine.plugin, mine.name = '', 'My own copy'
        await plugin_svc.switch(demo, False)
        await plugin_svc.switch(demo, True)
        assert [a.name for a in ram['abilities'] if a.ability_id == ABILITY] == ['My own copy']
        assert [f.value for s in ram['sources'] if s.id == 'mine' for f in s.facts] == ['memory']

    async def test_what_is_already_so_changes_nothing(self, plugin_svc, demo, shape, settings):
        before, others = shape(), (sys.modules['plugins.demo.app.parts'], settings.stat().st_mtime_ns)
        assert await plugin_svc.switch(demo, True) == dict(saved=True, reasons=[])
        assert changes(before, shape()) == {}
        assert others == (sys.modules['plugins.demo.app.parts'], settings.stat().st_mtime_ns)

    async def test_plugins_on_disk_keep_their_word(self, request, plugin_svc, shape, monkeypatch, outside):
        """Every shipped plugin that says it can change while the server runs: off, on, reload, and the state can be saved.
        None of that runs a program or leaves this machine."""
        monkeypatch.chdir(request.config.rootpath)
        monkeypatch.setattr(PluginService, 'HOOK_LIMIT', 60)
        data_svc, plugins = BaseService.get_service('data_svc'), []
        await data_svc._load_data_encoders([])
        for hook in sorted(glob.glob('plugins/*/hook.py')):
            plugin = Plugin(name=hook.split(os.sep)[1])
            if plugin.load_plugin() and plugin.live:
                await data_svc.store(plugin)
                plugins.append(plugin)
        if not plugins:
            pytest.skip('no plugin in the plugins folder has a `live` line')
        for plugin in plugins:
            before = shape()
            await plugin_svc.switch(plugin, True)
            await asyncio.sleep(0.5)  # its own tasks may do that a moment later
            assert outside == [], plugin.name
            on = shape()
            assert on['routes'], plugin.name
            for _ in range(2):
                assert await plugin_svc.switch(plugin, False) == dict(saved=True, reasons=[]), plugin.name
                assert changes(before, shape()) == {}, plugin.name
                assert held_code_of(plugin.name) == [], plugin.name
                await plugin_svc.switch(plugin, True)
                assert changes(on, shape()) == {}, plugin.name
            if 'reload' in plugin.live:
                assert await plugin_svc.reload(plugin) == dict(saved=True, reasons=[]), plugin.name
                assert changes(on, shape()) == {}, plugin.name
            pickle.loads(pickle.dumps({k: v for k, v in data_svc.ram.items() if k not in data_svc.NOT_SAVED}))
            await plugin_svc.switch(plugin, False)
            assert outside == [], plugin.name
        print('\n%d plugins checked: %s' % (len(plugins), ', '.join(p.name for p in plugins)))


class TestServerStartThatFailed:
    """Caldera starts also when a plugin does not, and leaves what that plugin has added by then. The next change has to deal with it."""

    WAYS = {  # what a user can do next, by the state that the plugin is in
        'failed': ('on', 'on, and it fails again', 'off'),
        'on': ('off', 'reload'),  # Caldera serves a plugin whose expansion hook failed
    }

    @pytest.mark.parametrize('way', sorted({way for ways in WAYS.values() for way in ways}))
    async def test_at_any_point_nothing_is_left_or_there_twice(self, plugin_svc, start_server, shape, way):
        demo = await start_server(**FILES)
        assert demo.state == 'on'
        await plugin_svc.switch(demo, False)
        off, tried = shape(), 0
        await plugin_svc.switch(demo, True)
        on = shape()
        await plugin_svc.switch(demo, False)
        parts = sys.modules['plugins.demo.app.parts']
        for number, step in enumerate(parts.ENABLE + parts.EXPAND, 1):
            BaseWorld.set_config('main', 'demo.steps', number)
            demo = await start_server()
            if way not in self.WAYS[demo.state]:
                await plugin_svc.switch(demo, False)
                continue
            assert changes(off, shape()), step.__name__
            if way == 'on, and it fails again':
                with pytest.raises(PluginChangeFailed) as e:
                    await plugin_svc.switch(demo, True)
                assert e.value.details == dict(reasons=['ValueError: stopped after %s' % step.__name__])
                assert (demo.state, changes(off, shape()), held_code_of('demo')) == ('failed', {}, []), step.__name__
            BaseWorld.set_config('main', 'demo.steps', 0)
            if way == 'off':
                assert await plugin_svc.switch(demo, False) == dict(saved=True, reasons=[]), step.__name__
                assert (demo.state, changes(off, shape()), held_code_of('demo')) == ('off', {}, []), step.__name__
            change = plugin_svc.reload(demo) if way == 'reload' else plugin_svc.switch(demo, True)
            assert await change == dict(saved=True, reasons=[]), step.__name__
            assert (demo.state, changes(on, shape())) == ('on', {}), step.__name__
            assert await plugin_svc.switch(demo, False) == dict(saved=True, reasons=[]), step.__name__
            assert (demo.state, changes(off, shape()), held_code_of('demo')) == ('off', {}, []), step.__name__
            tried += 1
        assert tried >= {'off': 16, 'reload': 6}.get(way, 10)

    async def test_cancelled_start_is_cleaned_up_too(self, plugin_svc, start_server, shape):
        demo = await start_server(**FILES)
        await plugin_svc.reload(demo)
        on = shape()
        await plugin_svc.switch(demo, False)
        BaseWorld.set_config('main', 'demo.steps', 3)
        BaseWorld.set_config('main', 'demo.cancelled', True)
        demo = await start_server()
        assert (demo.enabled, demo.error, demo.state) == (False, None, 'needs_restart')
        BaseWorld.set_config('main', 'demo.steps', 0)
        assert await plugin_svc.switch(demo, True) == dict(saved=True, reasons=[])
        assert (demo.state, changes(on, shape())) == ('on', {})

    async def test_what_cannot_be_cleaned_up_needs_a_restart(self, plugin_svc, start_server):
        BaseWorld.set_config('main', 'demo.steps', 3)
        demo = await start_server(**dict(FILES, **{'hook.py': HOOK + "    raise ValueError('no')\n"}))
        answer = await plugin_svc.switch(demo, True)
        assert answer == dict(saved=True, reasons=['its destroy hook failed: ValueError: no'])
        assert (demo.state, demo.enabled, demo.live, demo.enabled_next_start) == ('needs_restart', False, [], True)

    async def test_core_service_that_it_replaced_is_not_taken_away(self, plugin_svc, start_server, shape):
        BaseWorld.set_config('main', 'demo.steps', 3)
        enable = "async def enable(services):\n    services['learning_svc'] = parts.DemoEncoder('x', '')\n"
        demo = await start_server(**dict(FILES, **{'hook.py': HOOK.replace('async def enable(services):\n', enable)}))
        before = shape()
        assert await plugin_svc.switch(demo, True) == dict(saved=True, reasons=['it replaced the core service "learning_svc"'])
        assert (demo.state, demo.enabled, changes(before, shape())) == ('needs_restart', False, {})

    async def test_refused_change_leaves_it_as_it_was(self, plugin_svc, start_server, shape, tmp_path):
        BaseWorld.set_config('main', 'demo.steps', 3)
        demo = await start_server(**FILES)
        before = shape()
        edit(tmp_path / 'plugins/demo', 'app/parts.py', 'def page', 'dfe page')
        with pytest.raises(PluginChangeRefused, match='The new code has an error'):
            await plugin_svc.switch(demo, True)
        assert (demo.state, changes(before, shape())) == ('failed', {})

    @pytest.mark.parametrize('line', ['', "live = ('on',)"])
    async def test_off_is_not_called_off_when_it_cannot_be_cleaned_up(self, plugin_svc, start_server, shape, settings, line):
        BaseWorld.set_config('main', 'demo.steps', 3)
        demo = await start_server(**dict(FILES, **{'hook.py': HOOK.replace("live = ('on', 'off', 'reload')", line)}))
        before = shape()
        answer = await plugin_svc.switch(demo, False)
        assert (answer['saved'], len(answer['reasons'])) == (True, 1)
        assert (demo.state, demo.enabled_next_start, changes(before, shape())) == ('needs_restart', False, {})
        assert yaml.safe_load(settings.read_text())['plugins'] == ['other']


class TestNoLiveSupport:
    @pytest.mark.parametrize('line', ['', "live = ('on', 'of')", "live = ('reload',)"])
    async def test_only_the_choice_is_saved(self, plugin_svc, add_plugin, shape, settings, line):
        plugin = await add_plugin(on=False, **dict(FILES, **{'hook.py': HOOK.replace("live = ('on', 'off', 'reload')", line)}))
        before = shape()
        plugin.enabled = True  # as after the start of a server that has it in its settings
        BaseWorld.set_config('main', 'plugins', ['other', 'demo'])
        plugin_svc = PluginService(config_path=str(settings))
        for enabled, state, reasons in ((False, 'needs_restart', 1), (True, 'on', 0)):
            answer = await plugin_svc.switch(plugin, enabled)
            assert (answer['saved'], len(answer['reasons']), plugin.state) == (True, reasons, state)
            assert ('demo' in yaml.safe_load(settings.read_text())['plugins']) == enabled
            assert (changes(before, shape()), plugin.enabled) == ({}, True)
        with pytest.raises(PluginChangeRefused):
            await plugin_svc.reload(plugin)

    async def test_setting_turns_it_off(self, plugin_svc, demo, shape):
        BaseWorld.set_config('main', 'plugins.live.enabled', False)
        before = shape()
        answer = await plugin_svc.switch(demo, False)
        assert 'plugins.live.enabled' in answer['reasons'][0]
        assert (demo.state, demo.enabled, changes(before, shape())) == ('needs_restart', True, {})
        assert await plugin_svc.switch(demo, True) == dict(saved=True, reasons=[])
        assert demo.state == 'on'
        with pytest.raises(PluginChangeRefused):
            await plugin_svc.reload(demo)


class TestSoftwareThatNobodyAtTheServerChose:
    """A start may install software. So no change makes Caldera start a plugin, now or next time, that did not promise to
    leave that and that the settings file did not name when Caldera started."""

    LINES = [live for size in range(len(Plugin.LIVE_ACTIONS) + 1) for live in itertools.combinations(Plugin.LIVE_ACTIONS, size)]

    @pytest.mark.parametrize('live_enabled', [True, False, None])
    @pytest.mark.parametrize('line, promised', [*(('live = %r' % (live,), 'on' in live) for live in LINES),
                                                ('', False), ("live = 'on'", False), ("live = ['on', 1]", False)])
    async def test_every_live_line(self, plugin_svc, add_plugin, start_server, shape, settings, line, promised, live_enabled):
        BaseWorld.set_config('main', 'plugins.live.enabled', live_enabled)
        files = dict(FILES, **{'hook.py': HOOK.replace("live = ('on', 'off', 'reload')", line)})
        plugin, saved, before = await add_plugin(on=False, **files), settings.read_text(), shape()
        if promised:
            await plugin_svc.switch(plugin, True)
            assert 'demo' in yaml.safe_load(settings.read_text())['plugins']
            return
        with pytest.raises(PluginChangeRefused) as e:
            await plugin_svc.switch(plugin, True)
        assert 'Someone at the server' in e.value.details['reasons'][0]
        assert (plugin.state, plugin.enabled_next_start, settings.read_text(), changes(before, shape())) == ('off', False, saved, {})
        # The same plugin when the settings file named it: a user may take back the choice "off", also after a failed start
        for steps in (0, 3):
            BaseWorld.set_config('main', 'demo.steps', steps)
            plugin = await start_server()
            plugin_svc._named_at_start = frozenset(BaseWorld.get_config('plugins'))
            assert plugin.enabled == (not steps)
            for enabled in (False, True):
                assert (await plugin_svc.switch(plugin, enabled))['saved']
                assert plugin.enabled_next_start == enabled
            if plugin.started:
                await plugin.get_hook('destroy')(BaseService.get_services())
                plugin.started = False


def by_ability(**kwargs):
    return Ability(ability_id='user', name='user', executors=kwargs.pop('executors', [Executor(name='sh', platform='linux')]), **kwargs)


def operation(name='op', steps=(), **kwargs):
    return Operation(name=name, adversary=Adversary(name='adv', atomic_ordering=list(steps)), agents=[], **kwargs)


def link(ability, **kwargs):
    return Link(command='', paw='paw', ability=ability, executor=next(ability.executors), **kwargs)


def stored_ability(ram):
    return next(a for a in ram['abilities'] if a.ability_id == ABILITY)


IN_USE = {
    'step of an operation': lambda ram: ram['operations'].append(operation(steps=[ABILITY])),
    'step written as an object': lambda ram: ram['operations'].append(operation(steps=[dict(ability_id=ABILITY, metadata={})])),
    'paused operation': lambda ram: ram['operations'].append(operation(steps=[ABILITY], state='paused')),
    'planner': lambda ram: ram['operations'].append(operation(planner=next(p for p in ram['planners'] if p.plugin == 'demo'))),
    'own planner with its code': lambda ram: ram['operations'].append(operation(planner=Planner(name='x', module='plugins.demo.app.parts'))),
    'obfuscator': lambda ram: ram['operations'].append(operation(obfuscator='demo')),
    'schedule': lambda ram: ram['schedules'].append(Schedule(schedule='0 0 * * *', task=operation(steps=[ABILITY]))),
    'parser of a step': lambda ram: (
        ram['abilities'].append(by_ability(executors=[Executor(name='sh', platform='linux', parsers=[Parser('plugins.demo.app.parts', [])])])),
        ram['operations'].append(operation(steps=['user']))),
    'requirement of a step': lambda ram: (
        ram['abilities'].append(by_ability(requirements=[Requirement('plugins.demo.app.parts', [])])),
        ram['operations'].append(operation(steps=['user']))),
    'waiting link of an operation': lambda ram: (
        ram['operations'].append(operation()), ram['operations'][-1].chain.append(link(stored_ability(ram)))),
    'waiting link of an agent': lambda ram: (
        ram['agents'].append(Agent(paw='paw')), ram['agents'][-1].links.append(link(stored_ability(ram)))),
}

NOT_IN_USE = {
    'finished operation': lambda ram: (
        ram['operations'].append(operation(steps=[ABILITY])), setattr(ram['operations'][-1], 'finish', 'now')),
    'other steps': lambda ram: ram['operations'].append(operation(steps=['mine', 'gone'])),
    'link that ended': lambda ram: (
        ram['operations'].append(operation()), ram['operations'][-1].chain.append(link(stored_ability(ram))),
        setattr(ram['operations'][-1].chain[0], 'finish', 'now')),
    'discarded link': lambda ram: (
        ram['operations'].append(operation()), ram['operations'][-1].chain.append(link(stored_ability(ram), status=-2))),
}


class TestInUse:
    @pytest.mark.parametrize('user', IN_USE)
    async def test_nothing_is_touched(self, plugin_svc, demo, shape, user):
        IN_USE[user](BaseService.get_service('data_svc').ram)
        before = shape()
        for change in (plugin_svc.switch(demo, False), plugin_svc.reload(demo)):
            with pytest.raises(PluginChangeRefused) as e:
                await change
            assert len(e.value.details['reasons']) == 1
            assert (changes(before, shape()), demo.state, demo.enabled_next_start) == ({}, 'on', True)

    @pytest.mark.parametrize('user', NOT_IN_USE)
    async def test_can_be_turned_off(self, plugin_svc, demo, user):
        NOT_IN_USE[user](BaseService.get_service('data_svc').ram)
        assert await plugin_svc.switch(demo, False) == dict(saved=True, reasons=[])

    @pytest.mark.parametrize('line', ['from plugins.demo.app.parts import DemoService', 'from plugins.demo.app import parts', 'import plugins.demo.app.parts as x'])
    async def test_other_plugin_that_imported_its_code(self, plugin_svc, demo, add_plugin, line):
        user = await add_plugin('user', **{'hook.py': line + "\ndescription = address = ''\nlive = ('on', 'off')\n\n\nasync def enable(services):\n    pass\n"})
        with pytest.raises(PluginChangeRefused) as e:
            await plugin_svc.switch(demo, False)
        assert e.value.details == dict(reasons=['plugin "user" uses code of it'])
        await plugin_svc.switch(user, False)
        assert await plugin_svc.switch(demo, False) == dict(saved=True, reasons=[])

    async def test_other_plugin_that_names_its_parser(self, plugin_svc, demo, add_plugin):
        user = await add_plugin('user', **{'hook.py': "description = address = ''\nlive = ('on', 'off')\n\n\nasync def enable(services):\n    pass\n"})
        parsers = [Parser('plugins.demo.app.parts', [])]
        BaseService.get_service('data_svc').ram['abilities'].append(by_ability(plugin=user.name, executors=[Executor(name='sh', platform='linux', parsers=parsers)]))
        with pytest.raises(PluginChangeRefused) as e:
            await plugin_svc.switch(demo, False)
        assert e.value.details == dict(reasons=['plugin "user": its abilities use code of it'])

    async def test_nothing_runs_between_the_check_and_the_removal(self, plugin_svc, demo, monkeypatch):
        """Else a new operation could start with an ability of the plugin after the check."""
        ran, during, check = [], [], plugin_svc._in_use

        async def tick():
            while True:
                ran.append(1)
                await asyncio.sleep(0)

        def in_use(plugin):
            during.append(len(ran))
            return check(plugin)
        swap = BaseService.get_service('app_svc').plugin_routes._index

        def index(apps):
            during.append(len(ran))
            return swap(apps)
        monkeypatch.setattr(plugin_svc, '_in_use', in_use)
        monkeypatch.setattr(BaseService.get_service('app_svc').plugin_routes, '_index', index)
        task = asyncio.create_task(tick())
        await asyncio.sleep(0.01)
        await plugin_svc.switch(demo, False)
        task.cancel()
        assert len(during) == 2 and during[0] == during[1] > 0

    @pytest.mark.parametrize('name, setting', [('magma', 'default'), ('demo', 'plugins.demo.app.parts')])
    async def test_must_stay_on(self, plugin_svc, demo, name, setting):
        BaseWorld.set_config('main', 'auth.login.handler.module', setting)
        demo.name = name
        for change in (plugin_svc.switch(demo, False), plugin_svc.reload(demo)):
            with pytest.raises(PluginChangeRefused, match='must stay on'):
                await change
        demo.name = 'demo'

    async def test_replaced_core_service(self, plugin_svc, demo):
        before = BaseService.get_service('learning_svc')
        BaseService._services['learning_svc'] = BaseService.get_service('demo_svc')
        try:
            with pytest.raises(PluginChangeRefused, match='in use') as e:
                await plugin_svc.switch(demo, False)
            assert 'learning_svc' in e.value.details['reasons'][0]
        finally:
            BaseService._services['learning_svc'] = before


STUBBORN = '''
    while not BaseWorld.get_config('demo.release'):
        try:
            await asyncio.sleep(0.01)
        except asyncio.CancelledError:
            pass
'''


class TestPluginsThatMisbehave:
    HOOK = 'import asyncio\nfrom app.utility.base_world import BaseWorld\nfrom app.utility.base_service import BaseService\n' + HOOK

    async def add(self, add_plugin, on=True, enable='', destroy=''):
        hook = self.HOOK.replace('parts.ENABLE, 1)\n', 'parts.ENABLE, 1)\n' + enable) + destroy  # its last function is destroy
        return await add_plugin(on=on, **dict(FILES, **{'hook.py': hook}))

    @pytest.mark.parametrize('enable, reason', [
        ('    exit(1)\n', 'it called exit(1)'),
        ('    await asyncio.Event().wait()\n', 'it did not end within'),
        ('    raise asyncio.CancelledError\n', 'it was cancelled'),
        ("    services['data_svc'] = object()\n", 'it replaces what is already there: data_svc'),
        ("    services.get('file_svc').packers['upx'] = object()\n", 'it replaces what is already there: upx'),
        ("    raise ValueError('[/red]')\n", '[/red]'),
    ])
    async def test_start_is_undone(self, plugin_svc, add_plugin, shape, monkeypatch, enable, reason):
        monkeypatch.setattr(PluginService, 'HOOK_LIMIT', 0.5)
        BaseService.get_service('file_svc').packers['upx'] = web
        plugin = await self.add(add_plugin, on=False, enable=enable)
        before, core = shape(), dict(BaseService.get_services())
        with pytest.raises(PluginChangeFailed) as e:
            await plugin_svc.switch(plugin, True)
        assert reason in e.value.details['reasons'][0] and len(e.value.details['reasons']) == 1
        assert (plugin.state, changes(before, shape()), held_code_of('demo')) == ('failed', {}, [])
        assert BaseService.get_services() == core and BaseService.get_service('file_svc').packers['upx'] is web

    async def test_objects_of_another_plugin_are_not_replaced(self, plugin_svc, add_plugin, shape):
        plugin = await add_plugin(on=False, **FILES)
        ram = BaseService.get_service('data_svc').ram
        ram['abilities'].append(Ability(ability_id=ABILITY, name='of another', plugin='other', executors=[Executor(name='sh', platform='linux')]))
        before = shape()
        with pytest.raises(PluginChangeFailed) as e:
            await plugin_svc.switch(plugin, True)
        assert 'ability "of another" belongs to plugin "other"' in e.value.details['reasons'][0]
        assert (plugin.state, [a.name for a in ram['abilities'] if a.ability_id == ABILITY]) == ('failed', ['of another'])
        assert set(changes(before, shape())) <= {'objects'}

    async def test_start_that_cannot_be_stopped(self, plugin_svc, add_plugin, monkeypatch):
        monkeypatch.setattr(PluginService, 'HOOK_LIMIT', 0.5)
        plugin = await self.add(add_plugin, on=False, enable=STUBBORN)
        with pytest.raises(PluginChangeFailed) as e:
            await plugin_svc.switch(plugin, True)
        assert e.value.details['reasons'][1:] == ['1 of its background tasks did not end']
        assert (plugin.state, plugin.live) == ('needs_restart', [])
        answer = await plugin_svc.switch(plugin, True)  # only the choice can still change
        assert (plugin.enabled, plugin.enabled_next_start, len(answer['reasons'])) == (False, True, 1)
        BaseWorld.set_config('main', 'demo.release', True)
        await asyncio.sleep(0.05)
        assert (plugin.enabled, plugin.state) == (False, 'needs_restart')  # also when its enable hook ends after all

    @pytest.mark.parametrize('destroy, reason', [
        ("    raise ValueError('no')\n", 'its destroy hook failed: ValueError: no'),
        ('    exit(1)\n', 'exit(1)'),
        ('    await asyncio.Event().wait()\n', 'it did not end within'),
        ('    asyncio.current_task().cancel()\n    await asyncio.sleep(1)\n', 'it was cancelled'),
        ("    from app.objects.secondclass.c_executor import Executor\n    Executor.HOOKS['demo'] = parts.page\n", 'core still holds its code in Executor.HOOKS'),
        ("    services.get('auth_svc').extra = [dict(x=parts.DemoService)]\n", 'core still holds its code in auth_svc.extra'),
        ("    services.get('app_svc').extra = type('X', (), dict(__module__='app.x'))()\n    services.get('app_svc').extra.y = {parts.page}\n",
         'core still holds its code in app_svc.extra.y'),
    ])
    async def test_what_stays_behind_is_named(self, api_v2_client, plugin_svc, add_plugin, settings, monkeypatch, destroy, reason):
        plugin = await self.add(add_plugin, destroy=destroy)
        monkeypatch.setattr(PluginService, 'HOOK_LIMIT', 0.5)
        try:
            answer = await plugin_svc.switch(plugin, False)
        finally:
            Executor.HOOKS.pop('demo', None)
        assert len(answer['reasons']) == 1 and reason in answer['reasons'][0]
        assert (plugin.state, plugin.enabled, plugin.live) == ('needs_restart', False, [])
        assert (await get(api_v2_client, '/plugin/demo/gui'))[0] == 404
        assert yaml.safe_load(settings.read_text())['plugins'] == ['other']
        with pytest.raises(PluginChangeRefused):
            await plugin_svc.reload(plugin)

    async def test_destroy_can_use_its_own_service(self, plugin_svc, add_plugin):
        plugin = await self.add(add_plugin, destroy="    services['demo_svc'].closed = services['app_svc'].application\n")
        service, application = BaseService.get_service('demo_svc'), BaseService.get_service('app_svc').plugin_routes.application('demo')
        assert await plugin_svc.switch(plugin, False) == dict(saved=True, reasons=[])
        assert service.closed is application and BaseService.get_service('demo_svc') is None

    async def test_core_task_in_its_code_may_end(self, plugin_svc, demo):
        parts, ended = sys.modules['plugins.demo.app.parts'], []

        async def download():
            await parts.work()

        async def core():
            try:
                await download()
            finally:
                ended.append(True)
        task = asyncio.create_task(core())
        await asyncio.sleep(0)
        assert await plugin_svc.switch(demo, False) == dict(saved=True, reasons=[])
        assert ended and task.cancelled()

    async def test_unexpected_error_is_not_called_a_success(self, plugin_svc, demo, monkeypatch):
        monkeypatch.setattr(BaseService.get_service('app_svc'), 'use_plugin_templates', None)
        with pytest.raises(PluginChangeFailed) as e:
            await plugin_svc.switch(demo, False)
        assert 'stopped half-way' in e.value.details['reasons'][0]
        assert (demo.state, demo.live, demo.changing) == ('needs_restart', [], False)


class TestReload:
    async def test_runs_the_code_on_disk(self, api_v2_client, plugin_svc, demo, tmp_path):
        edit(tmp_path / 'plugins/demo', 'app/parts.py', 'VERSION = 1', 'VERSION = 2')
        await plugin_svc.reload(demo)
        assert await get(api_v2_client, '/plugin/demo/gui') == (200, 'version 2')
        await plugin_svc.switch(demo, False)
        edit(tmp_path / 'plugins/demo', 'app/parts.py', 'VERSION = 2', 'VERSION = 3')
        await plugin_svc.switch(demo, True)
        assert await get(api_v2_client, '/plugin/demo/gui') == (200, 'version 3')

    @pytest.mark.parametrize('old, new', [('def page', 'dfe page'), ('VERSION = 1', '\0')])
    async def test_file_that_is_no_python_is_refused(self, api_v2_client, plugin_svc, demo, tmp_path, shape, old, new):
        before, module = shape(), sys.modules['plugins.demo.app.parts']
        edit(tmp_path / 'plugins/demo', 'app/parts.py', old, new)
        with pytest.raises(PluginChangeRefused) as e:
            await plugin_svc.reload(demo)
        assert 'plugins/demo/app/parts.py' in e.value.details['reasons'][0]
        assert (changes(before, shape()), sys.modules['plugins.demo.app.parts'], demo.state) == ({}, module, 'on')

    @pytest.mark.parametrize('old, new, reason', [
        ('import types\n', 'import typos\n', "No module named 'typos'"),
        ('VERSION = 1', 'VERSION = 1 / 0', 'division by zero'),
        ('async def do_nothing(services):\n    pass', 'async def do_nothing(services):\n    raise ValueError("late")', 'late'),
    ])
    async def test_new_code_that_does_not_start_is_undone(self, api_v2_client, plugin_svc, demo, tmp_path, shape, settings, old, new, reason):
        before, module, saved = shape(), sys.modules['plugins.demo.app.parts'], settings.read_text()
        edit(tmp_path / 'plugins/demo', 'app/parts.py', old, new)
        with pytest.raises(PluginChangeFailed, match='old code runs again') as e:
            await plugin_svc.reload(demo)
        assert reason in e.value.details['reasons'][0]
        assert (changes(before, shape()), settings.read_text(), demo.state) == ({}, saved, 'on')
        assert await get(api_v2_client, '/plugin/demo/gui') == (200, 'version 1')
        import plugins.demo.app.parts as parts  # also looks at the attributes of the packages
        assert parts is module

    async def test_neither_code_starts(self, plugin_svc, demo, tmp_path):
        BaseWorld.set_config('main', 'demo.steps', 3)
        with pytest.raises(PluginChangeFailed) as e:
            await plugin_svc.reload(demo)
        assert len(e.value.details['reasons']) == 2
        assert (demo.state, demo.enabled, demo.live) == ('needs_restart', False, [])

    @pytest.mark.parametrize('place', ['ram', 'knowledge', 'deep in an object'])
    async def test_refused_when_the_saved_state_holds_its_code(self, plugin_svc, demo, shape, monkeypatch, place):
        parts, ram = sys.modules['plugins.demo.app.parts'], BaseService.get_service('data_svc').ram
        if place == 'ram':
            ram['abilities'][0].extra = parts.DemoEncoder('x', '')
        elif place == 'knowledge':
            fact = Fact(trait='a', value='b')
            fact.extra = parts.on_event
            monkeypatch.setattr(BaseService.get_service('event_svc'), 'fire_event', AsyncMock())  # it needs a port
            await BaseService.get_service('knowledge_svc').add_fact(fact)
        else:
            ram['sources'][0].facts[0].extra = [dict(x=(parts.on_event,))]
        before = shape()
        with pytest.raises(PluginChangeRefused) as e:
            await plugin_svc.reload(demo)
        assert 'saved state holds its' in e.value.details['reasons'][0]
        assert changes(before, shape()) == {}

    async def test_refused_when_it_is_off(self, plugin_svc, demo):
        await plugin_svc.switch(demo, False)
        with pytest.raises(PluginChangeRefused):
            await plugin_svc.reload(demo)
        assert demo.state == 'off'


class TestOneAtATime:
    async def test_second_change_is_refused(self, plugin_svc, demo, add_plugin):
        other = await add_plugin('other', on=False, **{'hook.py': HOOK.replace('plugins.demo', 'plugins.other'), 'app/parts.py': PARTS})
        first = asyncio.create_task(plugin_svc.switch(demo, False))
        await asyncio.sleep(0)
        for change in (plugin_svc.switch(other, True), plugin_svc.reload(demo)):
            with pytest.raises(PluginChangeRefused) as e:
                await change
            assert e.value.details == dict(plugin='demo')
        assert await first == dict(saved=True, reasons=[])

    async def test_plugin_that_is_still_starting(self, plugin_svc, demo):
        demo.changing = True
        with pytest.raises(PluginChangeRefused, match='still starting'):
            await plugin_svc.switch(demo, False)

    async def test_caller_that_goes_away_does_not_stop_the_change(self, plugin_svc, demo, settings):
        change = asyncio.create_task(plugin_svc.switch(demo, False))
        await asyncio.sleep(0)
        change.cancel()
        with pytest.raises(asyncio.CancelledError):
            await change
        for _ in range(200):
            if not demo.changing:
                break
            await asyncio.sleep(0.01)
        assert (demo.state, yaml.safe_load(settings.read_text())['plugins']) == ('off', ['other'])

    async def test_shutdown_waits_a_moment_then_goes_on(self, plugin_svc, demo, monkeypatch):
        monkeypatch.setattr(PluginService, 'SHUTDOWN_WAIT', 5)
        change = asyncio.create_task(plugin_svc.switch(demo, False))
        await asyncio.sleep(0)
        await plugin_svc.close()
        assert demo.state == 'off'
        await change
        with pytest.raises(PluginChangeRefused, match='shutting down'):
            await plugin_svc.switch(demo, True)

    async def test_shutdown_does_not_wait_for_ever(self, plugin_svc, demo):
        await plugin_svc._lock.acquire()
        await asyncio.wait_for(plugin_svc.close(), 2)


class TestSaving:
    async def test_only_the_list_changes(self, plugin_svc, demo, settings):
        assert yaml.safe_load(settings.read_text()) == dict(host='127.0.0.1', plugins=['other', 'demo'], users=dict(red=dict(red='secret')))
        assert settings.stat().st_mode & 0o777 == 0o640
        assert [f for f in os.listdir(settings.parent) if 'settings' in f] == ['settings.yml']

    async def test_settings_file_that_is_a_link_stays_one(self, plugin_svc, demo, settings):
        settings.rename(settings.parent / 'real.yml')
        settings.symlink_to('real.yml')
        await plugin_svc.switch(demo, False)
        assert settings.is_symlink() and yaml.safe_load(settings.read_text())['plugins'] == ['other']

    async def test_change_stays_when_it_cannot_be_written(self, plugin_svc, demo, settings, monkeypatch):
        before = settings.read_text()

        def refuse(*args):
            raise PermissionError('read-only')
        with monkeypatch.context() as m:
            m.setattr(os, 'replace', refuse)
            assert await plugin_svc.switch(demo, False) == dict(saved=False, reasons=[])
        assert (demo.state, settings.read_text(), BaseWorld.get_config('plugins')) == ('off', before, ['other'])
        assert [f for f in os.listdir(settings.parent) if 'settings' in f] == ['settings.yml']
        assert await plugin_svc.switch(demo, False) == dict(saved=True, reasons=[])  # asked again, tried again
        assert yaml.safe_load(settings.read_text())['plugins'] == ['other']

    async def test_settings_file_of_an_older_version(self, plugin_svc, demo, settings):
        BaseWorld._app_configuration['main'].pop('plugins.live.enabled')
        assert demo.live == ['on', 'off', 'reload']
        await plugin_svc.switch(demo, False)
        assert 'plugins.live.enabled' not in yaml.safe_load(settings.read_text())
