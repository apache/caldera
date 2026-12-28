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

import ast
import asyncio
import contextlib
import copy
import errno
import functools
import gc
import glob
import importlib
import importlib.util
import inspect
import itertools
import json
import os
import pickle
import re
import socket
import stat
import sys
import types
import weakref
from unittest.mock import AsyncMock

import marshmallow as ma
import pytest
import websockets
import yaml
from aiohttp import web

from app.objects.c_ability import Ability
from app.objects.c_adversary import Adversary
from app.objects.c_agent import Agent
from app.objects.c_objective import Objective
from app.objects.c_operation import Operation
from app.objects.c_planner import Planner
from app.objects.c_plugin import Plugin
from app.objects.c_schedule import Schedule
from app.objects.c_source import Adjustment, Source
from app.objects.interfaces.i_object import FirstClassObjectInterface
from app.objects.secondclass.c_executor import Executor
from app.objects.secondclass.c_fact import Fact
from app.objects.secondclass.c_link import Link
from app.objects.secondclass.c_parser import Parser
from app.objects.secondclass.c_relationship import Relationship
from app.objects.secondclass.c_requirement import Requirement
from app.objects.secondclass.c_rule import Rule
from app.service.auth_svc import HEADER_API_KEY
from app.service.data_svc import DATA_FILE_GLOBS, DataService
from app.service.plugin_svc import PluginChangeFailed, PluginChangeRefused, PluginService, plugin_of
from app.utility.base_object import BaseObject
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld
from app.utility.rule_set import RuleAction
from tests.stopped_clock import TOO_LONG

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
        return 'built', 'built'


class DemoEncoder(DataEncoder):
    encode = decode = lambda self, data, **_: data


async def page(request):
    return web.Response(text='version %d' % VERSION)


async def payload(*args):
    return 'built', 'built'


class Packer:
    def __init__(self, file_svc):
        pass

    async def pack(self, path, contents):
        return path, contents + b' packed'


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
    await services.get('file_svc').add_special_payload('.demo', payload)


async def add_packer(services):
    services.get('file_svc').packers['demo'] = types.SimpleNamespace(Packer=Packer, __module__=__name__)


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
    # The function that gives a payload can also be one of core, where nothing in it tells that the plugin has added it
    'data/payloads/demo.yml': 'standard_payloads: {demo.txt: {id: b0000000-0000-4000-8000-000000000001}, mine: {id: b0000000-0000-4000-8000-000000000003}}\n'
                              'special_payloads:\n'
                              '  demo.sh: {id: b0000000-0000-4000-8000-000000000002, service: demo_svc, function: payload}\n'
                              '  core.sh: {id: b0000000-0000-4000-8000-000000000005, service: file_svc, function: find_file_path}\n'
                              'extensions: {.demo: plugins.demo.app.parts.payload, .core: app.service.file_svc.FileSvc}\n',
    'data/payloads/demo.txt': 'text',
    'payloads/built': 'program',
    'payloads/deep/secret.exe.xored': 'program',
}
PAYLOAD_SETTINGS = yaml.safe_load(FILES['data/payloads/demo.yml'])
WITHOUT_PARTS = "description = address = ''\nlive = ('on', 'off')\n\n\nasync def enable(services):\n    pass\n"  # hook.py of another plugin


ROOT = os.path.dirname(os.path.dirname(os.path.dirname(inspect.getfile(Plugin))))


def lines_on_disk():
    """The `live` line of every plugin in the plugins folder that has one. The files are read, not run."""
    found = {}
    for hook in sorted(glob.glob(os.path.join(ROOT, 'plugins/*/hook.py'))):
        with open(hook, encoding='utf-8') as source:
            for node in ast.parse(source.read()).body:
                if isinstance(node, ast.Assign) and [getattr(target, 'id', None) for target in node.targets] == ['live']:
                    found[os.path.basename(os.path.dirname(hook))] = ast.literal_eval(node.value)
    return found


def needed_by(name):
    """What the plugin asks to be installed."""
    path = os.path.join(ROOT, 'plugins', name, 'requirements.txt')
    if not os.path.exists(path):
        return ''
    with open(path, encoding='utf-8') as file:
        return file.read()


ON_DISK = lines_on_disk()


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


def code_of(name):
    """Weak references to every class and function that the loaded files of a plugin define, by name."""
    return {'%s.%s' % (module.__name__, key): weakref.ref(thing) for module in list(sys.modules.values()) for key, thing in list(vars(module).items())
            if module.__name__.startswith('plugins.%s.' % name) and (inspect.isclass(thing) or inspect.isfunction(thing))
            and thing.__module__ == module.__name__}


def open_ports():
    """The addresses of the TCP ports that this process listens on, no matter who opened them."""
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
    return found


def serves_a_client(task, ports):
    """Whether a server at one of these port numbers started the task for a connection, and no code of a plugin is in it.

    Such a task comes and goes with its client. That may be another program, such as a second Caldera on this computer that sends its events."""
    frames = PluginService._frames_of(task)
    if not frames or any(plugin_of(frame.f_globals.get('__name__')) for frame in frames):
        return False
    held = list(frames[0].f_locals.values())
    held += [getattr(value, 'writer', None) for value in held]  # a stream of the ftp contact holds one
    connections = [value.transport for value in held if isinstance(value, (asyncio.BaseProtocol, asyncio.StreamWriter)) and hasattr(value, 'transport')]
    addresses = [value.get_extra_info('sockname') for value in held + connections if isinstance(value, asyncio.BaseTransport)]
    addresses += [value.getsockname() for value in held if isinstance(value, socket.socket) and value.fileno() != -1]
    if not addresses:
        return None in connections  # the client has gone, and the task is about to end
    return any(isinstance(address, tuple) and address[1] in ports for address in addresses)


@pytest.fixture
async def app_svc(api_v2_client, plugin_on_disk, monkeypatch):
    app_svc, services = BaseService.get_service('app_svc'), dict(BaseService.get_services())
    app_svc.plugin_routes.drain_timeout = 0.1
    await asyncio.sleep(0.01)  # core's contacts start
    tunnels = [task for task in asyncio.all_tasks() if task.get_coro().__qualname__ == 'Tunnel.start']
    if tunnels:
        await asyncio.wait(tunnels, timeout=30)  # making its key can take a second, and then its port opens in the middle of a test
    app_svc.application.router.freeze()  # as in the running server
    monkeypatch.setattr(app_svc, 'ports_of_core', {address[1] for address in open_ports()}, raising=False)
    for section, values in list(BaseWorld._app_configuration.items()):
        monkeypatch.setitem(BaseWorld._app_configuration, section, copy.deepcopy(values))
    monkeypatch.setattr(app_svc, 'sections_of_core', tuple(BaseWorld._app_configuration), raising=False)
    assert {'main', 'agents', 'payloads'} <= set(app_svc.sections_of_core)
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
    for limit, seconds in dict(GRACE=0.1, SHUTDOWN_WAIT=0.1).items():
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
            settings={(section, name): sorted(map(str, value)) if isinstance(value, list) else copy.deepcopy(value)
                      for section in app_svc.sections_of_core for name, value in BaseWorld.get_config(name=section).items()
                      if name != 'plugins' and not name.startswith('demo.')},  # what a test changes itself
            ports=len(open_ports()),
            tasks=sorted(t.get_coro().__qualname__ for t in asyncio.all_tasks() if not serves_a_client(t, app_svc.ports_of_core)),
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


RED, BLUE = ({HEADER_API_KEY: key, 'Content-Type': 'application/json'} for key in ('ADMIN123', 'BLUEADMIN123'))  # of conf/default.yml


TURN_ON = '{"enabled": true}'


def addresses(change):
    routes = [(route.method, route.resource.canonical) for route in BaseService.get_service('app_svc').application.router.routes()
              if re.search('/plugins(/|$)', route.resource.canonical) and route.method not in ('HEAD', 'OPTIONS')]
    return [(method, path) for method, path in routes if (method != 'GET') == change]


def change_addresses():
    """Every address that changes a plugin, as the server has it, with each body that it accepts."""
    found = [(method, path, body) for method, path in addresses(change=True)
             for body in (['{}'] if path.endswith('/reload') else [TURN_ON, '{"enabled": false}'])]
    assert len(found) >= 3
    return found


def read_addresses(names):
    found = [(method, path.replace('{name}', name), None) for method, path in addresses(change=False)
             for name in (names if '{name}' in path else [''])]
    assert len(found) >= 2
    return found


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


@pytest.fixture
def own_payloads(app_svc):
    """A user has payload settings of his own with the names that the plugin uses."""
    for section, entries in PAYLOAD_SETTINGS.items():
        config = BaseWorld.get_config(name='payloads')
        config[section] = {**(config[section] or {}), **{name: 'of a user' for name in entries}}


def demo_parts():
    return sys.modules['plugins.demo.app.parts']


class TestShape:
    """`shape` leaves out the tasks that only serve a client of core, and finds each task that a plugin leaves behind."""

    STAYS = '''
import asyncio
import websockets

tag, servers, tasks = 'stays', [], []


async def permits(request):
    return True


async def run(connection, *args):
    await connection.wait_closed()


async def leave_own_code():
    tasks.append(asyncio.create_task(work()))


async def leave_code_of_a_library():
    tasks.append(asyncio.create_task(asyncio.Event().wait()))


async def leave_a_connection():
    servers.append(await websockets.serve(run, '127.0.0.1', 0))
    return servers[0].sockets[0].getsockname()


async def work():
    await asyncio.Event().wait()
'''

    @pytest.fixture
    async def new_tasks(self, shape):
        """A function that returns the names of the tasks that shape() has found since the test began, at any moment until `there(names)` is true."""
        before = shape()['tasks']

        async def look(there):
            found = set()
            for _ in range(500):
                found.update({*shape()['tasks']} - {*before, asyncio.current_task().get_coro().__qualname__})
                if there(found):
                    return found
                await asyncio.sleep(0.01)
            raise AssertionError('it did not come')
        return look

    async def test_clients_at_each_port_of_core(self, app_svc, new_tasks):
        """They connect, wait and go. None of them is one of the server's own tasks."""
        ports, before = app_svc.ports_of_core, asyncio.all_tasks()
        assert len(ports) >= 3  # at least the pages, and the contacts tcp and websocket
        clients = [socket.create_connection(('127.0.0.1', port)) for port in ports]
        assert await new_tasks(lambda _: len(asyncio.all_tasks() - before) >= len(ports)) == set()
        serving = asyncio.all_tasks() - before
        for client in clients:
            client.close()
        assert await new_tasks(lambda _: all(task.done() for task in serving)) == set()

    @pytest.mark.parametrize('of_plugin', [False, True])
    async def test_open_websocket(self, app_svc, plugin_on_disk, new_tasks, of_plugin):
        """The task that serves it counts only while code of a plugin runs in it."""
        plugin_on_disk('demo', **{'app/stays.py': self.STAYS})
        stays, served = importlib.import_module('plugins.demo.app.stays'), []

        async def run(connection, *args):
            served.append(connection)
            await (stays.run(connection) if of_plugin else connection.wait_closed())

        handler = next(c for c in app_svc.get_service('contact_svc').contacts if c.name == 'websocket').handler
        handler.handles.append(types.SimpleNamespace(tag=stays.tag, permits=stays.permits, run=run))
        async with websockets.connect('ws://%s/stays' % BaseWorld.get_config('app.contact.websocket'), proxy=None, ping_interval=None):
            await new_tasks(lambda _: served)
            assert await new_tasks(lambda _: True) == ({'serve.<locals>.protocol_handler'} if of_plugin else set())

    @pytest.mark.parametrize('way', ['leave_own_code', 'leave_code_of_a_library', 'leave_a_connection'])
    async def test_task_that_a_plugin_leaves(self, plugin_on_disk, new_tasks, way):
        """Also when no code of the plugin is in it, or when it serves a client at a port that the plugin opened."""
        plugin_on_disk('demo', **{'app/stays.py': self.STAYS})
        stays, before = importlib.import_module('plugins.demo.app.stays'), asyncio.all_tasks()
        address = await getattr(stays, way)()
        with contextlib.closing(socket.create_connection(address)) if address else contextlib.nullcontext():
            assert await new_tasks(lambda names: names)
        for server in stays.servers:
            server.close()
            await server.wait_closed()  # else its port is still there in a later test
        for task in asyncio.all_tasks() - before:
            task.cancel()


