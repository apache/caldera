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

"""What a user deletes, and what a user makes or changes of operations, schedules and commands, stays so if the server is killed right
after the answer. If the state cannot be saved, the answer is the same and the log has the error. Requests of senders
that the server does not know save nothing, and new agents still get their first commands.

The routes that delete come from the app, and for the legacy API from the kinds of objects that are stored. The routes that
make or change an operation, a schedule or a command come from the app too; CHANGES and LEGACY_CHANGES say what to send.
"""

import json
import logging
import os
from datetime import datetime, timezone
from functools import partial
from importlib import import_module
from pathlib import Path
from unittest import mock

import pytest
from aiohttp import test_utils, web
from cryptography.fernet import Fernet

from app.api.rest_api import RestApi
from app.api.v2 import make_app
from app.objects.c_ability import Ability
from app.objects.c_adversary import Adversary, DEFAULT_OBJECTIVE_ID
from app.objects.c_agent import Agent
from app.objects.c_objective import Objective
from app.objects.c_obfuscator import Obfuscator
from app.objects.c_operation import Operation
from app.objects.c_planner import Planner
from app.objects.c_schedule import Schedule
from app.objects.c_source import Source
from app.objects.secondclass.c_executor import Executor
from app.objects.secondclass.c_fact import Fact
from app.objects.secondclass.c_link import Link
from app.objects.secondclass.c_relationship import Relationship
from app.service.app_svc import AppService
from app.service.auth_svc import AuthService, HEADER_API_KEY
from app.service.contact_svc import ContactService
from app.service.data_svc import COMMANDS_GIVEN, DataService, SERVED_AGENTS
from app.service.event_svc import EventService
from app.service.file_svc import FileSvc
from app.service.knowledge_svc import KnowledgeService
from app.service.learning_svc import LearningService
from app.service.planning_svc import PlanningService
from app.service.rest_svc import RestService
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld
from tests.stopped_clock import stopped_clock

ROOT = Path(__file__).resolve().parents[3]
NAME = 'example'  # the name and id of everything
KEY = 'example-key'
FOLDERS = ('abilities', 'adversaries', 'backup', 'facts', 'objectives', 'payloads', 'planners', 'results', 'sources')
OPERATION = dict(name='added', planner=dict(id=NAME), adversary=dict(adversary_id=NAME), source=dict(id=NAME), state='paused')
READS = {'POST /operations/{id}/report', 'POST /operations/{id}/event-logs'}
CHANGES = {
    'POST /agents/{paw}/links': dict(ability_id=NAME, obfuscator='plain-text'),
    'PATCH /agents/{paw}/links/{link_id}': dict(status=-2),
    'POST /operations': OPERATION,
    'POST /operations/{id}/potential-links': dict(paw=NAME, executor=dict(name='sh', command='id')),
    'POST /schedules': dict(schedule='1 1 1 1 *', task=OPERATION),
    'PATCH /operations/{id}': dict(state='paused'),
    'PATCH /operations/{id}/links/{link_id}': dict(status=-2),
    'PUT /operations/{id}/links/{link_id}/detection': dict(state='detected'),
    'PATCH /schedules/{id}': dict(schedule='1 1 1 1 *'),
    'PUT /schedules/{id}': dict(schedule='1 1 1 1 *', task=dict(
        name='changed', planner=dict(id=NAME), adversary=dict(adversary_id=NAME), source=dict(id=NAME))),
}
LEGACY_CHANGES = {
    'POST operation': dict(op_id=NAME, state='paused'),
    'PUT chain': dict(link_id=NAME, status=-2),
    'PUT operations': dict(name='added', planner=NAME, source=NAME, state='paused'),
    'PUT link': dict(id=NAME, paw=NAME, command='aWQ=', ability=dict(ability_id=NAME), executor=dict(name='sh', platform='linux')),
    'PUT manual_command': dict(operation=NAME, agent=NAME, executor='sh', command='id'),
    'PUT schedule': dict(schedule=dict(hour=1, minute=1), operation=dict(name='added', planner=NAME, source=NAME)),
}


def _routes(methods, folders=None):
    """The routes of the v2 API with these methods, all or those with one of these folders in the path."""
    routes = {'%s %s' % (route.method, route.resource.canonical) for route in make_app(_NoServices()).router.routes()}
    return sorted(route for route in routes if route.split()[0] in methods and (not folders or set(folders) & set(route.split('/'))))


