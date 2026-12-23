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

"""What a user chooses for a plugin while the server runs is what the next start does, however the server ends.

server.py runs here from its first line until it has stopped again, in a new folder. After a change it is stopped, or killed
right after the answer, and started again. It then has to be the same as a new server with that choice in its settings file.
The addresses that change a plugin come from the running server, the `live` lines from the plugin class, the ways to name a
settings file from the parser of server.py, and the kinds of objects from the store.
"""

import asyncio
import contextlib
import itertools
import logging
import re
import runpy
import shutil
import signal
import sys
from functools import partial
from pathlib import Path
from unittest import mock

import aiohttp
import pytest
import yaml
from aiohttp import web
from argon2 import PasswordHasher
from cryptography.fernet import Fernet

import server
from app.objects.c_plugin import Plugin
from app.service.app_svc import AppService
from app.service.data_svc import DataService
from app.service.event_svc import EventService
from app.service.file_svc import FileSvc
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld

ROOT = Path(server.__file__).resolve().parent
ABILITY = 'a0000000-0000-4000-8000-000000000001'
KEY = dict(KEY='ADMIN123')  # the red one of conf/default.yml
LIVE_LINES = [line for size in range(len(Plugin.LIVE_ACTIONS) + 1) for line in itertools.combinations(Plugin.LIVE_ACTIONS, size)]
ALL_LIVE = Plugin.LIVE_ACTIONS
HOOK = '''
from aiohttp import web

from app.objects.c_obfuscator import Obfuscator

description = 'A test plugin'
address = '/plugin/demo/gui'
live = %r


async def page(request):
    return web.Response(text='demo')


async def enable(services):
    services.get('app_svc').application.router.add_route('GET', '/plugin/demo/gui', page)
    await services.get('data_svc').store(Obfuscator(name='demo', description='', module='plugins.demo.hook'))
'''
FILES = {
    'app/data_encoders/demo.py': "from app.objects.c_data_encoder import DataEncoder\n\n\nclass Demo(DataEncoder):\n"
                                 "    encode = decode = lambda self, data, **_: data\n\n\ndef load():\n    return Demo('demo', '')\n",
    'data/abilities/discovery/%s.yml' % ABILITY: '- {id: %s, name: demo, tactic: discovery, technique: {attack_id: T1033, name: x}, '
                                                 'platforms: {linux: {sh: {command: whoami}}}}\n' % ABILITY,
    'data/adversaries/demo.yml': '{id: demo, name: demo, description: x, atomic_ordering: [%s]}' % ABILITY,
    'data/objectives/demo.yml': '{id: demo, name: demo, description: x, goals: []}',
    'data/planners/demo.yml': '{id: demo, name: demo, description: x, module: plugins.demo.hook}',
    'data/sources/demo.yml': '{id: demo, name: demo, facts: [{trait: a.b, value: c}]}',
    'data/payloads/demo.yml': 'standard_payloads: {demo.txt: {id: b0000000-0000-4000-8000-000000000001}}',
}
# Older than this test: a start brings back all that was saved, also what came from the files of a plugin that is off now. The
# test fails once that is different, so that this goes away.
STAY_AFTER_A_RESTART = {'objects', 'payloads'}
MADE_BY_USERS = {'agents', 'operations', 'schedules'}  # kinds of objects that no file of a plugin holds


def _starts():
    """Each way to name the settings file -> that file."""
    found = {(): 'conf/local.yml'}
    for action in server._get_parser()._actions:
        if action.dest == 'environment':
            found[(action.option_strings[-1], 'other')] = 'conf/other.yml'
        elif '-E default' in (action.help or ''):
            found[(action.option_strings[-1],)] = 'conf/default.yml'
    return found


