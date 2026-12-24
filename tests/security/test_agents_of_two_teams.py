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

"""What an agent gets, and what is written about it when the server stops, stays with its team.

The services run with real files in a new folder. Each command holds the mark of whom it belongs to."""

import json
from collections import defaultdict
from functools import partial
from pathlib import Path
from unittest import mock

import pytest
from aiohttp import web
from argon2 import PasswordHasher
from cryptography.fernet import Fernet

from app.objects.c_ability import Ability
from app.objects.c_adversary import Adversary
from app.objects.c_operation import Operation
from app.objects.c_planner import Planner
from app.objects.secondclass.c_executor import Executor
from app.objects.secondclass.c_link import Link
from app.service.app_svc import AppService
from app.service.contact_svc import ContactService
from app.service.data_svc import DataService
from app.service.event_svc import EventService
from app.service.file_svc import FileSvc
from app.service.knowledge_svc import KnowledgeService
from app.service.rest_svc import RestService
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld

Access = BaseWorld.Access
TEAMS = dict(red=Access.RED, blue=Access.BLUE)


class Server:
    def __init__(self, monkeypatch):
        self.monkeypatch = monkeypatch

    async def start(self):
        """A new one, with the objects that the last one has saved."""
        self.monkeypatch.setattr(BaseService, '_services', {})
        self.app_svc, self.data_svc, self.contact_svc = AppService(web.Application()), DataService(), ContactService()
        self.file_svc = FileSvc()
        for service in (EventService, KnowledgeService, RestService):
            service()
        await self.data_svc.restore_state()
        return self

    async def add_operation(self, access):
        operation = Operation(id=access.name, name=access.name, adversary=Adversary(name='profile'), planner=Planner(name='planner'), access=access)
        operation.set_start_details()
        return await self.data_svc.store(operation)

    async def beacon(self, paw, group):
        """The commands that the agent gets."""
        _, instructions = await self.contact_svc.handle_heartbeat(paw=paw, group=group, contact='HTTP', platform='linux', executors=['sh'])
        return [BaseWorld.decode_bytes(instruction.command) for instruction in instructions]


def _command(paw, mark):
    return Link(id=mark, command=BaseWorld.encode_string(mark), paw=paw, ability=Ability(ability_id='ability'),
                executor=Executor(name='sh', platform='linux', command=mark))


@pytest.fixture
async def server(tmp_path, monkeypatch, init_base_world):
    key = Fernet(Fernet.generate_key())
    config = {name: dict(content) for name, content in BaseWorld._app_configuration.items()}
    config['main'].update(exfil_dir='exfil', reports_dir='reports')
    config['agents'].update(bootstrap_abilities=[], deadman_abilities=[])
    monkeypatch.chdir(tmp_path)
    for name in ('conf', 'data/results'):
        Path(name).mkdir(parents=True)
    monkeypatch.setattr(BaseWorld, '_app_configuration', config)
    monkeypatch.setattr('app.utility.config_util.PasswordHasher', partial(PasswordHasher, time_cost=1, memory_cost=8, parallelism=1))
    monkeypatch.setattr(FileSvc, '_get_encryptor', lambda self: key)  # each takes a second
    monkeypatch.setattr(EventService, 'fire_event', mock.AsyncMock())
    return await Server(monkeypatch).start()


class TestWaitingCommands:
    async def _come_back(self, server, group, restart):
        """The agent is deleted, and another one uses its id. After a restart the operations are the saved ones."""
        await server.data_svc.remove('agents', dict(paw='agent'))
        if restart:
            await server.data_svc.save_state()
            await server.start()
        return await server.beacon('agent', group)

    @pytest.mark.parametrize('restart', [False, True], ids=['same server', 'after a restart'])
    @pytest.mark.parametrize('group', [*TEAMS, 'servers'])
    async def test_an_agent_gets_only_what_its_team_may_give(self, server, group, restart):
        """The command of an operation without a team is for everybody, one that was given to the deleted agent itself for nobody."""
        assert len(Access) >= 4
        for access in Access:
            (await server.add_operation(access)).chain.append(_command('agent', access.name))
        for team in TEAMS:
            await server.beacon('agent-of-' + team, team)
        await server.beacon('agent', next(team for team in TEAMS if team != group))
        (await server.data_svc.locate('agents', dict(paw='agent')))[0].links.append(_command('agent', 'given directly'))
        for operation in await server.data_svc.locate('operations'):  # what the first agent got waits again
            operation.chain = [_command('agent', operation.access.name)]
        other_team = Access.RED if group == 'blue' else Access.BLUE

        given = await self._come_back(server, group, restart)

        assert sorted(given) == sorted(access.name for access in Access if access != other_team)

    async def test_a_command_of_the_other_team_goes_on_waiting(self, server):
        link = _command('agent', 'red')
        (await server.add_operation(Access.RED)).chain.append(link)
        assert await server.beacon('agent', 'blue') == [] and link.is_open()
        await server.data_svc.remove('agents', dict(paw='agent'))
        assert await server.beacon('agent', 'red') == ['red'] and not link.is_open()


class TestReportFiles:
    async def _files_after_a_stop(self, server):
        """{name: text} of everything that the stop wrote into the folder for reports, decrypted."""
        await server.app_svc.teardown()
        files = {path.name: server.file_svc._read(str(path)).decode() for path in Path('exfil/reports').rglob('*') if path.is_file()}
        assert len(files) >= 3
        return files

    async def _work_of_both_teams(self, server):
        for team, access in TEAMS.items():
            operation = await server.add_operation(access)
            operation.chain.append(_command(team + '-agent', 'command of ' + team))
            assert await server.beacon(team + '-agent', team) == ['command of ' + team]
            operation.agents = await server.data_svc.locate('agents', dict(access=access))

    async def test_no_file_holds_the_work_of_both_teams(self, server):
        await self._work_of_both_teams(server)
        held = defaultdict(set)
        for name, text in (await self._files_after_a_stop(server)).items():
            for team in TEAMS:
                if 'command of ' + team in text or team + '-agent' in text:
                    held[team].add(name)
        assert {team: len(names) for team, names in held.items()} == dict(red=2, blue=2)  # the operation and the contacts
        assert held['red'].isdisjoint(held['blue'])

    async def test_nothing_is_lost_from_the_contact_report(self, server):
        """An agent id that both teams have used is in the file that belongs to neither of them."""
        await self._work_of_both_teams(server)
        for team in TEAMS:
            await server.beacon('shared-agent', team)
            await server.data_svc.remove('agents', dict(paw='shared-agent'))
        files = {name: json.loads(text) for name, text in (await self._files_after_a_stop(server)).items() if name.startswith('contact_reports')}
        assert {name: [entry['paw'] for entry in report['HTTP']] for name, report in files.items()} == {
            'contact_reports': ['shared-agent'] * 2, 'contact_reports_red': ['red-agent'], 'contact_reports_blue': ['blue-agent']}

    async def test_a_new_stop_replaces_every_contact_report(self, server):
        await self._work_of_both_teams(server)
        await self._files_after_a_stop(server)
        await server.start()
        files = await self._files_after_a_stop(server)
        assert {text for name, text in files.items() if name.startswith('contact_reports')} == {'{}'}
