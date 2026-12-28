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
"""Each start option does something and leaves a server that answers as usual, also when the web interface is built already,
and settings can be changed in the way that the server says.

server.py runs here from its first line until it has stopped again, in a new folder. It opens one port that is free, npm is
a stand-in, and of the contacts only the one that uses the port of the web pages runs. The options are found in the parser
of server.py and the settings in the file that the server names."""

import ast
import asyncio
import base64
import contextlib
import hashlib
import json
import logging
import os
import re
import runpy
import shutil
import signal
import subprocess
import sys
from functools import partial
from pathlib import Path
from unittest import mock

import aiohttp
import marshmallow as ma
import pytest
import yaml
from aiohttp import web
from argon2 import PasswordHasher
from cryptography.fernet import Fernet

import server
from app.api.v2.schemas.config_schemas import AgentConfigUpdateSchema
from app.contacts.contact_http import Contact
from app.service.app_svc import AppService
from app.service.event_svc import EventService
from app.service.file_svc import FileSvc
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld
from app.utility.config_util import ADDED_AGENT_SETTINGS, verify_hash

ROOT = Path(server.__file__).resolve().parent
MAGMA = Path(server.MAGMA_PATH)
RUN = subprocess.run
VALUES = dict(environment='default', plugins='example', uiDevHost='localhost')  # of the options that take any value
# Settings that this test cannot change: the first two take a free port, the next two are needed to read what was saved before,
# the last one has to name a module.
FIXED = {'host', 'port', 'encryption_key', 'crypt_salt', 'auth.login.handler.module'}

LAST_RELEASE_AGENT_SETTINGS = {'bootstrap_abilities', 'deployments', 'implant_name', 'sleep_max', 'sleep_min', 'untrusted_timer', 'watchdog'}  # conf/agents.yml of 5.3.0


def _options():
    """Each start option, with a value if it needs one, and none."""
    found = [()]
    for action in server._get_parser()._actions:
        if action.dest != 'help':
            value = next((choice for choice in action.choices or () if choice != action.default), VALUES.get(action.dest))
            assert action.nargs == 0 or value, 'the option %s needs a line in VALUES' % action.dest
            found.append((action.option_strings[-1], *([] if action.nargs == 0 else [value])))
    return found