def _path(route):
    return '/api/v2' + '/'.join(NAME if part.startswith('{') else part for part in route.split('/'))


class _NoServices(dict):
    def __missing__(self, key):
        return None


class Server:
    """Both APIs, with one object of each kind that a user can delete, in the current folder."""

    def _start_services(self):
        AppService(web.Application())
        for service in (ContactService, DataService, EventService, FileSvc, KnowledgeService, LearningService, PlanningService, RestService):
            service()
        self.services = BaseService.get_services()

    async def start(self):
        self._start_services()
        auth_svc, app_svc = AuthService(), self.services['app_svc']
        await auth_svc.apply(app_svc.application, dict(red=dict(red='red')))
        await auth_svc.set_login_handlers(self.services)
        await RestApi(self.services).enable()
        for file in sorted((ROOT / 'app' / 'contacts').glob('contact_*.py')):
            contact = import_module('app.contacts.' + file.stem).Contact(self.services)
            if hasattr(contact, 'app_svc'):  # it has a route in the app, the others have a port of their own
                await contact.start()
        app_svc.register_subapp('/api/v2', make_app(self.services))
        await self._store_objects()
        await self.services['data_svc'].save_state()
        await self.services['knowledge_svc'].save_state()
        await app_svc.keep_state()
        self.client = test_utils.TestClient(test_utils.TestServer(app_svc.application), headers={HEADER_API_KEY: KEY})
        await self.client.start_server()

    async def _store_objects(self):
        executor = Executor(name='sh', platform='linux', command='id')
        ability = Ability(ability_id=NAME, name=NAME, tactic='discovery', executors=[executor])
        adversary, planner, source = Adversary(adversary_id=NAME, name=NAME), Planner(planner_id=NAME, name=NAME, description=NAME), Source(id=NAME, name=NAME)
        agent = Agent(paw=NAME, platform='linux', executors=['sh'])
        operations = [Operation(id=NAME + suffix, name=NAME, adversary=adversary, planner=planner, source=source, group='')
                      for suffix in ('', ' task')]
        operations[0].set_start_details()
        operations[0].agents = [agent]
        operations[0].add_link(Link(id=NAME, paw=NAME, command=BaseWorld.encode_string('id'), ability=ability, executor=executor))
        operations[0].chain[0].collect = datetime.now(timezone.utc)  # only then a user can say who has seen it
        agent.links = [operations[0].chain[0]]
        for obj in (ability, adversary, planner, source, operations[0], Schedule('0 0 1 1 *', operations[1], id=NAME), agent,
                    Objective(id=NAME, name=NAME), Objective(id=DEFAULT_OBJECTIVE_ID, name='default'),
                    Obfuscator(name='plain-text', description='', module='app.obfuscators.plain_text')):
            obj.access = BaseWorld.Access.RED
            await self.services['data_svc'].store(obj)
        fact = Fact(trait=NAME, value=NAME, source=NAME)
        relationship = Relationship(source=fact, edge=NAME)
        for obj in (fact, relationship):
            obj.access = BaseWorld.Access.RED
        await self.services['knowledge_svc'].add_fact(fact)
        await self.services['knowledge_svc'].add_relationship(relationship)
        for folder in ('abilities', 'adversaries', 'sources', 'payloads'):
            Path('data', folder, NAME + ('' if folder == 'payloads' else '.yml')).write_text('')

    async def request(self, method, path, body, refused=None):
        async with self.client.request(method, path, json=body) as response:
            assert response.status < 300 or response.status == refused, await response.text()

    async def change(self, request_line):
        """Sends one of CHANGES or LEGACY_CHANGES."""
        method, target = request_line.split()
        if request_line in CHANGES:
            await self.request(method, _path(target), CHANGES[request_line])
        else:
            await self.request(method, '/api/rest', dict(LEGACY_CHANGES[request_line], index=target))

    async def delete(self, route):
        """Sends a request that deletes to a route of the v2 API."""
        method, path = route.split()
        await self.request(method, _path(path), None if '{' in path else dict(edge=NAME) if 'relationships' in path else dict(trait=NAME))

    async def delete_legacy(self):
        """The same request for each kind. Kinds that this API cannot delete stay."""
        ids = dict(abilities='ability_id', adversaries='adversary_id', agents='paw')
        for kind in self.services['data_svc'].schema:
            await self.request('DELETE', '/api/rest', {'index': kind, ids.get(kind, 'id'): NAME}, refused=400)

    async def crash(self):
        """What a new process finds. Nothing is saved before."""
        self._start_services()
        await self.services['data_svc'].restore_state()
        await self.services['knowledge_svc'].restore_state()

    async def stored(self):
        """{(kind, id): what it shows} of all that a user can delete or change. The obfuscators are made at each start."""
        with stopped_clock():
            found = {(kind, obj.unique): obj.display for kind, objects in self.services['data_svc'].ram.items() if kind != 'obfuscators' for obj in objects}
        found.update({('facts', fact.unique): '' for fact in await self.services['knowledge_svc'].get_facts({})})
        found.update({('relationships', relationship.edge): '' for relationship in await self.services['knowledge_svc'].get_relationships({})})
        found.update({('payloads', name): '' for name in os.listdir('data/payloads')})
        return found