class TestOnOffReload:
    async def test_everything_leaves_and_comes_back(self, api_v2_client, plugin_svc, add_plugin, shape, settings, outside, own_payloads):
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

    async def test_start_that_fails_at_any_point_leaves_nothing(self, api_v2_client, plugin_svc, add_plugin, shape, settings, own_payloads):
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

    async def test_what_it_adds_at_the_last_moment(self, api_v2_client, plugin_svc, add_plugin, shape):
        """Whatever a task, a request or its destroy hook still adds while the plugin is turned off is gone after that, or
        the answer says that something is left behind."""
        last = '''
LAST = []


async def add_last(services):
    for step in LAST:
        await step(services)


async def wait_and_add(services):
    try:
        await asyncio.Event().wait()
    finally:
        await add_last(services)


async def add_waiting_task(services):
    TASKS.append(asyncio.get_running_loop().create_task(wait_and_add(services)))


async def add_waiting_page(services):
    async def wait(request):
        await wait_and_add(services)
    services.get('app_svc').application.router.add_route('GET', '/plugin/demo/wait', wait)


'''
        files = dict(FILES, **{'app/parts.py': PARTS.replace('ENABLE = [', last + 'ENABLE = [add_waiting_task, add_waiting_page, ')})
        files['hook.py'] = HOOK + "    if parts.BaseWorld.get_config('demo.last') == 'destroy':\n        await parts.add_last(services)\n"
        demo = await add_plugin(on=False, **files)
        off, clean, left = shape(), set(), set()
        steps = [step.__name__ for step in (*demo_parts().ENABLE, *demo_parts().EXPAND)]
        for moment, name in itertools.product(('task', 'request', 'destroy'), steps):
            if demo.leftovers:  # as after a restart
                demo_parts().LAST.clear()
                plugin_svc._remove_services(demo)
                assert await plugin_svc._end_tasks(demo) == 0
                demo.leftovers = ()
            if name in ('add_port', 'add_service'):  # only the plugin can close its port, and a second service hides the first one's
                continue
            BaseWorld.set_config('main', 'demo.last', moment)
            await plugin_svc.switch(demo, True)
            parts, request = demo_parts(), None
            if moment != 'task':  # only one of them adds it
                for task in parts.TASKS:
                    task.cancel()
                await asyncio.gather(*parts.TASKS, return_exceptions=True)
            if moment == 'request':
                request = asyncio.create_task(api_v2_client.get('/plugin/demo/wait'))
                while not any(BaseService.get_service('app_svc').plugin_routes._requests.values()):
                    await asyncio.sleep(0.01)
            parts.LAST[:] = [getattr(parts, name)]
            answer = await plugin_svc.switch(demo, False)
            if request:
                await asyncio.gather(request, return_exceptions=True)
            different = changes(off, shape())
            assert not different or answer['reasons'], (moment, name, different)
            (left if answer['reasons'] else clean).add((moment, name))
        assert len(clean) >= 30, left

    async def test_objects_that_the_saved_state_brought_back(self, plugin_svc, demo, shape):
        """A plugin starts with what its files say, not with what an earlier start has left in the store."""
        on, services = shape(), BaseService.get_services()
        ram = BaseService.get_service('data_svc').ram
        old = {kind: [copy.copy(obj) for obj in objects if getattr(obj, 'plugin', None) == 'demo'] for kind, objects in core_objects().items()}
        service = services['demo_svc']
        await plugin_svc.switch(demo, False)
        tried = 0
        for kind, objects in old.items():
            for obj in objects:
                obj.name = 'of an earlier start'
                ram[kind].append(obj)
                tried += 1
        assert tried >= 5
        services['old_demo_svc'] = service
        await plugin_svc.switch(demo, True)
        assert changes(on, shape()) == {}
        assert not [obj for objects in core_objects().values() for obj in objects if getattr(obj, 'name', '') == 'of an earlier start']

    async def test_code_in_the_saved_state_is_not_read_again(self, plugin_svc, demo, tmp_path):
        """Else the saved state would hold classes that no longer exist, and nothing could be saved any more."""
        ram, parts = BaseService.get_service('data_svc').ram, demo_parts()
        ram['sources'][0].extra = parts.DemoEncoder('x', '')
        await plugin_svc.switch(demo, False)
        edit(tmp_path / 'plugins/demo', 'app/parts.py', 'VERSION = 1', 'VERSION = 2')
        assert await plugin_svc.switch(demo, True) == dict(saved=True, reasons=[])
        assert demo_parts() is parts
        assert type(pickle.loads(pickle.dumps(ram['sources']))[0].extra) is parts.DemoEncoder

    async def test_another_thread_that_imports_meanwhile(self, plugin_svc, demo, monkeypatch, shape):
        """Python stops a walk over its table of modules when a module is added meanwhile. This name adds one whenever it is looked at."""
        added = []

        def add():
            added.append('imported_meanwhile_%d' % len(added))
            monkeypatch.setitem(sys.modules, added[-1], types.ModuleType(added[-1]))

        class Name(str):
            def __eq__(self, other):
                add()
                return str.__eq__(self, other)

            __hash__ = str.__hash__

            def startswith(self, *args):
                add()
                return str.startswith(self, *args)

            def split(self, *args):
                add()
                return str.split(self, *args)
        on = shape()
        monkeypatch.setitem(sys.modules, Name('looked_at'), types.ModuleType('looked_at'))
        assert await plugin_svc.reload(demo) == dict(saved=True, reasons=[])
        assert (demo.state, changes(on, shape())) == ('on', {})
        BaseWorld.set_config('main', 'demo.steps', 3)
        with pytest.raises(PluginChangeFailed) as e:
            await plugin_svc.reload(demo)  # also puts the old modules back
        assert set(e.value.details['reasons']) == {'ValueError: stopped after add_task'}
        assert len(added) >= 5

    async def test_own_copy_and_unsaved_facts_stay(self, plugin_svc, demo):
        ram = BaseService.get_service('data_svc').ram
        mine = next(a for a in ram['abilities'] if a.ability_id == ABILITY)
        mine.plugin, mine.name = '', 'My own copy'
        await plugin_svc.switch(demo, False)
        await plugin_svc.switch(demo, True)
        assert [a.name for a in ram['abilities'] if a.ability_id == ABILITY] == ['My own copy']
        assert [f.value for s in ram['sources'] if s.id == 'mine' for f in s.facts] == ['memory']

    async def test_files_that_were_read_twice(self, plugin_svc, add_plugin, shape):
        data_svc, demo = BaseService.get_service('data_svc'), await add_plugin(on=False, **FILES)
        await data_svc.reload_data()  # those of core
        off = shape()
        await plugin_svc.switch(demo, True)
        await data_svc.reload_data([demo])
        await plugin_svc.switch(demo, False)
        assert changes(off, shape()) == {}

    async def test_payload_function_that_somebody_else_has_replaced_stays(self, plugin_svc, demo):
        """A step that asks for the payload does not need the plugin any more."""
        functions, ram = BaseService.get_service('file_svc').special_payloads, BaseService.get_service('data_svc').ram
        functions['core.sh'] = replacement = functools.partial(print)
        ram['abilities'].append(by_ability(executors=[Executor(name='sh', platform='linux', payloads=['core.sh'])]))
        ram['operations'].append(operation(steps=['user']))
        await plugin_svc.switch(demo, False)
        assert functions == {'core.sh': replacement}

    async def test_what_is_already_so_changes_nothing(self, plugin_svc, demo, shape, settings):
        before, others = shape(), (sys.modules['plugins.demo.app.parts'], settings.stat().st_mtime_ns)
        assert await plugin_svc.switch(demo, True) == dict(saved=True, reasons=[])
        assert changes(before, shape()) == {}
        assert others == (sys.modules['plugins.demo.app.parts'], settings.stat().st_mtime_ns)

    def test_every_plugin_on_disk_is_checked(self):
        """The other test runs for each `live` line that the plugins folder holds, also when the plugin cannot be loaded."""
        if not glob.glob(os.path.join(ROOT, 'plugins/*/hook.py')):
            pytest.skip('the plugins folder is empty')
        assert len(ON_DISK) >= 7, ON_DISK

    @pytest.mark.parametrize('name', ON_DISK)
    async def test_plugins_on_disk_keep_their_word(self, request, plugin_svc, shape, monkeypatch, outside, name):
        """Every shipped plugin that says it can change while the server runs: off, on, reload, and the state can be saved.
        None of that runs a program or leaves this machine."""
        monkeypatch.chdir(request.config.rootpath)
        data_svc, plugin = BaseService.get_service('data_svc'), Plugin(name=name)
        await data_svc._load_data_encoders([])
        try:
            importlib.import_module('plugins.%s.hook' % name)
        except ModuleNotFoundError as e:
            if e.name and re.search(r'^%s\b' % re.escape(e.name.split('.')[0]), needed_by(name), re.IGNORECASE | re.MULTILINE):
                pytest.skip('the plugin %s needs %s, which is not installed' % (name, e.name))
            raise
        assert plugin.load_plugin() and plugin.live == [a for a in Plugin.LIVE_ACTIONS if a in ON_DISK[name]]
        await data_svc.store(plugin)
        before = shape()
        await plugin_svc.switch(plugin, True)
        await asyncio.sleep(0.5)  # its own tasks may do that a moment later
        assert outside == []
        on = shape()
        assert on['routes']
        for _ in range(2):
            assert await plugin_svc.switch(plugin, False) == dict(saved=True, reasons=[])
            assert changes(before, shape()) == {}
            assert held_code_of(name) == []
            await plugin_svc.switch(plugin, True)
            assert changes(on, shape()) == {}
        if 'reload' in plugin.live:
            old = code_of(name)
            assert await plugin_svc.reload(plugin) == dict(saved=True, reasons=[])
            assert changes(on, shape()) == {}
            gc.collect()
            assert old and [part for part, thing in old.items() if thing() is not None] == []
        pickle.loads(pickle.dumps({k: v for k, v in data_svc.ram.items() if k not in data_svc.NOT_SAVED}))
        await plugin_svc.switch(plugin, False)
        assert outside == []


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
        # A running Caldera writes its own list over the file when it stops, so the order matters
        assert re.search('Someone at the server .*stop Caldera.* add it .*settings file.* start Caldera$', e.value.details['reasons'][0])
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