class Installation:
    """A folder with the server in it, which is the current one."""

    def __init__(self, monkeypatch):
        self.monkeypatch = monkeypatch
        self.answers, self.texts, self.settings, self.npm, self.effects = {}, {}, {}, [], {}  # of the last run
        for name in ('conf', 'data', 'plugins', 'static'):
            Path(name).mkdir()
        for path in (ROOT / 'conf').glob('*.yml'):
            if path.name in ('default.yml', 'agents.yml', 'payloads.yml'):
                Path('conf', path.name).write_text(path.read_text())
        for name in ('example', 'other'):
            self._add_plugin(Path('plugins', name))
        config = yaml.safe_load(Path('conf/default.yml').read_text())
        config.update(host='127.0.0.1', port=0, exfil_dir='exfil', reports_dir='reports', requirements={})
        Path('conf/default.yml').write_text(yaml.safe_dump(config))

    def use_shipped_settings(self):
        """Without an option too. Else the first start makes up passwords and keys. One setting tells the two files apart."""
        config = yaml.safe_load(Path('conf/default.yml').read_text())
        Path('conf/local.yml').write_text(yaml.safe_dump({**config, 'reports_dir': 'local reports'}))

    @staticmethod
    def _add_plugin(folder):
        folder.mkdir()
        (folder / 'hook.py').write_text("description = ''\naddress = None\n\n\nasync def enable(services):\n    pass\n")

    def add_interface(self):
        self._add_plugin(MAGMA)

    def _build(self, command, **kwargs):
        if command[0] == 'git':
            return RUN(command, **kwargs)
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
        requests = dict(plugins=('GET', '/api/v2/plugins', None), agents=('GET', '/api/v2/agents', None),  # before the new agent
                        agent=('POST', '/beacon', beacon), page=('GET', '/', None), api=('GET', '/api/v2/health', None),
                        docs=('GET', '/api/docs/swagger.json', None), nothing=('GET', '/api/v2/nothing', None),
                        deploy=('GET', '/api/v2/deploy_commands', None))
        self.answers, texts = {}, {}
        async with aiohttp.ClientSession('http://%s:%s' % address, timeout=aiohttp.ClientTimeout(60)) as session:
            for name, (method, path, data) in requests.items():
                try:
                    async with session.request(method, path, data=data, headers=dict(KEY='ADMIN123')) as answer:
                        texts[name] = await answer.text()
                        self.answers[name] = answer.status, answer.headers.get('Access-Control-Allow-Origin')
                except aiohttp.ClientError as error:
                    self.answers[name] = repr(error), None
        return texts

    def _note_effects(self, texts, log_level):
        """What an option can change, seen from outside. The status of an answer is no effect: a broken server has one too."""
        plugins, agents = (sorted(found[key] for found in json.loads(texts[name])) if self.answers[name][0] == 200 else None
                           for name, key in (('plugins', 'name'), ('agents', 'paw')))
        self.effects = dict(plugins=plugins, saved_agents=agents, settings_file=self.settings['reports_dir'], log_level=log_level,
                            npm=list(self.npm), page_may_come_from=sorted({origin for _, origin in self.answers.values() if origin}))

    def run(self, *options, meanwhile=None):
        """Starts the server, asks it something, calls meanwhile and stops it."""
        addresses, start, tasks, set_up_log = [], web.TCPSite.start, [], mock.Mock()

        async def note_address(site):
            await start(site)
            addresses.append(site._server.sockets[0].getsockname())

        async def register_contacts(app_svc):
            await app_svc.get_service('contact_svc').register_contact(Contact(app_svc.get_services()))

        async def use():
            try:
                self.texts = texts = await self._ask(addresses[0])
                self.settings = dict(BaseWorld.get_config())
                self._note_effects(texts, set_up_log.call_args.kwargs['level'])
                if meanwhile:
                    meanwhile()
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
            patch.setattr(logging, 'basicConfig', set_up_log)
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
    def test_the_option_has_an_effect_and_the_server_answers_as_without_it(self, installation, caplog, options):
        """First without the web interface, then with it, and then with it built. Only without it an option may have no effect,
        if the server says so. The start without any option shows that nothing else makes the difference."""
        installation.use_shipped_settings()
        installation.run()  # so that each start below finds a saved state
        seen = []
        for step in ('no interface', 'interface', 'built interface'):
            if step == 'interface':
                installation.add_interface()
            elif step == 'built interface':
                installation._build(['npm', 'run', 'build'])
            caplog.clear()
            installation.run(*options)
            with_option, effects = _statuses(installation.answers), installation.effects
            told = [record for record in caplog.records if options and '`%s` flag was supplied' % options[0] in record.getMessage()]
            built = (MAGMA / 'dist').exists()
            installation.run()
            assert with_option == _statuses(installation.answers), step
            assert (effects != installation.effects) == bool(options) or (told and step == 'no interface'), (step, effects)
            assert with_option['agent'] == 200 and with_option['nothing'] == 404
            assert not built or with_option['page'] == 200
            seen.append(built)
        assert seen[0] is False and seen[2] is True


