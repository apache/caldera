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

"""An agent is answered whatever a setting holds: its first beacon, the one that brings a result and a later one. A setting
that the server cannot use is named in the log, once and not at every beacon.

The settings are found by watching the server while it answers over HTTP, so one that is read there in the future is tested
without a change here."""

import asyncio
import json
import logging
from base64 import b64decode, b64encode
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest
from cryptography.fernet import Fernet

import app
from app.contacts.contact_http import Contact
from app.objects.c_ability import Ability
from app.objects.c_obfuscator import Obfuscator
from app.objects.c_operation import Operation
from app.objects.secondclass.c_executor import Executor
from app.objects.secondclass.c_link import Link
from app.service.app_svc import AppService
from app.service.contact_svc import ContactService
from app.service.data_svc import DataService
from app.service.file_svc import FileSvc
from app.service.knowledge_svc import KnowledgeService
from app.service.learning_svc import LearningService
from app.service.rest_svc import RestService
from app.utility.base_service import BaseService
from app.utility.base_world import SECONDS, BaseWorld

CONF = Path(app.__file__).resolve().parents[1] / 'conf'
FILES = dict(main='default.yml', agents='agents.yml', payloads='payloads.yml')
ODD = ('', ' ', 'often', '[/x]', '5', 0, -1, 2.5, float('nan'), True, None, 10 ** 400, ['x'], {'x': 5})
NO_SETTINGS = (None, {}, ['x'], 'x')  # what a file can hold instead of settings; the first one if it has only comments
ABILITIES = ('bootstrap_abilities', 'deadman_abilities')
TIMES = tuple(name for name in BaseWorld.strip_yml(CONF / FILES['agents'])[0] if name in SECONDS)


class Server:
    """The services that answer an agent, with the shipped settings and with one operation. Events go nowhere."""

    def __init__(self, setting=None, value=None):
        """The setting is (its file, its name), or (its file, None) for all that the file holds."""
        self.read = set()  # while an agent is answered: each setting, and (its file, None) when all of them were asked for
        self._answering = False
        for name, file in FILES.items():
            settings = BaseWorld.strip_yml(CONF / file)[0]
            if name == 'agents':
                settings.update(dict.fromkeys(ABILITIES, ['example']))
            if setting == (name, None):
                settings = value
            elif setting and setting[0] == name:
                settings[setting[1]] = value
            BaseWorld.apply_config(name, settings)
        AppService(None)
        for service in (DataService, KnowledgeService, ContactService, FileSvc, LearningService, RestService):
            service()
        self.services = BaseService.get_services()
        self.services['event_svc'] = SimpleNamespace(fire_event=self._fire_event)
        self.ram = self.services['data_svc'].ram

    async def _fire_event(self, exchange=None, queue=None, **values):
        json.dumps(values)

    async def _beacon(self, paw, **more):
        """What the agent gets, None if its beacon is refused."""
        beacon = dict(paw=paw, platform='linux', executors=['sh'], server='http://localhost:8888', group='red', deadman_enabled=True, **more)
        request = SimpleNamespace(read=mock.AsyncMock(return_value=b64encode(json.dumps(beacon).encode())))
        self._answering = True
        try:
            answer = await Contact(self.services)._beacon(request)
        finally:
            self._answering = False
        return json.loads(b64decode(answer.text)) if answer.status == 200 else None

    def get_config(self, real, prop=None, name=None):
        if self._answering:
            self.read.add((name or 'main', prop))
        return real(prop, name)

    async def serve(self):
        """Two new agents, one after the other -> what they get: {(paw, beacon): answer}."""
        ability = Ability(ability_id='example', name='example', executors=[Executor('sh', 'linux', command='echo #{app.contact.http}')])
        link = Link(id='example', command=BaseWorld.encode_string('ls'), paw='one', ability=ability, executor=next(ability.executors))
        operation = Operation(name='example', group='red', state='running')
        operation.chain.append(link)
        self.ram['abilities'].append(ability)
        self.ram['operations'].append(operation)
        self.ram['obfuscators'].append(Obfuscator(name='plain-text', description='', module='app.obfuscators.plain_text'))
        result = dict(id=link.id, output=BaseWorld.encode_string('10.0.0.1'), stderr='', exit_code='0', status='0', pid='1')
        answers = {(paw, what): await self._beacon(paw, **more) for paw in ('one', 'two') for what, more in
                   (('first', {}), ('result', dict(results=[result])), ('later', {}))}
        await asyncio.gather(*(asyncio.all_tasks() - {asyncio.current_task()}))  # the output of the command is read after the answer
        answers['one', 'its kept result'] = link.finish and link.status == link.states['SUCCESS'] and link.output
        return answers