class TestPromiseThatIsGone:
    """The code of a plugin may run when a web page asks for it only while its file on disk still promises that this is
    harmless. The old code in memory cannot promise it for new code."""

    PROMISE = "live = ('on', 'off', 'reload')"
    # Nothing of the new code runs, not even what stands outside of its functions
    PLAIN = {
        **{'live = %r' % (live,): 'live = %r' % (live,) for live in TestSoftwareThatNobodyAtTheServerChose.LINES if 'on' not in live},
        'no line': '', 'a text': "live = 'on'", 'nothing': 'live = None', 'worked out': "live = tuple(['on', 'off', 'reload'])",
        'taken back': PROMISE + '\ndel live', 'changed on a condition': PROMISE + '\nif name:\n    live = ()',
        'changed by a loop': PROMISE + '\nfor live in [()]:\n    pass', 'in a function': 'def f():\n    ' + PROMISE,
        'in a text': "'''\n%s\n'''" % PROMISE, 'in a comment': '# ' + PROMISE, 'not in the outer level': 'if name:\n    ' + PROMISE,
        'no value at all': 'live = {[]: 1}', 'no value inside': 'live = {[]}',
        'broken file': PROMISE + '\nlive = (', 'no file': None,
    }
    # Only running it shows it, so its functions stay unused
    HIDDEN = {
        'hidden': PROMISE + "\nglobals().pop('live')", 'changed out of sight': PROMISE + "\nglobals().update({'live': ('off',)})",
        'no address either': PROMISE + "\nglobals().pop('live')\ndel address",
    }
    RUNS = "open('ran', 'a').write('%s ')\n"
    STATES = ('on', 'off', 'off, and the settings file named it', 'failed when Caldera started', 'failed', 'changes are turned off',
              'old code without reload', 'saved state holds its code')

    def new_code(self, line):
        hook = HOOK.replace(self.PROMISE, line)
        for name in ('enable', 'expansion', 'destroy'):
            hook = hook.replace('async def %s(services):\n' % name, 'async def %s(services):\n    %s' % (name, self.RUNS % name))
        return self.RUNS % 'import' + hook

    async def bring(self, state, plugin_svc, add_plugin, start_server):
        ram = BaseService.get_service('data_svc').ram
        ram['plugins'].clear()
        for name in [name for name in list(sys.modules) if name.startswith('plugins.demo')]:
            del sys.modules[name]
        plugin_svc._named_at_start = frozenset(['other'])
        for prop, value in {'plugins': ['other'], 'plugins.live.enabled': True, 'demo.steps': 0}.items():
            BaseWorld.set_config('main', prop, value)
        files = dict(FILES)
        if state == 'old code without reload':
            files['hook.py'] = HOOK.replace(self.PROMISE, "live = ('on', 'off')")
        if state == 'failed when Caldera started':
            BaseWorld.set_config('main', 'demo.steps', 3)
            demo = await start_server(**files)
        else:
            demo = await add_plugin(on=state in ('on', 'saved state holds its code'), **files)
        if state == 'off, and the settings file named it':
            plugin_svc._named_at_start = frozenset(['demo'])
        elif state == 'changes are turned off':
            BaseWorld.set_config('main', 'plugins.live.enabled', False)
        elif state == 'saved state holds its code':
            ram['sources'][0].extra = sys.modules['plugins.demo.app.parts'].on_event
            await plugin_svc.switch(demo, False)
        elif state == 'failed':
            BaseWorld.set_config('main', 'demo.steps', 3)
            with pytest.raises(PluginChangeFailed):
                await plugin_svc.switch(demo, True)
        BaseWorld.set_config('main', 'demo.steps', 0)
        return demo

    @pytest.mark.parametrize('state', STATES)
    async def test_no_change_runs_the_new_code(self, api_v2_client, plugin_svc, add_plugin, start_server, settings, tmp_path, state):
        hook, ran, answers = tmp_path / 'plugins/demo/hook.py', tmp_path / 'ran', set()
        addresses = change_addresses()
        for what, line in {**self.PLAIN, **self.HIDDEN}.items():
            demo = await self.bring(state, plugin_svc, add_plugin, start_server)
            was_on, chosen = demo.enabled, demo.enabled_next_start or 'demo' in plugin_svc._named_at_start
            hook.unlink()
            if line is not None:
                hook.write_text(self.new_code(line))
            for method, path, body in (*reversed(addresses), *addresses):
                async with api_v2_client.request(method, path.replace('{name}', 'demo'), data=body, headers=RED) as resp:
                    # What the file does not promise is refused before anything is touched
                    assert resp.status in ((200, 409, 500) if what in self.HIDDEN else (200, 409)), (what, path, body)
                    answers.add(resp.status)
                assert (ran.read_text() if ran.exists() else '').split() in ([], *([['import']] if what in self.HIDDEN else ())), (what, path, body)
                ran.unlink(missing_ok=True)
                was_on = was_on and demo.enabled
                assert demo.enabled == was_on or what in self.HIDDEN, (what, path, body)
                if what in self.PLAIN and not was_on and not chosen:
                    assert 'demo' not in yaml.safe_load(settings.read_text())['plugins'], (what, path, body)
            if demo.enabled:
                await plugin_svc.switch(demo, False)
            assert demo.leftovers == () or not demo.leftovers, what
        assert len(self.PLAIN) >= 15 and 409 in answers

    @pytest.mark.parametrize('new', ['no line', 'broken file', 'no file'])
    @pytest.mark.parametrize('change', ['reload', 'on'])
    async def test_file_replaced_during_the_change(self, plugin_svc, demo, shape, tmp_path, monkeypatch, change, new):
        """Replaces the file before every single step that the service takes, from the first question to the last one."""
        hook, ran, on, steps, replace_at = tmp_path / 'plugins/demo/hook.py', tmp_path / 'ran', shape(), [], None

        def count(name, function):
            @functools.wraps(function)
            def step(*args, **kwargs):
                if len(steps) == replace_at:
                    hook.unlink()
                    if self.PLAIN[new] is not None:
                        hook.write_text(self.new_code(self.PLAIN[new]))
                steps.append(name)
                return function(*args, **kwargs)
            return step

        for name, function in inspect.getmembers(PluginService, inspect.isroutine):
            if name in vars(PluginService) and not name.startswith('__'):
                static = isinstance(vars(PluginService)[name], staticmethod)
                monkeypatch.setattr(PluginService, name, staticmethod(count(name, function)) if static else count(name, function))
        at, taken, refused = 0, [None], set()
        while at < len(taken):
            if change == 'on':
                await plugin_svc.switch(demo, False)
            steps.clear()
            replace_at = at
            try:
                await (plugin_svc.reload(demo) if change == 'reload' else plugin_svc.switch(demo, True))
            except (PluginChangeRefused, PluginChangeFailed) as e:
                assert e.details['reasons']
                refused.add(steps[at])
            taken, replace_at = list(steps), None
            assert not ran.exists(), (at, taken[at:at + 1], ran.read_text())
            assert not demo.leftovers
            hook.write_text(HOOK)
            await plugin_svc.switch(demo, True)
            assert (demo.state, changes(on, shape())) == ('on', {}), (at, taken[at:at + 1])
            at += 1
        assert at >= 20 and len(refused) >= 5, (at, refused)

    @pytest.mark.parametrize('line', [*PLAIN.values(), *HIDDEN.values()], ids=[*PLAIN, *HIDDEN])
    async def test_old_code_stays_until_the_file_is_repaired(self, api_v2_client, plugin_svc, demo, shape, tmp_path, line):
        before, hook = shape(), tmp_path / 'plugins/demo/hook.py'
        hook.unlink()
        if line is not None:
            hook.write_text(self.new_code(line))
        with pytest.raises((PluginChangeRefused, PluginChangeFailed)) as e:
            await plugin_svc.reload(demo)
        assert e.value.details['reasons']
        if line in (self.PLAIN['broken file'], self.PLAIN['no file']):  # not that the line is gone
            assert 'plugins/demo/hook.py' in e.value.details['reasons'][0]
        assert (changes(before, shape()), demo.state, demo.live) == ({}, 'on', ['on', 'off', 'reload'])
        assert await get(api_v2_client, '/plugin/demo/gui') == (200, 'version 1')
        hook.write_text(HOOK)
        assert await plugin_svc.reload(demo) == dict(saved=True, reasons=[])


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
    'objective of a schedule': lambda ram: (
        ram['schedules'].append(Schedule(schedule='0 0 * * *', task=operation())),
        setattr(ram['schedules'][-1].task.adversary, 'objective', 'demo-objective')),
    'ended operation with a waiting link': lambda ram: (
        ram['operations'].append(operation(state='finished')), ram['operations'][-1].chain.append(link(stored_ability(ram)))),
    'ended operation that still cleans up': lambda ram: (
        ram['operations'].append(operation(steps=[ABILITY], state='finished')),
        ram['operations'][-1].agents.append(Agent(paw='paw')),
        asyncio.ensure_future(ram['operations'][-1]._cleanup_operation(dict(planning_svc=types.SimpleNamespace(
            get_cleanup_links=lambda *_: asyncio.sleep(3600)))))),
    'parser of a step': lambda ram: (
        ram['abilities'].append(by_ability(executors=[Executor(name='sh', platform='linux', parsers=[Parser('plugins.demo.app.parts', [])])])),
        ram['operations'].append(operation(steps=['user']))),
    'requirement of a step': lambda ram: (
        ram['abilities'].append(by_ability(requirements=[Requirement('plugins.demo.app.parts', [])])),
        ram['operations'].append(operation(steps=['user']))),
    'payload of a step': lambda ram: (
        ram['abilities'].append(by_ability(executors=[Executor(name='sh', platform='linux', payloads=['built'])])),
        ram['operations'].append(operation(steps=['user']))),
    'payload of a waiting link': lambda ram: (
        ram['operations'].append(operation()), ram['operations'][-1].chain.append(link(
            by_ability(executors=[Executor(name='sh', platform='linux', payloads=['built'])])))),
    'waiting link of an operation': lambda ram: (
        ram['operations'].append(operation()), ram['operations'][-1].chain.append(link(stored_ability(ram)))),
    'waiting link of an agent': lambda ram: (
        ram['agents'].append(Agent(paw='paw')), ram['agents'][-1].links.append(link(stored_ability(ram)))),
}


def held_objects(things):
    """Every object of core below these things, once."""
    found, todo = [], [things]
    while todo:
        thing = todo.pop()
        if isinstance(thing, dict):
            todo += thing.values()
        elif isinstance(thing, (list, tuple, set)):
            todo += thing
        elif isinstance(thing, BaseObject) and not any(thing is obj for obj in found):
            found.append(thing)
            todo += vars(thing).values()
    return found