class TestAfterAnUpdate:
    """What the update has left as it was is named at the start, and nothing is named at any other start."""

    @staticmethod
    def _errors(installation, caplog, *options):
        caplog.clear()
        installation.run(*options)
        assert installation.answers['agent'][0] == 200
        return [record.getMessage() for record in caplog.records if record.levelno >= logging.ERROR]

    @pytest.mark.parametrize('options', _options(), ids=' '.join)
    def test_nothing_is_named_in_a_new_installation(self, installation, caplog, options):
        installation.use_shipped_settings()
        installation.add_interface()
        shutil.copy(ROOT / 'requirements.txt', '.')
        for _ in range(2):
            assert self._errors(installation, caplog, *options) == []

    def test_old_web_pages(self, installation, caplog):
        installation.use_shipped_settings()
        installation.add_interface()
        for option in ('--uidev', 'localhost'), ('--build',):  # both build the pages
            shutil.rmtree(MAGMA / 'dist', ignore_errors=True)
            assert self._errors(installation, caplog, *option) == self._errors(installation, caplog) == []
            assert (MAGMA / 'dist').is_dir()
            (MAGMA / 'index.html').write_text('changed with ' + option[0])
            os.utime(MAGMA / 'index.html', (0, 0))  # so that only what the server has noted tells
            for _ in range(2):
                error, = self._errors(installation, caplog)
                assert 'magma' in error and '--build' in error
            assert self._errors(installation, caplog, '--uidev', 'localhost') == []
        assert self._errors(installation, caplog, '--build') == self._errors(installation, caplog) == []

    def test_the_server_runs_if_it_cannot_note_what_the_pages_are_built_from(self, installation, caplog, monkeypatch):
        installation.use_shipped_settings()
        installation.add_interface()
        monkeypatch.setattr('app.utility.doctor.PAGES_BUILT_FROM', MAGMA / 'no folder' / 'built-from.json')
        assert self._errors(installation, caplog, '--build') == []
        assert installation.answers['page'][0] == 200

    @pytest.mark.skipif(not shutil.which('git'), reason='git is not installed')
    def test_an_old_plugin(self, installation, caplog):
        installation.use_shipped_settings()
        git = ['git', '-C', 'plugins/example', '-c', 'user.name=test', '-c', 'user.email=test@example.invalid', '-c', 'commit.gpgsign=false']
        RUN([*git, 'init', '-q'], check=True)
        for _ in range(2):
            RUN([*git, 'commit', '-q', '--allow-empty', '-m', 'change'], check=True)
        needed = RUN([*git, 'rev-parse', 'HEAD'], check=True, capture_output=True, text=True).stdout.strip()
        Path('plugin-revisions.txt').write_text('# folder commit repository\nplugins/example %s https://example.invalid\n' % needed)
        assert self._errors(installation, caplog) == []
        RUN([*git, 'reset', '-q', '--hard', 'HEAD~'], check=True)
        error, = self._errors(installation, caplog)
        assert 'example' in error and 'other' not in error and 'README.md' in error

    def test_an_old_package(self, installation, caplog):
        installation.use_shipped_settings()
        Path('requirements.txt').write_text('PyYAML==9999\npytest>=1\n')
        error, = self._errors(installation, caplog)
        assert 'PyYAML' in error and 'pytest' not in error and 'pip install -r requirements.txt' in error

    def test_the_server_cannot_be_loaded(self, installation, monkeypatch, capsys):
        """With an old package that is the reason most often. Without one, the error is shown as it is."""
        nodes = [node for node in ast.walk(ast.parse((ROOT / 'server.py').read_text())) if isinstance(node, (ast.Import, ast.ImportFrom))]
        names = {name for node in nodes for name in ([node.module] if isinstance(node, ast.ImportFrom) else [alias.name for alias in node.names])}
        names = sorted(name for name in names if name.partition('.')[0] not in sys.stdlib_module_names and name != 'app' and name != 'app.utility')
        assert len(names) >= 30
        for name in names:
            with monkeypatch.context() as patch:
                patch.setitem(sys.modules, name, None)
                for requirement, error in (('PyYAML>=1', ModuleNotFoundError), ('PyYAML==9999', SystemExit)):
                    Path('requirements.txt').write_text(requirement)
                    with pytest.raises(error) as raised:
                        installation.run()
                assert 'PyYAML' in raised.value.code and 'pip install -r requirements.txt' in raised.value.code
                assert name in capsys.readouterr().err


def _get_own_encryptor(file_svc):
    """The key follows from the settings, as in the server, but without the time that this takes there."""
    settings = '%s %s' % (file_svc.get_config('crypt_salt'), file_svc.get_config('encryption_key'))
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(settings.encode()).digest()))


class TestAnotherOption:
    ENCRYPTED = {('--insecure',), ('--environment', 'default')}  # with settings, and so with a key, of their own

    @pytest.mark.parametrize('option', _options()[1:], ids=' '.join)
    def test_the_option_can_be_left_out_at_the_next_start(self, installation, monkeypatch, capsys, caplog, option):
        """If that start cannot read the saved data, it names an option that helps. The passwords and keys it shows are valid then."""
        monkeypatch.setattr(FileSvc, '_get_encryptor', _get_own_encryptor)
        installation.run(*option)
        helped = False
        try:
            installation.run()
        except SystemExit:
            [advice] = [line for line in caplog.text.splitlines() if option[0] in line and ' before' in line]
            [other] = set(re.findall(r'--\w+', advice)) - {name for names in self.ENCRYPTED for name in names}
            installation.run(other)
            helped = True
        assert installation.answers['agent'][0] == 200
        assert helped == (option in self.ENCRYPTED)
        shown = capsys.readouterr().out.split()
        secrets = [installation.settings[name] for name in ('api_key_red', 'api_key_blue')]
        secrets += [value for users in installation.settings['users'].values() for value in users.values()]
        assert len(secrets) >= 4 and all(any(verify_hash(secret, word) for word in shown) for secret in secrets)