@pytest.fixture
async def server(tmp_path, monkeypatch):
    config = {name: BaseWorld.strip_yml(ROOT / 'conf' / file)[0]
              for name, file in dict(main='default.yml', agents='agents.yml', payloads='payloads.yml').items()}
    config['main'].update(api_key_red=KEY, exfil_dir='exfil', plugins=[])
    config['agents'].update(bootstrap_abilities=[NAME])
    monkeypatch.chdir(tmp_path)
    for folder in FOLDERS:
        (tmp_path / 'data' / folder).mkdir(parents=True)
    (tmp_path / 'static').mkdir()
    monkeypatch.setattr(EventService, 'fire_event', mock.AsyncMock())
    monkeypatch.setattr(Operation, 'run', mock.AsyncMock())  # what it changes later is not part of the request
    monkeypatch.setattr(FileSvc, '_get_encryptor', mock.Mock(return_value=Fernet(Fernet.generate_key())))  # each takes a second
    monkeypatch.setattr(BaseService, '_services', {})
    monkeypatch.setattr(BaseWorld, '_app_configuration', {})
    for name, content in config.items():
        BaseWorld.apply_config(name, content, apply_hash=True)
    server = Server()
    await server.start()
    yield server
    await server.client.close()


async def _deleted(server):
    """What a delete request has removed, and what of that a start after a crash finds."""
    before = server.before.keys() - (await server.stored()).keys()
    await server.crash()
    return before, before & (await server.stored()).keys()


class TestDeleted:
    def test_the_routes_are_found(self):
        """The count is that of today or higher."""
        assert len(_routes(['DELETE'])) >= 9

    @pytest.mark.parametrize('route', _routes(['DELETE']))
    async def test_v2(self, server, route):
        server.before = await server.stored()
        await server.delete(route)
        deleted, back = await _deleted(server)
        assert deleted and not back

    async def test_legacy(self, server):
        server.before = await server.stored()
        await server.delete_legacy()
        deleted, back = await _deleted(server)
        assert {kind for kind, _ in deleted} >= {'abilities', 'adversaries', 'agents', 'operations'} and not back


class TestChanged:
    def test_the_routes_are_found(self):
        assert set(CHANGES) == set(_routes(['PATCH', 'POST', 'PUT'], ('links', 'operations', 'schedules'))) - READS

    @pytest.mark.parametrize('request_line', [*CHANGES, *LEGACY_CHANGES])
    async def test_operations_schedules_and_commands(self, server, request_line):
        before = await server.stored()
        await server.change(request_line)
        after = await server.stored()
        assert after != before
        await server.crash()
        assert await server.stored() == after


class TestStateCannotBeSaved:
    """As on a full disk. The change is made and answered, and the log has the error of each save."""

    @pytest.fixture
    def failed_save(self, server, monkeypatch):
        failed_save = mock.Mock(side_effect=OSError('mock error'))
        monkeypatch.setattr(FileSvc, '_save', failed_save)
        return failed_save

    @staticmethod
    def _logged(caplog):
        return sum(record.levelname == 'ERROR' and 'mock error' in record.getMessage() for record in caplog.records)

    @pytest.mark.parametrize('route', [*_routes(['DELETE']), 'legacy'])
    async def test_deleted(self, server, failed_save, caplog, route):
        """A route that deletes no more than a file has nothing to save."""
        before = await server.stored()
        await (server.delete_legacy() if route == 'legacy' else server.delete(route))
        assert before.keys() - (await server.stored()).keys()
        assert self._logged(caplog) == failed_save.call_count
        assert failed_save.called or 'payloads' in route

    @pytest.mark.parametrize('request_line', [*CHANGES, *LEGACY_CHANGES])
    async def test_changed(self, server, failed_save, caplog, request_line):
        before = await server.stored()
        await server.change(request_line)
        assert await server.stored() != before
        assert self._logged(caplog) == failed_save.call_count > 0