NOT_IN_USE = {
    'finished operation': lambda ram: (
        ram['operations'].append(operation(steps=[ABILITY])), setattr(ram['operations'][-1], 'finish', 'now')),
    'ended operation that core never ran': lambda ram: ram['operations'].append(operation(steps=[ABILITY], state='finished')),
    'objective of which the operation has its own copy': lambda ram: (
        ram['operations'].append(operation()), setattr(ram['operations'][-1].adversary, 'objective', 'demo-objective'),
        setattr(ram['operations'][-1], 'objective', copy.deepcopy(next(o for o in ram['objectives'] if o.id == 'demo-objective')))),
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

    async def test_objects_without_an_optional_part(self, plugin_svc, demo):
        """Whatever a stored object can be made without, the look at what uses the plugin copes with it."""
        ram, tried = BaseService.get_service('data_svc').ram, set()
        for user in IN_USE.values():
            before = {kind: list(objects) for kind, objects in core_objects().items()}
            user(ram)
            for obj in held_objects(core_objects()):
                parameters = inspect.signature(type(obj).__init__).parameters.values()
                bare = type(obj)(**{p.name: getattr(obj, p.name, None) for p in list(parameters)[1:]
                                    if p.default is p.empty and p.kind is not p.VAR_KEYWORD})
                for name in {p.name for p in parameters if p.default is not p.empty} & set(vars(obj)) & set(vars(bare)):
                    value = getattr(obj, name)
                    setattr(obj, name, getattr(bare, name))
                    assert isinstance(plugin_svc._in_use(demo), list)
                    setattr(obj, name, value)
                    tried.add((type(obj).__name__, name))
            for kind, objects in before.items():
                ram[kind][:] = objects
        assert {('Link', 'ability'), ('Link', 'executor'), ('Operation', 'adversary'), ('Operation', 'planner')} <= tried
        assert len(tried) >= 100

    @pytest.mark.parametrize('left_out, reason', [
        (dict(ability=None, executor=None), None), (dict(executor=None), 'Demo ability'), (dict(ability=None), 'waiting')])
    async def test_waiting_link_without_a_part(self, plugin_svc, demo, left_out, reason):
        ram = BaseService.get_service('data_svc').ram
        parts = dict(ability=stored_ability(ram), executor=Executor(name='sh', platform='linux', payloads=['built']))
        ram['operations'].append(operation())
        ram['operations'][0].chain.append(Link(id='waiting', command='', paw='paw', **{**parts, **left_out}))
        if reason:
            with pytest.raises(PluginChangeRefused) as e:
                await plugin_svc.switch(demo, False)
            assert e.value.details['reasons'] == ['operation "op": waiting step "%s"' % reason]
        else:
            assert await plugin_svc.switch(demo, False) == dict(saved=True, reasons=[])
        assert not demo.leftovers

    async def test_nobody_can_start_to_use_it_while_its_data_goes(self, plugin_svc, demo):
        """Another task runs only where this one waits, and it never does."""
        ram = BaseService.get_service('data_svc').ram
        for obj in every_first_class():
            obj.store(ram)
            obj.plugin = 'demo'
        users = [operation(source=Source(id=source.id, name='older values')) for source in ram['sources'] if source.plugin == 'demo' and source.facts]
        ram['operations'] += users
        with pytest.raises(StopIteration):
            plugin_svc._detach(demo).send(None)
        assert users and all(user.source.facts for user in users)
        assert [kind for kind, objects in core_objects().items() if any(getattr(obj, 'plugin', '') == 'demo' for obj in objects)] in ([], ['plugins'])

    async def test_every_payload_that_only_it_can_give(self, plugin_svc, demo, add_plugin, tmp_path, monkeypatch):
        """Whatever an agent can download only while the plugin is on keeps it on, for a step and for a waiting link. Everything else does not,
        also what another plugin gives in the same ways."""
        ram, file_svc = BaseService.get_service('data_svc').ram, BaseService.get_service('file_svc')
        before = {*file_svc.special_payloads}
        await add_plugin('another', **{'payloads/theirs': 'program', 'hook.py': WITHOUT_PARTS, 'data/payloads/another.yml': '''
standard_payloads: {theirs: {id: b0000000-0000-4000-8000-000000000006}}
special_payloads: {theirs.sh: {id: b0000000-0000-4000-8000-000000000007, service: file_svc, function: find_file_path}}
extensions: {.theirs: app.service.file_svc.FileSvc}
'''})
        assert {*file_svc.special_payloads} - before == {'theirs.sh', '.theirs'}
        for name in ('mine', 'mine.exe'):
            (tmp_path / 'data/payloads').mkdir(parents=True, exist_ok=True)
            (tmp_path / 'data/payloads' / name).write_text('my own')
        # Core's own list can also give an id to a file of the plugin
        monkeypatch.setitem(BaseWorld.get_config(name='payloads')['standard_payloads'], 'built', dict(id='b0000000-0000-4000-8000-000000000004'))
        files = [file_svc.remove_xored_extension(f) for _, _, found in itertools.chain(*map(os.walk, ('plugins', 'data'))) for f in found]
        ids = [entry['id'] for section in BaseWorld.get_config(name='payloads').values() for entry in (section or {}).values() if isinstance(entry, dict)]
        names = {*files, *ids, *file_svc.special_payloads, *('any' + name for name in file_svc.special_payloads if name[0] == '.')}
        names |= {'%s:%s' % (packer, name) for packer in file_svc.packers for name in ('mine', 'built')}

        async def downloads():
            found = {}
            for name in names:
                try:
                    found[name] = (await file_svc.get_file(dict(file=name)))[1]
                except Exception as e:  # it is not there, or its function wants more than the name
                    found[name] = type(e)
            return found
        on = await downloads()
        await plugin_svc.switch(demo, False)
        off = await downloads()
        await plugin_svc.switch(demo, True)
        only_from_it = {name for name in on if on[name] != off[name]}
        assert len(only_from_it) >= 18 and {off['mine'], off['mine.exe']} == {b'my own'}
        for name in sorted(on):
            user = by_ability(executors=[Executor(name='sh', platform='linux', payloads=[name])])
            ram['abilities'].append(user)
            waiting = [link(user), link(user)]
            waiting[1].ability = by_ability()  # the ability was changed after the step was made
            for use in (operation(steps=['user']), operation(), operation()):
                if not use.adversary.atomic_ordering:
                    use.chain.append(waiting.pop())
                ram['operations'].append(use)
                if name in only_from_it:
                    with pytest.raises(PluginChangeRefused, match='in use'):
                        await plugin_svc.switch(demo, False)
                else:
                    assert plugin_svc._in_use(demo) == [], name
                ram['operations'].remove(use)
            ram['abilities'].remove(user)

    @pytest.mark.parametrize('line', ['from plugins.demo.app.parts import DemoService', 'from plugins.demo.app import parts', 'import plugins.demo.app.parts as x'])
    async def test_other_plugin_that_imported_its_code(self, plugin_svc, demo, add_plugin, line):
        user = await add_plugin('user', **{'hook.py': line + '\n' + WITHOUT_PARTS})
        with pytest.raises(PluginChangeRefused) as e:
            await plugin_svc.switch(demo, False)
        assert e.value.details == dict(reasons=['plugin "user" uses code of it'])
        await plugin_svc.switch(user, False)
        assert await plugin_svc.switch(demo, False) == dict(saved=True, reasons=[])

    async def test_other_plugin_that_names_its_parser(self, plugin_svc, demo, add_plugin):
        user = await add_plugin('user', **{'hook.py': WITHOUT_PARTS})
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


SECRET = 'secret'  # is in every name, paw and id that the test gives to a team


def every_first_class():
    """One new object of every kind that core stores, without a team and a name."""
    needed = {'schedule': lambda: '0 0 * * *', 'task': lambda: operation(), 'name': str, 'description': str, 'module': str}
    todo, made = [FirstClassObjectInterface], []
    app = os.path.dirname(os.path.dirname(inspect.getfile(Plugin)))
    for path in (*glob.glob(app + '/objects/c_*.py'), *glob.glob(app + '/data_encoders/*.py')):
        importlib.import_module('app.' + os.path.relpath(path, app)[:-3].replace(os.sep, '.'))
    while todo:
        cls = todo.pop()
        todo += cls.__subclasses__()
        if inspect.isabstract(cls) or not cls.__module__.startswith('app.'):
            continue
        parameters = list(inspect.signature(cls.__init__).parameters.values())[1:]
        made.append(cls(**{p.name: needed[p.name]() for p in parameters if p.default is p.empty and p.kind is not p.VAR_KEYWORD}))
    return made


def with_what_they_hold(objects):
    seen, todo = [], list(objects)
    while todo:
        obj = todo.pop()
        if isinstance(obj, (list, tuple)):
            todo += obj
        elif isinstance(obj, (FirstClassObjectInterface, Link)) and not any(obj is s for s in seen) and getattr(obj, 'plugin', '') != 'demo':
            seen.append(obj)
            todo += vars(obj).values()
    return seen


def give(objects, team):
    """Give the objects, and what they hold, to a team, and put SECRET into everything that names them."""
    names, seen = {}, with_what_they_hold(objects)
    for obj in seen:
        obj.access = team
        for field, value in list(vars(obj).items()):
            if (re.search('(^|_)(name|id|paw|host|description|username)$', field) and isinstance(value, (str, type(None)))
                    and SECRET not in str(value) and value != ABILITY):
                names[value] = '%s-%s' % (SECRET, value or field)
                setattr(obj, field, names[value])
    for obj in seen:
        if getattr(obj, 'atomic_ordering', None):
            obj.atomic_ordering = [names.get(s, s) if isinstance(s, str) else dict(s, ability_id=names.get(s['ability_id'], s['ability_id']))
                                   for s in obj.atomic_ordering]


def secret_plugin(ram):
    ram['plugins'].append(Plugin(name='secret_plugin', description='secret text', address='/secret', enabled=True))
    return ram['plugins'][-1]


def imports_its_code(ram, monkeypatch):
    module = types.ModuleType('plugins.secret_plugin.hook')
    module.parts = sys.modules['plugins.demo.app.parts']
    monkeypatch.setitem(sys.modules, module.__name__, module)
    secret_plugin(ram)


# More ways to an answer that speaks about something else than the plugin itself
ANSWERS = {
    **{'in use: ' + way: lambda ram, _, use=use: use(ram) for way, use in IN_USE.items()},
    'in use: code imported by another plugin': imports_its_code,
    'in use: parser of another plugin': lambda ram, _: (secret_plugin(ram), ram['abilities'].append(
        by_ability(plugin='secret_plugin', executors=[Executor(name='sh', platform='linux', parsers=[Parser('plugins.demo.app.parts', [])])]))),
    'in use: planner of another plugin': lambda ram, _: (secret_plugin(ram), ram['planners'].append(
        Planner(name='x', module='plugins.demo.app.parts', plugin='secret_plugin'))),
    'the saved state holds its code': lambda ram, _: (
        ram['sources'].append(Source(name='x', facts=[Fact(trait='a', value='b')])),
        setattr(ram['sources'][-1].facts[0], 'extra', sys.modules['plugins.demo.app.parts'].on_event)),
    'its object is there': lambda ram, _: (secret_plugin(ram), ram['abilities'].append(
        Ability(ability_id=ABILITY, name='x', plugin='secret_plugin', executors=[Executor(name='sh', platform='linux')]))),
    'another change runs': lambda ram, _: asyncio.ensure_future(BaseService.get_service('plugin_svc')._one_at_a_time(
        secret_plugin(ram), asyncio.Event().wait)),
    'nothing': lambda ram, _: None,
}


class TestNothingOfTheOtherTeam:
    """No answer from an address for plugins holds a name, a paw or an id of the team that the user is not in."""

    WITHOUT_NAMES = {'nothing', 'the saved state holds its code'}  # these answers name nothing of the own team either

    @pytest.mark.parametrize('way', ANSWERS)
    async def test_every_answer(self, api_v2_client, plugin_svc, demo, monkeypatch, way):
        ram = BaseService.get_service('data_svc').ram
        if way == 'its object is there':
            await plugin_svc.switch(demo, False)
        before = {id(obj) for objects in core_objects().values() for obj in objects}
        ANSWERS[way](ram, monkeypatch)
        await asyncio.sleep(0)
        for obj in every_first_class():
            obj.store(ram)
        made = {kind: [obj for obj in objects if id(obj) not in before] for kind, objects in core_objects().items()}
        assert all(made.values()), [kind for kind in made if not made[kind]]
        plugins = [plugin.name for plugin in ram['plugins']]
        keys, asked, own = {BaseWorld.Access.RED: RED, BaseWorld.Access.BLUE: BLUE}, 0, False
        for team in (BaseWorld.Access.BLUE, BaseWorld.Access.RED, BaseWorld.Access.HIDDEN):
            give([obj for objects in made.values() for obj in objects], team)
            plugins = [plugin.name for plugin in ram['plugins']]
            for user, headers in keys.items():
                for method, path, body in (*read_addresses(plugins), *reversed(change_addresses()), *change_addresses()):
                    async with api_v2_client.request(method, path.replace('{name}', 'demo'), data=body, headers=headers) as resp:
                        text = await resp.text()
                    assert resp.status != 404 and (resp.status == 403) >= (user is BaseWorld.Access.BLUE and method != 'GET'), (path, text)
                    # It keeps the plugin on, whoever owns it
                    assert resp.status in (403, 409) or not way.startswith('in use') or method == 'GET' or body == TURN_ON, (team, path, text)
                    shown = SECRET in text.replace(path.rsplit('/', 1)[1], '')  # the user has written this name
                    assert not shown or user is team, (team, user, method, path, body, text)
                    own = own or shown and method != 'GET'
                    asked += 1
        # An object of the own team can hold, use or come from something of the other one
        everything = [obj for objects in made.values() for obj in objects]
        for kind, objects in made.items():
            give(everything, BaseWorld.Access.RED)
            hidden = {'hidden'}
            for obj in with_what_they_hold(everything):
                if type(obj) in map(type, objects):
                    obj.access = BaseWorld.Access.BLUE
                if isinstance(obj, Plugin):  # its objects and its code know it by this name
                    hidden |= {obj.name} if kind == 'plugins' else set()
                    continue
                for field in {'name', 'paw'} & set(vars(obj)):
                    setattr(obj, field, 'hidden' if obj.access is BaseWorld.Access.BLUE else 'own')
            for method, path, body in change_addresses():
                async with api_v2_client.request(method, path.replace('{name}', 'demo'), data=body, headers=RED) as resp:
                    text = await resp.text()
                assert not [name for name in hidden if name in text], (kind, method, path, body, text)
                assert resp.status == 409 or not way.startswith('in use') or body == TURN_ON, (kind, path, body, text)
        assert asked >= 30
        assert own == (way not in self.WITHOUT_NAMES)  # else the test looks for something that no answer can hold
        if plugin_svc._task:
            plugin_svc._task.cancel()


class TestIdsThatSomethingElseHas:
    """What is stored keeps its id. The answer and the log name the objects of the plugin that are left out, when a red user
    cannot see why. The kinds are those that the data folder of the plugin brings."""

    MANY = {'data/sources/s%02d.yml' % n: 'id: s%02d\nname: s%02d\nfacts: []\n' % (n, n) for n in range(25)}

    @staticmethod
    async def change(client, body, path='/api/v2/plugins/demo', method='PATCH'):
        async with client.request(method, path, data=body, headers=RED) as resp:
            text = await resp.text()
            assert resp.status == 200, text
            return json.loads(text), text

    @staticmethod
    async def objects_of(plugin):
        """What the data folder of the plugin brings, by kind. The plugin is off, before and after."""
        plugin.data_dir = 'plugins/%s/data' % plugin.name  # otherwise set when it is turned on
        data_svc, before = BaseService.get_service('data_svc'), {kind: list(objects) for kind, objects in core_objects().items()}
        assert await data_svc.load_plugin_data(plugin) == []
        brought = {kind: [obj for obj in objects if obj not in before[kind]] for kind, objects in core_objects().items()}
        for kind, objects in brought.items():
            data_svc.ram[kind][:] = [obj for obj in data_svc.ram[kind] if obj not in objects]
        await data_svc.remove_plugin_data(plugin)
        return {kind: objects for kind, objects in brought.items() if objects and kind != 'plugins'}

    @pytest.mark.parametrize('team', BaseWorld.Access)
    async def test_every_kind(self, api_v2_client, plugin_svc, add_plugin, caplog, team):
        demo = await add_plugin(on=False, **FILES)
        ram = BaseService.get_service('data_svc').ram
        brought = await self.objects_of(demo)
        assert len(brought) >= 5, list(brought)
        for kind, objects in brought.items():
            stored = copy.copy(objects[0])
            stored.access, stored.plugin, stored.description = team, '', SECRET
            if stored.unique != stored.name:
                stored.name = SECRET
            ram[kind].append(stored)
            caplog.clear()
            for call in (dict(body=TURN_ON), dict(body='{}', path='/api/v2/plugins/demo/reload', method='POST')):
                answer, text = await self.change(api_v2_client, **call)
                assert (answer['state'], answer['reasons'], [o for o in ram[kind] if o.unique == stored.unique]) == ('on', [], [stored])
                name = '%s "%s"' % (type(stored).__name__.lower(), stored.unique)
                unseen = team not in (BaseWorld.Access.APP, BaseWorld.Access.RED)
                assert answer.get('not_loaded') == ([name] if unseen else None), (kind, call)
                assert SECRET not in text + caplog.text and ('its %s is not loaded' % name in caplog.text) == unseen, (kind, call)
            await self.change(api_v2_client, '{"enabled": false}')
            ram[kind].remove(stored)

    async def test_long_list_is_cut(self, api_v2_client, plugin_svc, add_plugin):
        demo = await add_plugin(on=False, **FILES, **self.MANY)
        sources = (await self.objects_of(demo))['sources']
        for source in sources:
            source.access, source.plugin = BaseWorld.Access.BLUE, ''
        BaseService.get_service('data_svc').ram['sources'] += sources
        answer, _ = await self.change(api_v2_client, TURN_ON)
        assert len(sources) == 26 and answer['not_loaded'] == ['source "demo-source"', *('source "s%02d"' % n for n in range(19)), 'and 6 more']


NEVER_ENDS = '    await asyncio.Event().wait()\n'
SHORT_LIMIT = 0.5  # seconds: only for a hook that never ends. Any other one gets the limit of the server, however slow the machine is.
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
        (NEVER_ENDS, 'it did not end within'),
        ('    raise asyncio.CancelledError\n', 'it was cancelled'),
        ("    services['data_svc'] = object()\n", 'it replaces what is already there: data_svc'),
        ("    services.get('file_svc').packers['upx'] = object()\n", 'it replaces what is already there: upx'),
        ("    raise ValueError('[/red]')\n", '[/red]'),
    ])
    async def test_start_is_undone(self, plugin_svc, add_plugin, shape, monkeypatch, enable, reason):
        if enable == NEVER_ENDS:
            monkeypatch.setattr(PluginService, 'HOOK_LIMIT', SHORT_LIMIT)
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
        monkeypatch.setattr(PluginService, 'HOOK_LIMIT', SHORT_LIMIT)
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
        (NEVER_ENDS, 'it did not end within'),
        ('    asyncio.current_task().cancel()\n    await asyncio.sleep(1)\n', 'it was cancelled'),
        ("    from app.objects.secondclass.c_executor import Executor\n    Executor.HOOKS['demo'] = parts.page\n", 'core still holds its code in Executor.HOOKS'),
        ("    services.get('auth_svc').extra = [dict(x=parts.DemoService)]\n", 'core still holds its code in auth_svc.extra'),
        ("    services.get('app_svc').extra = type('X', (), dict(__module__='app.x'))()\n    services.get('app_svc').extra.y = {parts.page}\n",
         'core still holds its code in app_svc.extra.y'),
    ])
    async def test_what_stays_behind_is_named(self, api_v2_client, plugin_svc, add_plugin, settings, monkeypatch, destroy, reason):
        plugin = await self.add(add_plugin, destroy=destroy)
        if destroy == NEVER_ENDS:
            monkeypatch.setattr(PluginService, 'HOOK_LIMIT', SHORT_LIMIT)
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
    @pytest.fixture(autouse=True)
    def compiled_files(self, monkeypatch):
        """Python writes them also when the environment of the test run says no, as the usual server does."""
        monkeypatch.setattr(sys, 'dont_write_bytecode', False)

    async def test_runs_the_code_on_disk(self, api_v2_client, plugin_svc, demo, tmp_path):
        assert os.path.exists(importlib.util.cache_from_source(sys.modules['plugins.demo.app.parts'].__file__))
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
        await asyncio.wait_for(plugin_svc.close(), TOO_LONG)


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