class TestInterfaceDevelopment:
    def test_its_server_runs_at_each_start(self, installation):
        installation.use_shipped_settings()
        installation.add_interface()
        for commands in ([['npm', 'run', 'build'], ['npm', 'run', 'dev']], [['npm', 'run', 'dev']]):
            installation.run('--uidev', 'localhost')
            assert installation.npm == commands
            assert {origin for _, origin in installation.answers.values()} == {'http://localhost:3000'}

    def test_its_pages_can_send_changes(self, installation, monkeypatch):
        """With the login of a user, from the address that may read the answers and from no other one."""
        installation.use_shipped_settings()
        installation.add_interface()
        ask, statuses = installation._ask, {}

        async def ask_as_a_page(address):
            texts = await ask(address)
            allowed = installation.answers['api'][1]
            jar = aiohttp.CookieJar(unsafe=True)  # unsafe: for an address without a name
            async with aiohttp.ClientSession('http://%s:%s' % address, cookie_jar=jar, timeout=aiohttp.ClientTimeout(60)) as session:
                await session.post('/enter', data=dict(username='admin', password='admin'), allow_redirects=False)
                for origin in (allowed, allowed + '1'):
                    change = session.patch('/api/v2/config/main', json=dict(prop='ability_refresh', value='60'), headers=dict(Origin=origin))
                    async with change as answer:
                        statuses[origin] = answer.status
            return texts

        monkeypatch.setattr(installation, '_ask', ask_as_a_page)
        installation.run('--uidev', 'localhost')
        assert statuses == {'http://localhost:3000': 200, 'http://localhost:30001': 403}

    def test_the_interface_is_built_at_each_start_with_build(self, installation):
        installation.use_shipped_settings()
        installation.add_interface()
        for _ in range(2):
            installation.run('--build')
            assert installation.npm == [['npm', 'install'], ['npm', 'run', 'build']]

    def test_both_sides_name_the_same_addresses(self, installation):
        """The command that starts the development server holds its port, the shipped settings hold the port of the Caldera server."""
        if not (ROOT / MAGMA / 'package.json').exists():
            pytest.skip('This checkout has no web interface')
        found = re.findall(r'--port (\d+)', json.loads((ROOT / MAGMA / 'package.json').read_text())['scripts']['dev'])
        assert len(found) == 1, 'The web interface names no port for its development server'
        [pages], server_port = found, str(yaml.safe_load((ROOT / 'conf/default.yml').read_text())['port'])
        installation.use_shipped_settings()
        installation.add_interface()
        installation.run('--uidev', 'localhost')
        assert {origin for _, origin in installation.answers.values()} == {'http://localhost:' + pages}
        named = {'README.md': {pages, server_port}, MAGMA / 'README.md': {pages, server_port}, MAGMA / 'vite.config.js': {server_port}}
        for path, ports in named.items():
            assert set(re.findall(r'http://(?:localhost|127\.0\.0\.1):(\d+)', (ROOT / path).read_text())) == ports, path

    def test_the_server_runs_without_npm(self, installation, monkeypatch):
        installation.use_shipped_settings()
        installation.add_interface()
        installation._build(['npm', 'run', 'build'])
        monkeypatch.setattr(installation, '_dev_server', mock.AsyncMock(side_effect=FileNotFoundError('npm')))
        installation.run('--uidev', 'localhost')
        assert installation.answers['agent'][0] == installation.answers['page'][0] == 200

    def test_the_option_is_ignored_without_the_interface(self, installation):
        installation.run('--uidev', 'localhost')
        assert installation.npm == []
        assert {origin for _, origin in installation.answers.values()} == {None}


