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
"""Each start option leaves a server that answers as usual, also when the web interface is built already.

server.py runs here from its first line until it has stopped again, in a new folder. It opens one port that is free, npm is
a stand-in, and of the contacts only the one that uses the port of the web pages runs. The options are found in the parser
of server.py."""

import asyncio
import base64
import contextlib
import json
import logging
import runpy
import signal
import subprocess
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
from app.contacts.contact_http import Contact
from app.service.app_svc import AppService
from app.service.event_svc import EventService
from app.service.file_svc import FileSvc
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld

ROOT = Path(server.__file__).resolve().parent
MAGMA = Path(server.MAGMA_PATH)
VALUES = dict(environment='default', plugins='example', uiDevHost='localhost')  # of the options that take any value


def _options():
    """Each start option, with a value if it needs one, and none."""
    found = [()]
    for action in server._get_parser()._actions:
        if action.dest != 'help':
            value = action.choices[0] if action.choices else VALUES.get(action.dest)
            assert action.nargs == 0 or value, 'the option %s needs a line in VALUES' % action.dest
            found.append((action.option_strings[-1], *([] if action.nargs == 0 else [value])))
    return found


class Installation:
    """A folder with the server in it, which is the current one."""

    def __init__(self, monkeypatch):
        self.monkeypatch = monkeypatch
        self.answers, self.npm = {}, []  # of the last run
        for name in ('conf', 'data', 'plugins', 'static'):
            Path(name).mkdir()
        for path in (ROOT / 'conf').glob('*.yml'):
            if path.name in ('default.yml', 'agents.yml', 'payloads.yml'):
                Path('conf', path.name).write_text(path.read_text())
        self._add_plugin(Path('plugins/example'))
        config = yaml.safe_load(Path('conf/default.yml').read_text())
        config.update(host='127.0.0.1', port=0, exfil_dir='exfil', reports_dir='reports', requirements={})
        Path('conf/default.yml').write_text(yaml.safe_dump(config))

    def use_shipped_settings(self):
        """Without an option too. Else the first start makes up passwords and keys."""
        Path('conf/local.yml').write_text(Path('conf/default.yml').read_text())

    @staticmethod
    def _add_plugin(folder):
        folder.mkdir()
        (folder / 'hook.py').write_text("description = ''\naddress = None\n\n\nasync def enable(services):\n    pass\n")

    def add_interface(self):
        self._add_plugin(MAGMA)

    def _build(self, command, **kwargs):
        self.npm.append(command)
        if command[-1] == 'build':
            (MAGMA / 'dist' / 'assets').mkdir(parents=True, exist_ok=True)
            (MAGMA / 'dist' / 'index.html').write_text('the page')
            (MAGMA / 'dist' / 'assets' / 'page.js').write_text('')

    async def _dev_server(self, *command, **kwargs):
        self.npm.append(list(command))
        return mock.Mock(pid=1)

    async def _ask(self, address):
        """What an agent, a browser and a program get: status, whether it is the expected text, who may read it"""
        beacon = base64.b64encode(json.dumps(dict(paw='agent', platform='linux', executors=['sh'])).encode())
        requests = dict(agent=('POST', '/beacon', beacon), page=('GET', '/', None), api=('GET', '/api/v2/health', None),
                        docs=('GET', '/api/docs/swagger.json', None), nothing=('GET', '/api/v2/nothing', None))
        self.answers = {}
        async with aiohttp.ClientSession('http://%s:%s' % address, timeout=aiohttp.ClientTimeout(60)) as session:
            for name, (method, path, data) in requests.items():
                try:
                    async with session.request(method, path, data=data, headers=dict(KEY='ADMIN123')) as answer:
                        await answer.read()
                        self.answers[name] = answer.status, answer.headers.get('Access-Control-Allow-Origin')
                except aiohttp.ClientError as error:
                    self.answers[name] = repr(error), None

    def run(self, *options):
        """Starts the server, asks it something and stops it."""
        addresses, start, tasks = [], web.TCPSite.start, []

        async def note_address(site):
            await start(site)
            addresses.append(site._server.sockets[0].getsockname())

        async def register_contacts(app_svc):
            await app_svc.get_service('contact_svc').register_contact(Contact(app_svc.get_services()))

        async def use():
            try:
                await self._ask(addresses[0])
            finally:
                asyncio.get_event_loop().call_soon(stop)

        def stop():
            raise KeyboardInterrupt

        def when_ready():
            tasks.append(asyncio.get_event_loop().create_task(use()))

        self.npm.clear()
        BaseService._services.clear()
        BaseWorld.clear_config()
        with self.monkeypatch.context() as patch:
            patch.setattr(sys, 'argv', ['server.py', *options])
            patch.setattr(sys, 'path', list(sys.path))
            patch.setattr('app.ascii_banner.print_rich_banner', when_ready)
            patch.setattr(web.TCPSite, 'start', note_address)
            patch.setattr(AppService, 'register_contacts', register_contacts)
            patch.setattr(EventService, 'fire_event', mock.AsyncMock())
            patch.setattr(subprocess, 'run', self._build)
            patch.setattr(asyncio, 'create_subprocess_exec', self._dev_server)
            for target, name in ((signal, 'signal'), (logging, 'captureWarnings'), (logging.Logger, 'setLevel')):
                patch.setattr(target, name, mock.Mock())  # they would outlast the test
            with contextlib.suppress(KeyboardInterrupt):
                runpy.run_path(str(ROOT / 'server.py'), run_name='__main__')
        assert tasks, 'the server was not ready'
        tasks[0].result()