class TestFirstCommands:
    """A new agent gets its first commands with its first beacon, and once, also if the server is killed after it. What it got is
    in a file that may be broken, or impossible to write."""
    FILE = Path(SERVED_AGENTS)
    ALL = ('one', 'two', 'three')
    LINES = [b'[]', b'{}', b'null', b'1', b'"one"', b'[1, 2]', b'[[], [], []]', b'[["one"], 1]', b'[[["one"]], []]', b'\0' * 100, b'\xff\xfe',
             b'[' * 100000, b'%encrypted%', b'%encrypted%one']  # instead of a record

    @pytest.fixture
    async def beacon(self, server, caplog):
        """Sends one beacon of each agent. -> Those that got a command"""
        async def beacon(*paws):
            instructions = [(await server.services['contact_svc'].handle_heartbeat(paw=paw, platform='linux', executors=['sh']))[1] for paw in paws]
            return [paw for paw, commands in zip(paws, instructions) if commands]

        caplog.set_level(logging.INFO)
        await self._store_obfuscator(server)
        return beacon

    @staticmethod
    async def _store_obfuscator(server):
        await server.services['data_svc'].store(Obfuscator(name='plain-text', description='', module='app.obfuscators.plain_text'))

    async def _kill(self, server):
        """The server ends without saving, and starts again."""
        await server.crash()
        await self._store_obfuscator(server)
        await server.services['app_svc'].keep_state()

    @staticmethod
    def _logged(caplog, level, text=''):
        return [record.getMessage() for record in caplog.records if record.levelno == level and text in record.getMessage()]

    async def test_each_agent_gets_them_once(self, server, beacon, caplog):
        """An agent that comes back after two kills, with a save between them, is told from a new one. The log names it."""
        assert await beacon(*self.ALL) == list(self.ALL)
        await self._kill(server)
        assert await beacon('one', 'four') == ['four']
        await server.services['app_svc'].save_state()
        await self._kill(server)
        assert await beacon(*self.ALL, 'four', 'five') == ['five']
        assert ['The agent %s may' % paw in text for paw, text in zip(self.ALL, self._logged(caplog, logging.WARNING, 'may have run its first'))] == [True] * 3
        assert self._logged(caplog, logging.ERROR) == []

    async def test_a_deleted_agent_is_a_new_one(self, server, beacon):
        """Also one that was deleted before a kill, and one that has come back after a kill."""
        await beacon(NAME, 'one')
        await server.delete('DELETE /agents/{paw}')
        assert await beacon(NAME) == [NAME]
        await server.delete('DELETE /agents/{paw}')
        await self._kill(server)
        assert await beacon(NAME) == [NAME]
        await self._kill(server)
        assert await beacon(NAME) == []
        await server.services['app_svc'].save_state()
        server.services['data_svc'].ram['agents'].clear()
        assert await beacon(NAME) == [NAME]

    @staticmethod
    async def _save_with_a_command(server, *paws):
        """The saved state knows these agents, and that each has a command of its own that it has not fetched."""
        data_svc = server.services['data_svc']
        for paw in paws:
            agent, = await data_svc.locate('agents', dict(paw=paw))
            await agent.task(await data_svc.locate('abilities'), obfuscator='plain-text')
        await server.services['app_svc'].save_state()

    async def test_a_command_that_nobody_got_stays(self, server, beacon):
        """Of two agents that the saved state knows, one fetches its command before a kill."""
        await beacon('one', 'two')
        await self._save_with_a_command(server, 'one', 'two')
        assert await beacon('one') == ['one']
        await self._kill(server)
        assert not self.FILE.exists()
        assert await beacon('one', 'two') == ['two']

    @pytest.mark.parametrize('content', [None, b'', b'\n[["agent"]', b'\n[]'])
    async def test_if_unsure_a_known_agent_gets_no_command_again(self, server, beacon, content):
        """The file cannot tell whether the agent has fetched its command."""
        await beacon('one')
        await self._save_with_a_command(server, 'one')
        assert await beacon('one') == ['one']
        self.FILE.unlink() if content is None else self.FILE.write_bytes(content)
        await self._kill(server)
        assert await beacon('one') == []

    async def _after(self, damage, server, beacon, caplog):
        """The file is damaged before a start. -> The agents that get their commands again. If there are any, the log says why, and
        the server works on."""
        assert await beacon(*self.ALL) == list(self.ALL)
        damage()
        caplog.clear()
        await self._kill(server)
        again = await beacon(*self.ALL)
        assert not again or self._logged(caplog, logging.WARNING, 'is not complete')
        assert await beacon('new-1', *self.ALL) == ['new-1']
        await self._kill(server)
        assert await beacon('new-1', 'new-2') == ['new-2']
        await server.services['app_svc'].save_state()
        await self._kill(server)
        assert await beacon(*self.ALL, 'new-1', 'new-2', 'new-3') == ['new-3']
        await server.services['app_svc'].save_state()
        assert not self.FILE.exists()
        return again

    @pytest.mark.parametrize('line', LINES, ids=range(len(LINES)))
    async def test_a_broken_line_spoils_no_other(self, server, beacon, caplog, line):
        def damage():
            lines = self.FILE.read_bytes().split(b'\n')
            assert len(lines) == 1 + len(self.ALL)
            self.FILE.write_bytes(b'\n'.join([*lines[:2], line, lines[3]]))

        assert await self._after(damage, server, beacon, caplog) == ['two']

    async def test_cut_off_anywhere(self, server, beacon, caplog):
        """Records that are complete stay in use."""
        store = Path('data/object_store').read_bytes()
        await beacon('one')
        size = len(self.FILE.read_bytes())
        await beacon('two')
        content, problems = self.FILE.read_bytes(), []
        for length in range(len(content)):
            self.FILE.write_bytes(content[:length])
            Path('data/object_store').write_bytes(store)
            Path(COMMANDS_GIVEN).write_text('')
            await self._kill(server)
            again = await beacon('one', 'two')
            if again != (['one', 'two'] if length < size else ['two']):
                problems.append((length, again))
        assert len(content) > 200
        assert problems == []

    @pytest.mark.parametrize('damage', ['missing', 'empty', 'not readable', 'other key'])
    async def test_a_file_that_cannot_be_read(self, server, beacon, caplog, monkeypatch, damage):
        def do_damage():
            if damage == 'missing':
                self.FILE.unlink()
            elif damage == 'empty':
                self.FILE.write_bytes(b'')
            elif damage == 'not readable':
                self.FILE.chmod(0)
            else:
                self.FILE.write_bytes(b'\n%encrypted%' + Fernet(Fernet.generate_key()).encrypt(b'[["one"], []]'))

        again = await self._after(do_damage, server, beacon, caplog)
        assert again == list(self.ALL) or damage == 'not readable' and again == []  # some users may read everything

    async def test_a_folder_in_its_place(self, server, beacon, caplog):
        """The agents get their commands and the state is saved. The log has the reason once for all agents, and at each save."""
        self.FILE.mkdir()
        assert await beacon(*self.ALL) == list(self.ALL)
        assert len(self._logged(caplog, logging.ERROR)) == 1
        await server.services['app_svc'].save_state()
        assert ['Failed to shorten' in text for text in self._logged(caplog, logging.ERROR)] == [False, True]
        await self._kill(server)
        assert await beacon(*self.ALL) == []

    async def test_a_saved_agent_is_not_written_later(self, server, beacon, monkeypatch):
        """It could not be written before the save."""
        with monkeypatch.context() as patch:
            patch.setattr(FileSvc, 'append_record', mock.Mock(side_effect=OSError('mock error')))
            await beacon('one')
        await server.services['app_svc'].save_state()
        await beacon('two')
        two, = await server.services['data_svc'].locate('agents', dict(paw='two'))
        assert server.services['file_svc'].read_records(SERVED_AGENTS) == ([[[two.unique], [two.links[0].id]]], 0)

    @pytest.mark.parametrize('path, mode', [('data', 0o555), (SERVED_AGENTS, 0o444), (COMMANDS_GIVEN, 0o444)])
    async def test_a_file_that_cannot_be_written(self, request, server, beacon, caplog, path, mode):
        """The agents get their commands, the log says it once, and when the file can be written again it gets all of them, but
        not in one record."""
        if path != 'data':
            Path(path).write_text('')
        request.addfinalizer(partial(os.chmod, Path(path).resolve(), 0o755))  # else nobody can delete the folder of a failed test
        os.chmod(path, mode)
        if os.access(path, os.W_OK):
            pytest.skip('This user may write everything')
        paws = ['agent-%d' % number for number in range(250)]
        assert await beacon(*paws) == paws
        assert len(self._logged(caplog, logging.ERROR)) == 1
        os.chmod(path, 0o755)
        assert await beacon('one') == ['one']
        assert len(self._logged(caplog, logging.ERROR)) == 1
        records, unreadable = server.services['file_svc'].read_records(SERVED_AGENTS)
        assert [len(agents) for agents, _ in records] == [100, 100, 51] and not unreadable
        await self._kill(server)
        assert await beacon(*paws, 'one', 'new') == ['new']

    @pytest.mark.parametrize('encrypted', [True, False])
    async def test_encrypted_as_the_other_files(self, server, beacon, encrypted):
        server.services['file_svc'].encrypt_output = encrypted
        await beacon('one')
        agent = (await server.services['data_svc'].locate('agents', dict(paw='one')))[0]
        contents = [self.FILE.read_bytes()]
        await self._kill(server)
        server.services['file_svc'].encrypt_output = encrypted
        await server.services['app_svc'].save_state()
        contents.append(self.FILE.read_bytes())
        assert [agent.unique.encode() in content for content in contents] == [not encrypted] * 2
        assert [content.strip().startswith(b'%encrypted%') for content in (*contents, Path('data/object_store').read_bytes())] == [encrypted] * 3
        assert await beacon('one') == []

    async def test_the_file_stays_small(self, server, beacon):
        """A line for each agent that comes, and nothing after a save but the agents that were lost in a kill and stay away."""
        paws = ['agent-%d' % number for number in range(300)]
        await beacon(*paws)
        assert self.FILE.stat().st_size < 300 * len(paws)
        await server.services['app_svc'].save_state()
        assert not self.FILE.exists()
        server.services['data_svc'].ram['agents'].clear()
        await server.services['app_svc'].save_state()
        await beacon(*paws)
        await self._kill(server)
        sizes = []
        for paw in paws[:3]:
            assert await beacon(paw) == []
            await server.services['app_svc'].save_state()
            sizes.append(self.FILE.stat().st_size)
        assert sizes == sorted(sizes, reverse=True) and sizes[0] < 60 * len(paws)