def _other(value):
    """Another value of the same type. For a password or key that is stored as a hash it is a plain text."""
    if isinstance(value, dict):
        return {key: _other(part) for key, part in value.items()} or {'other': {}}
    if str(value).startswith('$argon2'):
        return 'another one'
    return value + (['other'] if isinstance(value, list) else 'x' if isinstance(value, str) else 1)


def _is(value, expected):
    if isinstance(expected, dict):
        return value.keys() == expected.keys() and all(_is(value[key], expected[key]) for key in expected)
    return value == expected or verify_hash(value, expected)


class TestChangedSettings:
    def test_settings_are_changed_as_the_server_says(self, installation, capsys):
        """The first start says what to do. That is done here, step by step, with every setting in the file."""
        installation.run()
        [advice] = [line for line in capsys.readouterr().out.splitlines() if line.startswith('To modify')]
        [path] = map(Path, re.findall(r'conf/\w+\.yml', advice))
        steps = re.findall(r'\b(stop|edit|restart|start)\b', advice.lower())
        assert 'edit' in steps and steps[-1] in ('start', 'restart')
        expected = {}

        def edit():
            config = yaml.safe_load(path.read_text())
            expected.update({name: _other(value) for name, value in config.items() if name not in FIXED})
            path.write_text(yaml.safe_dump({**config, **expected}))

        while_it_runs = 'stop' not in steps[:steps.index('edit')]
        installation.run(meanwhile=edit if while_it_runs else None)
        if not while_it_runs:
            edit()
        installation.run()
        assert len(expected) >= 25 and expected.keys() | FIXED == yaml.safe_load(Path('conf/default.yml').read_text()).keys()
        for settings in (installation.settings, yaml.safe_load(path.read_text())):
            assert [name for name in expected if not _is(settings.get(name), expected[name])] == []

    def test_a_name_for_agents_that_is_not_plain_is_named_at_the_start(self, installation, caplog):
        """And it stays as it is, also in the file that the server writes when it stops. The names are the texts that the API takes."""
        installation.use_shipped_settings()
        path = Path('conf/agents.yml')
        shipped = yaml.safe_load(path.read_text())
        names = [name for name, field in AgentConfigUpdateSchema().fields.items() if isinstance(field, ma.fields.String)]
        assert len(names) >= 2
        for changed in ({}, *({name: 'my agent'} for name in names), dict.fromkeys(names, 386)):
            path.write_text(yaml.safe_dump({**shipped, **changed}))
            caplog.clear()
            installation.run()
            warnings = [record.getMessage() for record in caplog.records if record.levelno >= logging.WARNING]
            assert sorted(name for name in shipped for line in warnings if name in line) == sorted(changed)
            assert yaml.safe_load(path.read_text()) == BaseWorld.get_config(name='agents') == {**shipped, **changed}

    @pytest.mark.parametrize('text', ['', '# comments only\n', '---\n# comments only\n'])
    def test_the_server_runs_without_a_setting_for_agents(self, installation, text):
        """One that is saved then is there at the next start."""
        installation.use_shipped_settings()
        path = Path('conf/agents.yml')
        path.write_text(text)
        installation.run(meanwhile=lambda: BaseWorld.set_config('agents', 'untrusted_timer', 5))
        assert _statuses(installation.answers)['agent'] == _statuses(installation.answers)['deploy'] == 200
        installation.run()
        assert BaseWorld.get_config(name='agents') == yaml.safe_load(path.read_text()) == {**ADDED_AGENT_SETTINGS, 'untrusted_timer': 5}

    def test_every_new_setting_for_agents_is_there_after_an_update(self, installation):
        """With the file of the last release in the place of the shipped one, each setting has its shipped value, also in the commands that start an agent."""
        installation.use_shipped_settings()
        path = Path('conf/agents.yml')
        shipped = yaml.safe_load(path.read_text())
        path.write_text(yaml.safe_dump({name: value for name, value in shipped.items() if name in LAST_RELEASE_AGENT_SETTINGS}))
        installation.run()
        assert BaseWorld.get_config(name='agents') == shipped
        fields = json.loads(installation.texts['deploy'])['app_config']
        assert {name: fields.get('agents.%s' % name) for name in shipped} == shipped