@pytest.fixture
def installation(tmp_path, monkeypatch):
    key, policy = Fernet(Fernet.generate_key()), asyncio.get_event_loop_policy()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr('app.utility.config_util.PasswordHasher', partial(PasswordHasher, time_cost=1, memory_cost=8, parallelism=1))
    monkeypatch.setattr(FileSvc, '_get_encryptor', lambda self: key)  # each takes a second
    monkeypatch.setattr(BaseService, '_services', {})
    monkeypatch.setattr(BaseWorld, '_app_configuration', {})
    asyncio.set_event_loop_policy(type(policy)())
    modules = set(sys.modules)
    try:
        yield Installation(monkeypatch)
    finally:
        asyncio.set_event_loop_policy(policy)
        for name in [name for name in sys.modules if name.startswith('plugins.') and name not in modules]:
            del sys.modules[name]


def _statuses(answers):
    return {name: status for name, (status, _) in answers.items()}


class TestStartOptions:
    def test_the_options_are_found(self):
        assert len(_options()) >= 8 and ('--uidev', 'localhost') in _options()

    @pytest.mark.parametrize('options', _options(), ids=' '.join)
    def test_the_server_answers_as_without_the_option(self, installation, options):
        """First without the web interface, then with it, and once more when it may be built."""
        installation.use_shipped_settings()
        seen = []
        for step in ('no interface', 'interface', 'the same again'):
            if step == 'interface':
                installation.add_interface()
            installation.run(*options)
            with_option = _statuses(installation.answers)
            built = (MAGMA / 'dist').exists()
            installation.run()
            assert with_option == _statuses(installation.answers), step
            assert with_option['agent'] == 200 and with_option['nothing'] == 404
            assert not built or with_option['page'] == 200
            seen.append(built)
        assert seen[0] is False and seen[1] == seen[2]


class TestInterfaceDevelopment:
    def test_its_server_runs_at_each_start(self, installation):
        installation.use_shipped_settings()
        installation.add_interface()
        for commands in ([['npm', 'run', 'build'], ['npm', 'run', 'dev']], [['npm', 'run', 'dev']]):
            installation.run('--uidev', 'localhost')
            assert installation.npm == commands
            assert {origin for _, origin in installation.answers.values()} == {'http://localhost:3000'}

    def test_the_option_is_ignored_without_the_interface(self, installation):
        installation.run('--uidev', 'localhost')
        assert installation.npm == []
        assert {origin for _, origin in installation.answers.values()} == {None}