class TestAgentCalls:
    REQUESTS = 30  # of each kind, to each route

    @staticmethod
    def _bodies(name):
        """What agents send: one that is new, and one that is known, with the results of a known and of an unknown command."""
        result = dict(output='', stderr='', exit_code='0', status='0', pid='1')
        beacons = [dict(paw=name, platform='linux', executors=['sh'], contact='http'), dict(paw=NAME, results=[dict(result, id=NAME)]),
                   dict(paw=NAME, results=[dict(result, id=name)])]
        return [BaseWorld.encode_string(json.dumps(beacon)) for beacon in beacons]

    async def test_none_saves_the_state(self, server, monkeypatch):
        """The calls of agents, to each route of the app, do not save the state of the server."""
        save_state = mock.AsyncMock()
        monkeypatch.setattr(AppService, 'save_state', save_state)
        await server.services['data_svc'].store(Obfuscator(name='plain-text', description='', module='app.obfuscators.plain_text'))
        app = server.services['app_svc'].application
        routes = {(method, route.resource.canonical) for route in app.router.routes()
                  for method in (['GET', 'POST'] if route.method == '*' else [route.method])}
        client, problems, reached = test_utils.TestClient(server.client.server), {}, set()
        await client.start_server()
        for number, (method, path) in enumerate(sorted(routes)):
            save_state.reset_mock()
            agents = len(server.services['data_svc'].ram['agents'])
            for body in (body for count in range(self.REQUESTS) for body in self._bodies('new-%s-%s' % (number, count))):
                async with client.request(method, path.replace('{', '').replace('}', ''), data=body, allow_redirects=False):
                    pass
            if save_state.await_count:
                problems[method, path] = save_state.await_count
            if len(server.services['data_svc'].ram['agents']) > agents:
                reached.add(path)
        assert problems == {}
        assert len(routes) >= 139 and len(reached) >= 2