@pytest.fixture
def serve(tmp_path, monkeypatch, caplog):
    """Serves two agents with one setting changed -> (the server, their answers, the warnings and errors)."""
    async def _serve(setting=None, value=None):
        caplog.clear()
        monkeypatch.setattr(BaseService, '_services', {})
        monkeypatch.setattr(BaseWorld, '_unusable_settings', {})
        server = Server(setting, value)
        with mock.patch.object(BaseWorld, 'get_config', staticmethod(lambda *args, **kwargs: server.get_config(real_config, *args, **kwargs))):
            answers = await server.serve()
        return server, answers, [record.getMessage() for record in caplog.records if record.levelno >= logging.WARNING and record.name != 'asyncio']

    real_config, key = BaseWorld.get_config, Fernet(Fernet.generate_key())
    monkeypatch.chdir(tmp_path)
    (tmp_path / 'data' / 'results').mkdir(parents=True)
    monkeypatch.setattr(BaseWorld, '_app_configuration', {})
    monkeypatch.setattr(FileSvc, '_get_encryptor', lambda file_svc: key)  # to make one from the settings takes long
    return _serve


async def _find_settings(serve):
    """The settings that the server reads while it answers an agent: {(file, name)}."""
    server, answers, logged = await serve()
    assert all(answers.values()) and not logged
    return {(file, name) for file, prop in server.read for name in ([prop] if prop else BaseWorld.get_config(name=file))}


class TestBeaconSettings:
    async def test_an_agent_is_answered_whatever_a_setting_holds(self, serve):
        """The counts are those of today or higher."""
        settings = await _find_settings(serve)
        read_alone = {(file, name) for file, name in settings if file != 'main'}
        assert len(settings) >= 46 and len(read_alone) >= 6, settings
        failed = []
        files = {(file, None) for file, _ in read_alone}  # the server does not start with an empty main file
        for setting, values in [*((setting, ODD) for setting in sorted(settings)), *((file, NO_SETTINGS) for file in files)]:
            for value in values:
                _, answers, logged = await serve(setting, value)
                refused = ['%s of %s' % (what, paw) for (paw, what), answer in answers.items() if not answer]
                named = [name for file, name in settings if setting in ((file, name), (file, None)) for line in logged if name in line]
                if refused or len(named) != len(set(named)):
                    failed.append('%s = %.20r: refused %s, named %s' % (setting, value, refused, named))
        assert not failed, '\n'.join(failed)

    @pytest.mark.parametrize('value', ['', ' ', 'often', None, False, -1, 10 ** 400, ['x']], ids=lambda value: '%.10r' % value)
    @pytest.mark.parametrize('name', TIMES)
    async def test_a_time_that_cannot_be_used_counts_as_the_shipped_one(self, serve, name, value):
        """The log says so once, whatever the number of agents and beacons."""
        server, answers, logged = await serve(('agents', name), value)
        assert all(answers.values())
        assert ['The setting %s is not' % name in line and repr(value) in line for line in logged] == [True]
        shipped = {setting: SECONDS[setting][1] for setting in TIMES}
        for agent in server.ram['agents']:
            assert {setting: getattr(agent, setting) for setting in TIMES if hasattr(agent, setting)}.items() <= shipped.items()
            limit = shipped['sleep_max'] + shipped['untrusted_timer']
            for silent, status in ((limit - 30, 'alive'), (limit + 30, 'dead')):
                agent.last_seen = datetime.now(timezone.utc) - timedelta(seconds=silent)
                assert agent.display['status'] == status

    @pytest.mark.parametrize('value, commands, named', [
        (['example'], 1, False), ([], 0, False), (None, 0, False), ('', 0, False), ('example', 0, True), (5, 0, True), (True, 0, True)])
    @pytest.mark.parametrize('name', ABILITIES)
    async def test_no_ability_runs_for_a_setting_that_is_no_list(self, serve, name, value, commands, named):
        """Also not the shipped one: nobody asked for it."""
        server, answers, logged = await serve(('agents', name), value)
        assert all(answers.values())
        assert ['The setting %s is not' % name in line and repr(value) in line for line in logged] == [True] * named
        deadman = name == 'deadman_abilities'
        assert [sum(link.deadman == deadman for link in agent.links) for agent in server.ram['agents']] == [commands] * 2