class Installation:
    """A folder with the server and the plugin `demo` in it, which becomes the current one."""

    def __init__(self, folder, monkeypatch, live=ALL_LIVE, chosen=False, options=()):
        self.folder, self.monkeypatch, self.options, self.path = folder, monkeypatch, options, _starts()[options]
        for name in ('conf', 'data', 'static'):
            (folder / name).mkdir(parents=True)
        for name in ('default', 'agents', 'payloads'):
            shutil.copy(ROOT / 'conf' / (name + '.yml'), folder / 'conf')
        config = yaml.safe_load((folder / 'conf' / 'default.yml').read_text())
        config.update(host='127.0.0.1', port=0, exfil_dir='exfil', reports_dir='reports', requirements={}, plugins=['demo'] if chosen else [])
        (folder / self.path).write_text(yaml.safe_dump(config))
        for path, text in {'hook.py': HOOK % (live,), **FILES}.items():
            file = folder / 'plugins' / 'demo' / path
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(text)

    @staticmethod
    def _look():
        """What the server holds and serves."""
        app_svc, ram = BaseService.get_service('app_svc'), BaseService.get_service('data_svc').ram
        plugin, = [plugin for plugin in ram['plugins'] if plugin.name == 'demo']
        return dict(
            plugin=(plugin.enabled, plugin.state, plugin.enabled_next_start),
            objects={kind: sorted('%s %s' % (type(obj).__name__, obj.display.get('name')) for obj in objects) for kind, objects in ram.items()},
            pages=sorted(route.resource.canonical for route in app_svc.plugin_routes),
            payloads={section: sorted(entries or ()) for section, entries in BaseWorld.get_config(name='payloads').items()},
        )

    def run(self, use=None, killed=False):
        """Starts the server, calls `use` with a client session and stops it. A server that is killed saves nothing more. Returns
        what `use` returns, or without it what the server had when it was ready."""
        addresses, start, tasks, files = [], web.TCPSite.start, [], self.folder.parent / 'files'

        async def note_address(site):
            await start(site)
            addresses.append(site._server.sockets[0].getsockname())

        async def work():
            try:
                for task in asyncio.all_tasks():
                    if task.get_coro().__qualname__ == '%s.%s' % (DataService.__name__, DataService._load.__name__):
                        await task  # the files are read beside the start
                found = self._look()
                if use:
                    async with aiohttp.ClientSession('http://%s:%s' % addresses[0], headers=KEY) as session:
                        found = await use(session)
                if killed:
                    shutil.copytree(self.folder, files)
                return found
            finally:
                asyncio.get_event_loop().call_soon(stop)

        def stop():
            raise KeyboardInterrupt

        def when_ready():
            tasks.append(asyncio.get_event_loop().create_task(work()))

        BaseService._services.clear()
        BaseWorld.clear_config()
        for name in [name for name in sys.modules if name.split('.')[0] == 'plugins']:
            del sys.modules[name]
        with self.monkeypatch.context() as patch:
            patch.chdir(self.folder)
            patch.setattr(sys, 'argv', ['server.py', *self.options])
            patch.setattr(sys, 'path', [str(self.folder), *sys.path])
            patch.setattr('app.ascii_banner.print_rich_banner', when_ready)
            patch.setattr(web.TCPSite, 'start', note_address)
            patch.setattr(AppService, 'register_contacts', mock.AsyncMock())
            patch.setattr(EventService, 'fire_event', mock.AsyncMock())
            for target, name in ((signal, 'signal'), (logging, 'captureWarnings'), (logging.Logger, 'setLevel')):
                patch.setattr(target, name, mock.Mock())  # they would outlast the test
            with contextlib.suppress(KeyboardInterrupt):
                runpy.run_path(str(ROOT / 'server.py'), run_name='__main__')
        assert tasks, 'the server was not ready'
        if killed:
            shutil.rmtree(self.folder)
            files.rename(self.folder)
        return tasks[0].result()


@pytest.fixture(scope='module')
def install(tmp_path_factory):
    """Makes an Installation in a new folder. Everything that its server changes in this process is put back."""
    key, policy, modules = Fernet(Fernet.generate_key()), asyncio.get_event_loop_policy(), dict(sys.modules)
    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setattr('app.utility.config_util.PasswordHasher', partial(PasswordHasher, time_cost=1, memory_cost=8, parallelism=1))
        monkeypatch.setattr(FileSvc, '_get_encryptor', lambda self: key)  # each takes a second
        monkeypatch.setattr(BaseService, '_services', {})
        monkeypatch.setattr(BaseWorld, '_app_configuration', {})
        asyncio.set_event_loop_policy(type(policy)())
        try:
            yield lambda **kwargs: Installation(tmp_path_factory.mktemp('server') / 'caldera', monkeypatch, **kwargs)
        finally:
            asyncio.set_event_loop_policy(policy)
            for name in [name for name in sys.modules if name.split('.')[0] == 'plugins']:
                del sys.modules[name]
            sys.modules.update({name: module for name, module in modules.items() if name.split('.')[0] == 'plugins'})