def filled(obj):
    """Give every field of the object that is empty a value that its schema allows, and return the object."""
    def example(field):
        if isinstance(field, ma.fields.Nested):
            cls = next((cls for cls in classes if isinstance(field.schema, type(cls.schema))), None)
            value = filled(new(cls)) if cls else {'kept': 'kept'}
            return [value] if field.many else value
        if isinstance(field, ma.fields.List):
            return [example(field.inner)]
        if isinstance(field, ma.fields.Dict):
            return {'kept': example(field.value_field) if field.value_field else 'kept'}
        return {ma.fields.Boolean: True, ma.fields.Integer: 7, ma.fields.Float: 7.0}.get(type(field), 'kept')

    classes = [BaseObject]
    for cls in classes:
        classes += [c for c in cls.__subclasses__() if c.__module__.startswith('app.')]
    classes = [cls for cls in classes if isinstance(getattr(cls, 'schema', None), ma.Schema)]
    for name, field in type(obj).schema.fields.items():
        name = field.attribute or name
        if name in vars(obj) and not vars(obj)[name] and not isinstance(field, (ma.fields.Function, ma.fields.DateTime)):
            setattr(obj, name, example(field))
    return obj


def new(cls):
    """An object of the class, with the least that it can be made of."""
    needed = {'ability': by_ability, 'executor': lambda: Executor(name='sh', platform='linux')}
    parameters = list(inspect.signature(cls.__init__).parameters.values())[1:]
    return cls(**{p.name: needed.get(p.name, lambda: 'kept')() for p in parameters if p.default is p.empty and p.kind not in (p.VAR_KEYWORD, p.VAR_POSITIONAL)})


def contents(thing, place='', seen=()):
    """Every value in the object and in what it holds, by its place: {'agents[0].links[0].status': '-3'}."""
    if id(thing) in seen:
        return {place: 'seen before'}
    parts = {}
    if isinstance(thing, dict):
        parts = {'%s[%r]' % (place, key): value for key, value in thing.items()}
    elif isinstance(thing, (list, tuple)):
        parts = {'%s[%d]' % (place, number): value for number, value in enumerate(thing)}
    elif isinstance(thing, BaseObject):
        parts = {'%s.%s' % (place, name): value for name, value in vars(thing).items()}
    if not parts:
        return {place: '%s %r' % (type(thing).__name__, thing) if not isinstance(thing, BaseObject) else type(thing).__name__}
    return {key: value for part, content in parts.items() for key, value in contents(content, part, (*seen, id(thing))).items()}


def what_the_plugin_stores(ram):
    """One object of each kind that the plugin has in the store."""
    found = {}
    for kind, objects in ram.items():
        its_own = [obj for obj in objects if 'demo' in {getattr(obj, 'plugin', None), *PluginService._owners(obj)}]
        if its_own and kind != 'plugins':
            found[kind] = its_own[0]
    return found


class TestWhatIsNotOfThePlugin:
    """No change of a plugin, whether it is done, refused or undone, touches what users and other plugins have: every field
    of every kind of object that core stores, what the server has learned, the settings, and every file in the data folder. That
    includes what names or holds something of the plugin and can do without it."""

    @staticmethod
    def made_with(its_own, ram):
        """Users have used each object that the plugin stores, and all of that is over."""
        def copy_of(kind):
            return copy.deepcopy(its_own[kind])

        def ended():
            step = link(copy_of('abilities'))
            step.finish = 'now'
            return step

        def over():
            used = operation()
            used.adversary, used.planner, used.source, used.objective = map(copy_of, ('adversaries', 'planners', 'sources', 'objectives'))
            used.chain.append(ended())
            used.finish, used.obfuscator = 'now', its_own['obfuscators'].name
            return used
        waiting = operation(name='of a schedule')
        waiting.source = copy_of('sources')
        waiting.chain.append(ended())
        agent = Agent(paw='used')
        agent.links.append(ended())
        steps = [ABILITY, dict(ability_id=ABILITY, metadata=dict(step_id='one'))]
        for obj in (Adversary(adversary_id='used', name='used', atomic_ordering=steps, objective=its_own['objectives'].id),
                    Source(id='used', name='used', adjustments=[Adjustment(ABILITY, 'a.b', 'c', 1)]), over(), agent,
                    Schedule(schedule='0 0 * * *', task=waiting)):
            obj.store(ram)

    @staticmethod
    async def learn(its_own):
        """The server has learned something from the plugin's fact source, from a step and from a user. An operation that used the
        fact source has in its copy what is learned from that: it gets that anyway when the fact source goes away."""
        knowledge_svc, ram = BaseService.get_service('knowledge_svc'), BaseService.get_service('data_svc').ram
        for number, (source, access) in enumerate(itertools.product((its_own['sources'].id, 'a-step', None), (BaseWorld.Access.RED, BaseWorld.Access.APP))):
            fact, target = (Fact(trait='learned.%s' % name, value=str(number), source=source, technique_id='T1') for name in ('one', 'two'))
            relationship = Relationship(source=fact, edge='has', target=target, origin=source)
            for item in (fact, target, relationship):
                item.access = access
            await knowledge_svc.add_fact(fact)
            await knowledge_svc.add_relationship(relationship)
            for used in [used for used in ram['operations'] if used.source and used.source.id == source]:
                used.source.relationships = [*used.source.relationships, copy.deepcopy(relationship)]
        await knowledge_svc.add_rule(Rule(action=RuleAction.DENY, trait='learned.one'), constraints=dict(operation='used'))

    async def test_every_value_stays(self, plugin_svc, demo, tmp_path):
        ram, data = BaseService.get_service('data_svc').ram, tmp_path / 'data'
        learned, = [part.fact_ram for part in vars(BaseService.get_service('knowledge_svc')).values() if hasattr(part, 'fact_ram')]
        its_own = what_the_plugin_stores(ram)
        await plugin_svc.switch(demo, False)
        for obj in every_first_class():
            if not isinstance(obj, Plugin):
                filled(obj).store(ram)
        self.made_with(its_own, ram)
        await self.learn(its_own)
        for number, pattern in enumerate(DATA_FILE_GLOBS):
            path = tmp_path / pattern.replace('**/', '').replace('*', 'mine%d' % number)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('mine')
        await BaseService.get_service('data_svc').create_or_update_everything_adversary()

        def mine():
            # The profile with all abilities is made by the server and changes with every plugin
            kept = {kind: [obj for obj in objects if getattr(obj, 'plugin', None) != 'demo' and getattr(obj, 'name', '') != 'Everything Bagel'
                           and not type(obj).__module__.startswith('plugins.') and not str(getattr(obj, 'module', '')).startswith('plugins.')]
                    for kind, objects in core_objects().items() if kind != 'plugins'}
            files = {str(path): path.read_bytes() for path in data.rglob('*') if path.is_file()}
            settings = {name: value for name, value in BaseWorld.get_config().items() if name not in ('plugins', 'demo.steps')}
            found = {**contents(kept), **contents(learned, 'learned'), **contents(settings, 'main'),
                     **contents(BaseWorld.get_config(name='agents'), 'agents'), **files}
            # A schedule gets a new copy of a fact source that goes away: the same values, made at another time. To set a value
            # again is noted as a change
            return {place: value for place, value in found.items() if not re.search(r'\.task\.source\b.*\._created$|\._changed_at$', place)}

        async def fails():
            BaseWorld.set_config('main', 'demo.steps', 12)
            try:
                with pytest.raises(PluginChangeFailed):
                    await (plugin_svc.reload(demo) if demo.enabled else plugin_svc.switch(demo, True))
            finally:
                BaseWorld.set_config('main', 'demo.steps', 0)

        before = mine()
        assert len({place.split('[')[1] for place in before if place.startswith('[')}) >= 10  # kinds of objects
        assert len([value for value in before.values() if 'kept' in str(value)]) >= 60
        assert len([place for place in before if str(data) in place]) >= 10
        assert {place.split("'")[1] for place in before if place.startswith('learned[')} == set(learned)
        values = '\n'.join(map(str, before.values()))
        assert [kind for kind, obj in its_own.items() if repr(obj.name) not in values] == []
        assert ABILITY in values and its_own['objectives'].id in values
        for name, change in {'a start that fails': fails, 'on': lambda: plugin_svc.switch(demo, True), 'reload': lambda: plugin_svc.reload(demo),
                             'off': lambda: plugin_svc.switch(demo, False)}.items():
            await change()
            after = mine()
            assert {place: (before.get(place), after.get(place)) for place in {**before, **after} if before.get(place) != after.get(place)} == {}, name

    async def test_a_start_that_fails_changes_no_value_of_an_operation(self, plugin_svc, add_plugin):
        """The operation has other values than the plugin: a user has changed the fact source while the plugin was on. The plugin brings its
        values with its files, and once more when its task ends, after core has taken them away."""
        at_the_end = '''
ADDED_AT_THE_END = []


async def add_source_at_the_end(services):
    try:
        await asyncio.Event().wait()
    finally:
        source = Source(id='demo-source', name='Demo source', facts=[Fact(trait='a.b', value='of its task')], plugin='demo')
        ADDED_AT_THE_END.append(await services.get('data_svc').store(source))


async def add_task_with_source(services):
    TASKS.append(asyncio.get_running_loop().create_task(add_source_at_the_end(services)))
    await asyncio.sleep(0)


'''
        code = PARTS.replace('ENABLE = [', at_the_end + 'ENABLE = [').replace(' add_task,', ' add_task_with_source,')
        imports = 'from app.objects.c_source import Source\nfrom app.objects.secondclass.c_fact import Fact\n'
        demo = await add_plugin(**dict(FILES, **{'app/parts.py': code.replace('from app.utility.base_service', imports + 'from app.utility.base_service')}))
        ram, parts, used = BaseService.get_service('data_svc').ram, demo_parts(), operation()
        used.source = copy.deepcopy(what_the_plugin_stores(ram)['sources'])
        await plugin_svc.switch(demo, False)
        used.source.facts = [Fact(trait='a.b', value='newer')]
        used.store(ram)
        before, added = contents(used), 0
        for number in range(1, len(parts.ENABLE + parts.EXPAND) + 1):
            BaseWorld.set_config('main', 'demo.steps', number)
            with pytest.raises(PluginChangeFailed):
                await plugin_svc.switch(demo, True)
            assert contents(used) == before, number
            added += bool(demo_parts().ADDED_AT_THE_END)
        assert added >= 10
        BaseWorld.set_config('main', 'demo.steps', 0)
        await plugin_svc.switch(demo, True)
        await plugin_svc.switch(demo, False)
        assert contents(used) != before  # it has used those of the files


class TestEveryWayToUseIt:
    """Whatever names something of the plugin and may still run keeps the plugin on. The users are a filled operation, schedule
    and agent with a waiting step, the places are all fields in them and in what they hold or name, and the things are the
    objects that the plugin has in the store, and its code. A new field is tried too when its name ends in a kind of stored object
    (ability, abort_ability_id, first_abilities, ability_ids), or when it holds one, alone or in a list."""

    # Place -> why the plugin may go although this names something of it
    HARMLESS = {
        'Operation.source': 'an operation has its own copy, and uses the facts in it when the fact source is gone',
        'Operation.objective': 'an operation that has one has its own copy',
        'Operation.saved_source_id': 'the fact source that the operation makes itself',
        'Fact.source': 'says only where a fact comes from',
        'Relationship.source': 'one of its two facts, not a fact source',
    }

    def places(self, holders, things):
        """Each field in the objects and in what they hold that can name one of the things, with that value."""
        todo, seen = list(holders), []
        while todo:
            obj = todo.pop()
            if isinstance(obj, (list, tuple)):
                todo += obj
            elif isinstance(obj, BaseObject) and not any(obj is s for s in seen):
                seen.append(obj)
                defaults = {field: value for cls in reversed(type(obj).__mro__) for field, value in vars(cls).items()
                            if field[0] != '_' and isinstance(value, (type(None), str, tuple))}
                for field, value in {**defaults, **vars(obj)}.items():
                    todo.append(value)
                    if field == 'module':
                        yield obj, field, 'plugins.demo.app.parts'
                    elif field == 'atomic_ordering':
                        yield obj, field, [things['abilities'].ability_id]
                    for kind, thing in things.items():
                        yield from ((obj, field, named) for named in self.names(obj, field, value, kind, thing))

    @staticmethod
    def names(obj, field, value, kind, thing):
        """The values that make this field name the thing, or hold it."""
        one = re.sub('ie$', 'y', kind[:-1])  # abilities -> ability
        its_id = getattr(thing, 'id', None) or getattr(thing, one + '_id', None) or thing.name
        several = isinstance(value, (list, tuple, set))
        if type(value) is type(thing):
            yield thing
        elif several and any(type(entry) is type(thing) for entry in value):
            yield type(value)([thing])
        elif re.search('(^|_)(%s|%s)(_ids?|_names?)?$' % (one, kind), field) and not (type(obj) is type(thing) and field == one + '_id'):  # not its own id
            if several:
                yield type(value)([its_id])
            elif value is None or isinstance(value, str):
                yield its_id

    async def test_it_stays_on(self, plugin_svc, demo):
        ram = BaseService.get_service('data_svc').ram
        step = filled(by_ability())
        ram['abilities'].append(step)
        users = {}
        for kind in ('operations', 'schedules', 'agents'):
            waiting = link(filled(by_ability()))
            waiting.executor = filled(waiting.executor)
            running = operation(steps=['user'])
            running.objective = None
            if kind == 'agents':
                users[kind] = Agent(paw='paw')
                users[kind].links.append(waiting)
            else:
                running.chain.append(waiting)
                users[kind] = running if kind == 'operations' else Schedule(schedule='0 0 * * *', task=running)
                running.planner, running.source, running.obfuscator = filled(Planner(name='x')), filled(Source(name='x')), 'plain-text'
        things, tried, unseen = what_the_plugin_stores(ram), {}, set()
        assert len(things) >= 6, things
        for kind, user in users.items():
            ram[kind].append(user)
            assert plugin_svc._in_use(demo) == []
            for obj, field, value in list(self.places([user, *([] if kind == 'agents' else [step])], things)):
                before, place = getattr(obj, field), '%s.%s' % (type(obj).__name__, field)
                its_own = field in vars(obj)
                setattr(obj, field, value)
                tried.setdefault(place, set()).add(kind)
                if not plugin_svc._in_use(demo):
                    unseen.add(place)
                if its_own:
                    setattr(obj, field, before)
                else:
                    delattr(obj, field)
            ram[kind].remove(user)
        assert len(tried) >= 12, tried
        assert unseen == set(self.HARMLESS)


class TestOldCodeThatStays:
    """When something of the running code cannot be taken away, no other code of the plugin starts beside it, whatever the
    change was: the plugin is off, its pages are gone, and only a restart helps."""

    STAYS = {
        'destroy hook that fails': dict(destroy="    raise ValueError('no')\n"),
        'destroy hook that does not end': dict(destroy=STUBBORN),
        'task': dict(enable='    asyncio.get_running_loop().create_task(stubborn())\n'),
        'request': dict(enable="    services['app_svc'].application.router.add_route('GET', '/plugin/demo/stubborn', stubborn)\n"),
        'shutdown handler of its pages': dict(enable="    services['app_svc'].application.on_shutdown.append(stubborn)\n"),
    }
    CHANGES = {'off': lambda svc, plugin: svc.switch(plugin, False), 'reload': lambda svc, plugin: svc.reload(plugin)}

    def hook(self, enable='', destroy=''):
        text = TestPluginsThatMisbehave.HOOK.replace('parts.ENABLE, 1)\n', 'parts.ENABLE, 1)\n' + enable) + destroy
        return text + '\n\nasync def stubborn(*args):\n' + STUBBORN

    @staticmethod
    async def check(client, plugin_svc, plugin):
        assert plugin.leftovers
        assert (plugin.state, plugin.enabled, plugin.live) == ('needs_restart', False, [])
        assert len(BaseService.get_service('app_svc').plugin_routes) == 0
        assert (await get(client, '/plugin/demo/gui'))[0] == 404
        assert not [name for name, service in BaseService.get_services().items() if type(service).__module__.startswith('plugins.demo.')]
        await plugin_svc.switch(plugin, True)  # only the choice can still change
        assert not plugin.enabled and len(BaseService.get_service('app_svc').plugin_routes) == 0

    @pytest.fixture(autouse=True)
    def release(self, plugin_svc):
        yield
        BaseWorld.set_config('main', 'demo.release', True)
        for plugin in BaseService.get_service('data_svc').ram['plugins']:
            plugin.started = False  # its destroy hook fails, also after the test

    @pytest.mark.parametrize('change', CHANGES)
    @pytest.mark.parametrize('what', STAYS)
    async def test_nothing_starts_beside_it(self, api_v2_client, plugin_svc, add_plugin, monkeypatch, what, change):
        plugin = await add_plugin(**dict(FILES, **{'hook.py': self.hook(**self.STAYS[what])}))
        monkeypatch.setattr(PluginService, 'HOOK_LIMIT', SHORT_LIMIT)  # some of these never end
        request = asyncio.ensure_future(get(api_v2_client, '/plugin/demo/stubborn')) if what == 'request' else None
        await asyncio.sleep(0.1)
        answer = await self.CHANGES[change](plugin_svc, plugin)
        assert answer['reasons'] == plugin.leftovers
        await self.check(api_v2_client, plugin_svc, plugin)
        BaseWorld.set_config('main', 'demo.release', True)
        if request:
            await asyncio.gather(request, return_exceptions=True)

    async def test_nor_the_old_code_beside_new_code_that_stays(self, api_v2_client, plugin_svc, demo, tmp_path):
        (tmp_path / 'plugins/demo/hook.py').write_text(self.hook(enable=self.STAYS['task']['enable'] + "    await asyncio.sleep(0)\n    raise ValueError('no')\n"))
        with pytest.raises(PluginChangeFailed) as e:
            await plugin_svc.reload(demo)
        assert len(e.value.details['reasons']) == 2
        await self.check(api_v2_client, plugin_svc, demo)


class _Planned(Exception):
    """The error that a test puts into a step of a change."""