@pytest.fixture(scope='module')
def new_server(install):
    """What a new server has that finds the plugin turned on or off in its settings file."""
    return {chosen: install(chosen=chosen).run() for chosen in (False, True)}


def _changes():
    """Every request that changes a plugin, as the running server has it: [(method, path, body, the choice it makes)]."""
    routes = {(route.method, route.resource.canonical) for route in BaseService.get_service('app_svc').application.router.routes()
              if re.search('/plugins(/|$)', route.resource.canonical) and route.method not in ('GET', 'HEAD', 'OPTIONS')}
    found = [(method, path.replace('{name}', 'demo'), body, choice) for method, path in sorted(routes)
             for body, choice in ([({}, None)] if path.endswith('/reload') else [(dict(enabled=choice), choice) for choice in (False, True)])]
    assert len(found) >= 3, found
    return found


def test_the_subjects_are_found(new_server):
    assert len(_starts()) >= 3 and len(LIVE_LINES) >= 8
    off, on = new_server[False], new_server[True]
    assert (off['plugin'], on['plugin']) == ((False, 'off', False), (True, 'on', True))
    kinds = {kind for kind in on['objects'] if on['objects'][kind] != off['objects'][kind]}
    assert kinds == set(on['objects']) - MADE_BY_USERS - {'plugins'}, 'Give the plugin of this test an object of each kind.'
    assert off['pages'] == [] != on['pages'] and off['payloads'] != on['payloads']


async def _make_change(session, number, was):
    """Sends the request with this number. Returns the request, the choice that the next start has to find, and how many
    requests there are."""
    requests = _changes()
    method, path, body, choice = requests[number]
    async with session.request(method, path, json=body) as answer:
        content = await answer.json()
        request = method, path, str(body), answer.status
    if answer.status != 200:
        return request, was, len(requests)
    expected = was if choice is None else choice
    assert (content['saved'], content['enabled_next_start']) == (True, expected)
    assert bool(content['reasons']) == (content['state'] == 'needs_restart'), content
    return request, expected, len(requests)


@pytest.mark.parametrize('killed', [False, True], ids=['stopped', 'killed'])
@pytest.mark.parametrize('chosen', [False, True], ids=['was-off', 'was-on'])
@pytest.mark.parametrize('live, options', [*((line, ()) for line in LIVE_LINES), *((ALL_LIVE, options) for options in _starts() if options)],
                         ids=lambda value: ' '.join(value) or 'none')
def test_the_next_start_does_what_was_chosen(install, new_server, live, options, chosen, killed):
    number, tried, wrong = 0, 1, {}
    while number < tried:
        installation = install(live=live, chosen=chosen, options=options)
        request, expected, tried = installation.run(partial(_make_change, number=number, was=chosen), killed)
        seen = installation.run()
        different = {part: (seen[part], new_server[expected][part]) for part in seen if seen[part] != new_server[expected][part]}
        # The server could not take the plugin away itself before it saved its state
        known = chosen and not expected and not killed and 'off' not in Plugin.read_live(live)
        if set(different) != (STAY_AFTER_A_RESTART if known else set()):
            wrong[request] = different
        number += 1
    assert wrong == {}


def test_every_service_of_core_is_known_as_one(install):
    """A plugin that replaces a service of core cannot be turned off. The service for plugins has to know all of them."""
    found, unknown = [], []

    async def replace(session):
        services, plugin_svc = BaseService.get_services(), BaseService.get_service('plugin_svc')
        plugin, = BaseService.get_service('data_svc').ram['plugins']
        its_own = type('Service', (), dict(__module__='plugins.demo.hook'))()
        for name, service in list(services.items()):
            if type(service).__module__.startswith('app.'):
                found.append(name)
                services[name] = its_own
                try:
                    if not plugin_svc._replaced_core_services(plugin):
                        unknown.append(name)
                finally:
                    services[name] = service
    install(chosen=True).run(replace)
    assert len(found) >= 11, found
    assert unknown == []