class TestErrorInAnyStep:
    """An error in any step that the service takes is never called a success, and what the plugin's state says is true
    after it. The steps are the calls that the service makes into core's code, found by watching a change. An error that the
    called code keeps to itself is not one of them: TestFilesThatCannotBeRead has those. Nor is it a step to set an attribute."""

    CHANGES = {'on': (False, lambda svc, plugin: svc.switch(plugin, True)), 'off': (True, lambda svc, plugin: svc.switch(plugin, False)),
               'reload': (True, lambda svc, plugin: svc.reload(plugin))}
    APP = os.path.join(ROOT, 'app')

    @contextlib.contextmanager
    def watch(self, steps, fail_at=None):
        """Add each step to steps, and raise an error in the one with this number."""
        service = inspect.getfile(PluginService)

        def tell(frame, event, _):
            code, caller = frame.f_code, frame.f_back
            if event != 'call' or not code.co_filename.startswith(self.APP) or not caller or caller.f_code.co_filename != service:
                return
            if code.co_name.startswith('<') or code.co_name == '__setattr__' or (code.co_filename == service and code.co_name in ('run', 'switch', 'reload', '_one_at_a_time')):
                return
            if any(frame is started for started in frames):  # it goes on after a wait
                return
            frames.append(frame)
            steps.append('%s in line %d' % (code.co_name, caller.f_lineno))
            if len(steps) - 1 == fail_at:
                raise _Planned('planned')

        frames = []
        sys.setprofile(tell)
        try:
            yield
        finally:
            sys.setprofile(None)
            frames.clear()

    @pytest.mark.parametrize('name', CHANGES)
    async def test_the_answer_and_the_state_are_true(self, plugin_svc, add_plugin, shape, name):
        was_on, change = self.CHANGES[name]
        # Without the port, which only its destroy hook closes: the test cannot take it away when an error comes before that
        demo = await add_plugin(**dict(FILES, **{'app/parts.py': PARTS.replace('add_port, ', '')}))
        shapes = {True: shape()}
        await plugin_svc.switch(demo, False)
        shapes[False] = shape()

        async def bring_back():
            demo.leftovers = ()  # as after a restart
            plugin_svc._closing = False
            if demo.enabled != was_on or changes(shapes[was_on], shape()):
                await plugin_svc._stop(demo)
                demo.leftovers = ()
                await plugin_svc.switch(demo, False)
                if was_on:
                    await plugin_svc.switch(demo, True)
            assert (demo.enabled, changes(shapes[was_on], shape())) == (was_on, {})

        await bring_back()
        found = []
        with self.watch(found):
            assert await change(plugin_svc, demo) == dict(saved=True, reasons=[])
        assert len(set(found)) >= 20, found
        wrong, seen = {}, set()
        for number, step in enumerate(found):
            if step in seen:
                continue
            seen.add(step)
            await bring_back()
            answer, error = None, None
            with self.watch([], number):
                try:
                    answer = await change(plugin_svc, demo)
                except (PluginChangeRefused, PluginChangeFailed, _Planned) as e:
                    error = e
            different = changes(shapes[demo.enabled], shape())
            if answer == dict(saved=True, reasons=[]) and (different or demo.enabled != (name != 'off')):
                wrong[step] = 'called a success', different
            elif demo.state != 'needs_restart' and different:
                wrong[step] = 'state %s' % demo.state, different
            elif isinstance(error, PluginChangeRefused) and (different or demo.enabled != was_on):
                wrong[step] = 'called refused', different
            elif demo.changing or plugin_svc._lock.locked():
                wrong[step] = 'the next change is refused', different
        assert wrong == {}


# One data file or code file of each kind that core reads for a plugin by itself
READ_BY_CORE = {
    **{path: text for path, text in FILES.items() if re.fullmatch(r'data/.*\.yml', path)},
    'app/packers/packs.py': "name = 'packs'\n\n\nasync def check_dependencies(app_svc):\n    return True\n",
    'app/data_encoders/encodes.py': "from plugins.demo.app.parts import DemoEncoder\n\n\ndef load():\n    return DemoEncoder('encodes', '')\n",
}


class TestFilesThatCannotBeRead:
    """A change that leaves out a file of the plugin, or a part of one, is not called a success without a word: the answer names the
    file, or the change is refused. The plugin goes on with what can be read."""

    # What no folder of core can hold. The last two can be read, and are nothing that core knows
    BROKEN = {
        '.yml': (b'{', b'a:\n\tb: c\n', b'\xff', None, b'text', b'- 5\n'),
        '.py': (b'(', b"raise ValueError('no\\n' * 999)\n", b"open('/nowhere/else')\n", None, b'from plugins.demo.app.parts import nothing\n', b'x = 1\n'),
    }
    # What stands where core looks for a folder and cannot be opened
    NO_FOLDER = {
        'closed': lambda path: path.mkdir(mode=0),
        'link to nothing': lambda path: path.symlink_to('nothing'),
        'file': lambda path: path.write_text(''),
    }
    # What core refuses in a file of each kind that it can read otherwise. `%s` is the file as it was
    REFUSED = [
        ('abilities', '%s- 5\n'),
        ('abilities', '%s- {id: two, name: x, tactic: discovery, requirements: [5]}\n'),
        ('adversaries', 'id: two\nname: x\natomic_ordering: [{metadata: {}}]\n---\n%s'),
        ('objectives', '%s---\nid: two\nname: x\ngoals: [{target: a, value: "5", operator: "=>"}]\n'),
        ('objectives', '%slimits: {max_steps: 5}\n'),
        ('planners', '%s---\nid: two\nname: x\nstopping_conditions: 5\n'),
        ('sources', '%s---\nid: two\nname: x\nrules: [{action: DENY, colour: red}]\n'),
        ('payloads', 'extensions: {.demo: plugins.demo.app.parts.payload, .two: plugins.demo.app.parts.nothing}\n'),
        ('payloads', 'extensions: {.two: plugins.demo.app.nothing.payload, .demo: plugins.demo.app.parts.payload}\n'),
        ('payloads', 'extensions: {.two: payload, .demo: plugins.demo.app.parts.payload}\n'),
        ('payloads', 'special_payloads: {two: {service: demo_svc, function: nothing}}\n'),
        ('payloads', 'special_payloads: {two: {service: demo_svc, function: __doc__}}\n'),
        ('data_encoders', 'def load():\n    return None\n'),
        ('packers', "%sdel name\n"),
    ]

    def test_each_kind_has_a_file(self):
        folders = set(re.findall(r"'%s/(\w+)/\*", inspect.getsource(DataService)) + re.findall(r"plugins/%s/app/(\w+)/\*", inspect.getsource(DataService)))
        assert len(folders) >= 8
        assert folders == {self.kind(path) for path in READ_BY_CORE} == {kind for kind, _ in self.REFUSED}

    @staticmethod
    def kind(path):
        return re.match(r'(data|app)/(\w+)', path).group(2)

    @staticmethod
    def damage(file):
        file.write_text("raise ValueError('no')\n" if file.suffix == '.py' else '{')

    @staticmethod
    async def change(change, *args):
        try:
            return await change(*args)
        except (PluginChangeRefused, PluginChangeFailed) as e:
            return e.details

    @staticmethod
    def check(answer, path):
        """The answer has one reason. It is a short line about this file, and tells nothing about the folders of this computer."""
        reason, = answer['reasons']
        assert path in reason and len(reason) < len(path) + 300, reason
        assert not re.search(r'[\n\r]|Traceback|nowhere|(?<![\w.])/|%s' % re.escape(os.getcwd()), reason), reason

    @staticmethod
    async def places(plugin_svc, demo):
        """Turn the plugin on. Returns each folder that the data service looks into for its files, and the ending of the files."""
        places, iglob = set(), glob.iglob

        def watched(pattern, **kwargs):
            if sys._getframe(1).f_code.co_filename == inspect.getfile(DataService) and pattern.startswith('plugins/demo/') and not pattern.endswith('/'):
                places.add((pattern.split('/*')[0], os.path.splitext(pattern)[1]))
            return iglob(pattern, **kwargs)

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(glob, 'iglob', watched)
            assert await plugin_svc.switch(demo, True) == dict(saved=True, reasons=[])
        assert len(places) >= 8
        return sorted(places)

    async def test_all_of_them_are_read(self, add_plugin):
        await add_plugin(**{**FILES, **READ_BY_CORE})
        assert {'abilities', 'adversaries', 'objectives', 'planners', 'sources', 'data_encoders'} <= set(what_the_plugin_stores(core_objects()))
        assert 'packs' in BaseService.get_service('file_svc').packers

    @pytest.mark.parametrize('path', READ_BY_CORE)
    async def test_the_answer_names_the_file(self, api_v2_client, plugin_svc, add_plugin, tmp_path, caplog, path):
        await add_plugin(**{**FILES, **READ_BY_CORE})
        file, ask = tmp_path / 'plugins/demo' / path, TestIdsThatSomethingElseHas.change
        text = file.read_text()
        self.damage(file)
        caplog.clear()
        answer, _ = await ask(api_v2_client, '{}', path='/api/v2/plugins/demo/reload', method='POST')
        self.check(answer, path)
        assert answer['reasons'][0].count(path) == 1
        assert answer['state'] == 'on' and answer['saved'] and path in caplog.text
        assert (await ask(api_v2_client, '{"enabled": false}'))[0]['reasons'] == []
        answer, _ = await ask(api_v2_client, TURN_ON)
        self.check(answer, path)
        assert answer['state'] == 'on' and answer['saved']
        file.write_text(text)
        answer, _ = await ask(api_v2_client, '{}', path='/api/v2/plugins/demo/reload', method='POST')
        assert answer['reasons'] == []

    async def test_all_of_them_at_once(self, plugin_svc, add_plugin):
        demo = await add_plugin(on=False, **{**FILES, **{path: 'x' for path in READ_BY_CORE}})
        reasons = (await plugin_svc.switch(demo, True))['reasons']
        assert [[path for path in READ_BY_CORE if path in reason] for reason in reasons] == [[path] for path in sorted(READ_BY_CORE)]
        assert demo.state == 'on'

    async def test_every_place_where_core_looks(self, plugin_svc, add_plugin, tmp_path, caplog):
        demo = await add_plugin(on=False, **{**FILES, **READ_BY_CORE})
        places = await self.places(plugin_svc, demo)
        stored = {(kind, str(obj.unique)) for kind, objects in core_objects().items() for obj in objects}
        for folder, ending in places:
            for number, content in enumerate(self.BROKEN[ending]):
                file = tmp_path / folder / ('broken%d%s' % (number, ending))
                file.parent.mkdir(parents=True, exist_ok=True)
                if content is None:
                    file.symlink_to('nothing')
                else:
                    file.write_bytes(content)
                caplog.clear()
                answer = await self.change(plugin_svc.reload, demo)
                self.check(answer, os.path.relpath(file, tmp_path / 'plugins/demo'))
                assert 'saved' not in answer or file.name in caplog.text  # a change that is refused is not in the log
                file.unlink()
                assert stored <= {(kind, str(obj.unique)) for kind, objects in core_objects().items() for obj in objects}, file
        assert await plugin_svc.reload(demo) == dict(saved=True, reasons=[])

    @pytest.mark.skipif(os.geteuid() == 0, reason='root may read every file')
    async def test_file_that_the_server_may_not_read(self, plugin_svc, add_plugin, tmp_path):
        demo = await add_plugin(**{**FILES, **READ_BY_CORE})
        for path in READ_BY_CORE:
            file = tmp_path / 'plugins/demo' / path
            file.chmod(0)
            self.check(await self.change(plugin_svc.reload, demo), path)
            file.chmod(0o600)
        assert await plugin_svc.reload(demo) == dict(saved=True, reasons=[])

    @pytest.mark.parametrize('what', [pytest.param(what, marks=pytest.mark.skipif(what == 'closed' and os.geteuid() == 0, reason='root may open every folder'))
                                      for what in NO_FOLDER])
    async def test_folder_that_the_server_cannot_open(self, plugin_svc, add_plugin, tmp_path, caplog, what):
        demo, aside = await add_plugin(on=False, **{**FILES, **READ_BY_CORE}), tmp_path / 'aside'
        for folder, _ in await self.places(plugin_svc, demo):
            path = tmp_path / folder
            path.rename(aside)
            self.NO_FOLDER[what](path)
            caplog.clear()
            self.check(await plugin_svc.reload(demo), os.path.relpath(folder, 'plugins/demo'))
            assert demo.state == 'on' and folder in caplog.text
            path.rmdir() if path.is_dir() else path.unlink()
            assert await plugin_svc.reload(demo) == dict(saved=True, reasons=[])  # it need not have a folder of each kind
            aside.rename(path)
        assert await plugin_svc.reload(demo) == dict(saved=True, reasons=[])

    @pytest.mark.skipif(os.geteuid() == 0, reason='root may open every folder')
    async def test_folder_around_or_in_one_of_them(self, plugin_svc, demo, tmp_path):
        data = tmp_path / 'plugins/demo/data'
        for folder, named in {data: 'data/', data / 'abilities/discovery': 'data/abilities/discovery '}.items():
            folder.chmod(0)
            reasons = (await plugin_svc.reload(demo))['reasons']
            folder.chmod(0o700)
            assert reasons and all(reason.startswith(named) for reason in reasons)
        assert await plugin_svc.reload(demo) == dict(saved=True, reasons=[])

    @pytest.mark.parametrize('kind, content', REFUSED)
    async def test_part_of_a_file_that_is_refused(self, plugin_svc, add_plugin, tmp_path, caplog, kind, content):
        demo = await add_plugin(on=False, **{**FILES, **READ_BY_CORE})
        path, = [path for path in READ_BY_CORE if self.kind(path) == kind]
        file = tmp_path / 'plugins/demo' / path
        file.write_text(content.replace('%s', file.read_text()))
        caplog.clear()
        self.check(await plugin_svc.switch(demo, True), path)
        assert demo.state == 'on' and path in caplog.text

    @pytest.mark.parametrize('beside', ('its own objects', 'all objects'))
    async def test_object_that_the_store_refuses(self, plugin_svc, add_plugin, monkeypatch, caplog, beside):
        """Each kind of object that a file gives is refused when it is stored beside the others of the plugin, or beside all others."""
        demo, ram = await add_plugin(**{**FILES, **READ_BY_CORE}), BaseService.get_service('data_svc').ram
        kinds = {self.kind(path): path for path in READ_BY_CORE if self.kind(path) in ram}
        assert len(kinds) >= 6
        for kind, path in kinds.items():
            cls = next(cls for cls in type(what_the_plugin_stores(ram)[kind]).__mro__ if 'store' in vars(cls))

            def refuse(obj, into, store=cls.store):
                if (into is ram) == (beside == 'all objects'):
                    raise ValueError('no')
                return store(obj, into)

            with monkeypatch.context() as patch:
                patch.setattr(cls, 'store', refuse)
                caplog.clear()
                self.check(await plugin_svc.reload(demo), path)
                assert path in caplog.text
        assert await plugin_svc.reload(demo) == dict(saved=True, reasons=[])

    @pytest.mark.parametrize('kept_by', ('the team of the plugin', 'a copy of the user'))
    async def test_limits_that_are_kept_are_no_reason(self, plugin_svc, add_plugin, kept_by):
        limited, objectives = FILES['data/objectives/demo.yml'] + 'limits: {max_steps: 5}\n', core_objects()['objectives']
        access = BaseWorld.Access.RED if kept_by == 'the team of the plugin' else BaseWorld.Access.APP
        demo = await add_plugin(on=False, **{**FILES, 'data/objectives/demo.yml': limited, 'hook.py': HOOK + '\n\naccess = %r\n' % access.value})
        if kept_by == 'a copy of the user':
            objectives.append(Objective(id='demo-objective', name='mine', limits={'max_steps': 5}))
            objectives[-1].access = BaseWorld.Access.RED
        assert await plugin_svc.switch(demo, True) == dict(saved=True, reasons=[])
        objective, = [objective for objective in objectives if objective.id == 'demo-objective']
        assert objective.limits == {'max_steps': 5}

    async def test_error_beside_the_files(self, plugin_svc, add_plugin):
        """An empty part in the payload settings of the user, for example, stops the loader before it reads the other files."""
        demo = await add_plugin(on=False, **FILES)
        BaseWorld.get_config(name='payloads')['extensions'] = None
        self.check(await plugin_svc.switch(demo, True), 'data')

    async def test_error_after_the_files_were_read(self, plugin_svc, add_plugin, monkeypatch):
        path = 'data/sources/demo.yml'
        demo = await add_plugin(on=False, **{**FILES, path: '{'})
        monkeypatch.setattr(DataService, '_verify_abilities', AsyncMock(side_effect=ValueError('no')))
        answer = await self.change(plugin_svc.switch, demo, True)
        assert demo.state == 'failed' and answer['reasons'][0] == 'ValueError: no'
        self.check(dict(reasons=answer['reasons'][1:]), path)

    async def test_old_code_that_runs_again_without_a_file(self, plugin_svc, demo, tmp_path):
        folder, path = tmp_path / 'plugins/demo', 'data/sources/demo.yml'
        self.damage(folder / path)
        edit(folder, 'app/parts.py', 'VERSION = 1', 'VERSION = 1 / 0')
        answer = await self.change(plugin_svc.reload, demo)
        assert demo.state == 'on' and 'division by zero' in answer['reasons'][0]
        self.check(dict(reasons=answer['reasons'][1:]), path)

    async def test_start_that_fails_without_the_file(self, plugin_svc, demo, tmp_path):
        """The code of the plugin needs what is in the file, so neither the new nor the old code starts."""
        folder, path = tmp_path / 'plugins/demo', 'data/abilities/discovery/%s.yml' % ABILITY
        needs = "next(a for a in services['data_svc'].ram['abilities'] if a.ability_id == '%s')" % ABILITY
        edit(folder, 'hook.py', 'len(parts.ENABLE) + 1)', 'len(parts.ENABLE) + 1)\n    [%s]' % needs)
        assert await plugin_svc.reload(demo) == dict(saved=True, reasons=[])
        self.damage(folder / path)
        for change, state in ((plugin_svc.reload, 'needs_restart'), (functools.partial(plugin_svc.switch, enabled=True), 'failed')):
            answer = await self.change(change, demo)
            assert demo.state == state and 'StopIteration' in answer['reasons'][0]
            named = [reason for reason in answer['reasons'] if path in reason]
            assert named  # the file is named although the start itself failed, not only when a file is left out
            for reason in named:
                self.check(dict(reasons=[reason]), path)  # one short line about this file, no folders of this computer
            demo.leftovers = ()  # as after a restart

    @pytest.mark.parametrize('name', ('on', 'reload'))
    async def test_error_in_any_step_after_the_files(self, plugin_svc, add_plugin, name):
        """The steps are found by watching a change (TestErrorInAnyStep), up to the one that makes the answer."""
        path, steps, watch, (was_on, change) = 'data/sources/demo.yml', [], TestErrorInAnyStep().watch, TestErrorInAnyStep.CHANGES[name]
        demo = await add_plugin(on=False, **{**FILES, 'app/parts.py': PARTS.replace('add_port, ', ''), path: '{'})
        await plugin_svc.switch(demo, was_on)
        with watch(steps):
            self.check(await change(plugin_svc, demo), path)
        first, last = ([step.split()[0] for step in steps].index(step) for step in ('load_plugin_data', '_result'))
        assert last - first > 5, steps[first:]
        silent = []
        for number in range(first + 1, last):
            await plugin_svc._stop(demo)
            demo.leftovers = ()  # as after a restart
            await plugin_svc.switch(demo, was_on)
            assert demo.state == ('on' if was_on else 'off')
            with watch([], number):
                answer = await self.change(change, plugin_svc, demo)
            if [path in reason for reason in answer['reasons']].count(True) != 1:
                silent.append(steps[number])
        assert silent == []

    @pytest.mark.parametrize('live, state', [("('on', 'off')", 'off'), ("('on',)", 'needs_restart')])
    async def test_only_the_answer_to_turn_it_on_names_them(self, plugin_svc, add_plugin, live, state):
        path = 'data/sources/demo.yml'
        demo = await add_plugin(on=False, **{**FILES, 'hook.py': re.sub('live = .*', 'live = %s' % live, HOOK), path: '{'})
        self.check(await plugin_svc.switch(demo, True), path)
        self.check(await plugin_svc.switch(demo, True), path)
        answer = await plugin_svc.switch(demo, False)
        assert path not in str(answer) and demo.state == state
        if state == 'off':  # only the choice is saved then, and nothing is read
            BaseWorld.set_config('main', 'plugins.live.enabled', False)
            answer = await plugin_svc.switch(demo, True)
            assert path not in str(answer) and (demo.enabled, demo.state) == (False, 'needs_restart')

    @pytest.mark.parametrize('path', READ_BY_CORE)
    async def test_nothing_of_it_stays_when_the_plugin_goes(self, plugin_svc, add_plugin, shape, tmp_path, path):
        """Such as an objective that no operation can use, because its file cannot be read. With the file repaired all is there again."""
        demo, file = await add_plugin(on=False, **{**FILES, **READ_BY_CORE}), tmp_path / 'plugins/demo' / path
        off, text = shape(), file.read_text()
        await plugin_svc.switch(demo, True)
        on = shape()
        await plugin_svc.switch(demo, False)
        self.damage(file)
        await plugin_svc.switch(demo, True)
        assert changes(on, shape()) != {}
        await plugin_svc.switch(demo, False)
        assert changes(off, shape()) == {}
        file.write_text(text)
        assert await plugin_svc.switch(demo, True) == dict(saved=True, reasons=[])
        assert changes(on, shape()) == {}


class TestWhatCoreShows:
    """Nothing of a plugin that is off can be seen at an address of core: each one answers as if the plugin was not there. The
    addresses are all those of core that answer GET, with the names and ids of everything of the plugin in the place of a parameter,
    or as the file that is asked for where an address takes every method."""

    @staticmethod
    async def ask(client, addresses, names):
        found, every_method = {}, {address for address, methods in addresses.items() if '*' in methods}
        for address in addresses:
            for name in names if '{' in address or address in every_method else ['']:
                path = re.sub('{.*?}', name, address)
                for team, headers in dict(red=RED, blue=BLUE, nobody={}).items():
                    async with client.get(path, headers=dict(headers, file=name), allow_redirects=False) as resp:
                        found[address, name, team] = resp.status, (await resp.read())
        return found

    async def test_a_plugin_that_is_off_is_not_shown(self, api_v2_client, plugin_svc, add_plugin):
        files = {**FILES, **READ_BY_CORE}
        addresses = {}
        for route in BaseService.get_service('app_svc').application.router.routes():
            if route.method in ('GET', '*'):
                addresses.setdefault(route.resource.canonical, set()).add(route.method)
        assert '/file/download' in addresses
        names = {'demo', 'demo.txt', 'built', 'encodes', *re.findall(r'\b(?:id|name): ([\w -]+)', '\n'.join(text for path, text in files.items() if path.endswith('.yml')))}
        names |= {*core_objects(), *BaseWorld._app_configuration}  # some addresses take a kind of objects or a part of the settings
        without = await self.ask(api_v2_client, addresses, names)
        demo, answers = await add_plugin(on=False, **files), {}
        for state in ('never on', 'on', 'off'):
            if state != 'never on':
                await plugin_svc.switch(demo, state == 'on')
            if state == 'on':
                stored = what_the_plugin_stores(core_objects()).values()
                assert {name for obj in stored for name in (obj.name, getattr(obj, 'id', obj.name), getattr(obj, 'ability_id', obj.name))} <= names
            answers[state] = await self.ask(api_v2_client, addresses, names)
        assert len(addresses) >= 50 and len({place[0] for place in without if answers['on'][place] != without[place]}) >= 14
        for state in ('never on', 'off'):
            # The addresses for plugins and the list /api/plugins show that it is there and off
            assert {place: (without[place], answer) for place, answer in answers[state].items()
                    if answer != without[place] and '/plugins' not in place[0] and place[1] != 'plugins'} == {}, state
        assert answers['off'] == answers['never on']
