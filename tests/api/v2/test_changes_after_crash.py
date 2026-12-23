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

"""What a user deletes, and what a user makes or changes of operations and schedules, stays so if the server is killed right
after the answer. If the state cannot be saved, the answer is the same and the log has the error. Requests of senders
that the server does not know save nothing, and new agents still get their first commands.

The routes that delete come from the app, and for the legacy API from the kinds of objects that are stored. The routes that
make or change an operation or a schedule come from the app too; CHANGES and LEGACY_CHANGES say what to send.
"""

import errno
import json
import logging
import os
from datetime import datetime, timezone
import pickle
import sys
from importlib import import_module
from itertools import product
from pathlib import Path
from types import SimpleNamespace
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
from app.service.data_svc import DataService
from app.service.event_svc import EventService
from app.service.file_svc import FileSvc
from app.service.knowledge_svc import KnowledgeService
from app.service.learning_svc import LearningService
from app.service.planning_svc import PlanningService
from app.service.rest_svc import RestService
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld

ROOT = Path(__file__).resolve().parents[3]
NAME = 'example'  # the name and id of everything
KEY = 'example-key'
FOLDERS = ('abilities', 'adversaries', 'backup', 'facts', 'objectives', 'payloads', 'planners', 'results', 'sources')
OPERATION = dict(name='added', planner=dict(id=NAME), adversary=dict(adversary_id=NAME), source=dict(id=NAME), state='paused')
READS = {'POST /operations/{id}/report', 'POST /operations/{id}/event-logs'}
CHANGES = {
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
    """The routes of the v2 API with these methods, in all folders or in these."""
    routes = {'%s %s' % (route.method, route.resource.canonical) for route in make_app(_NoServices()).router.routes()}
    return sorted(route for route in routes if route.split()[0] in methods and (not folders or route.split('/')[1] in folders))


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
        for obj in (ability, adversary, planner, source, operations[0], Schedule('0 0 1 1 *', operations[1], id=NAME), agent,
                    Objective(id=NAME, name=NAME), Objective(id=DEFAULT_OBJECTIVE_ID, name='default')):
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
        """{(kind, id): what it shows} of all that a user can delete or change."""
        found = {(kind, obj.unique): obj.display for kind, objects in self.services['data_svc'].ram.items() for obj in objects}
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
        assert set(CHANGES) == set(_routes(['PATCH', 'POST', 'PUT'], ('operations', 'schedules'))) - READS

    @pytest.mark.parametrize('request_line', [*CHANGES, *LEGACY_CHANGES])
    async def test_operations_and_schedules(self, server, request_line):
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


@pytest.fixture
def clock(server, monkeypatch):
    """Only requests and saves take time here, and it counts the saves, also those that fail."""
    save_state, clock = AppService.save_state, SimpleNamespace(now=0, saves=0)

    async def save(app_svc):
        clock.now, clock.saves = clock.now + 1, clock.saves + 1
        await save_state(app_svc)

    monkeypatch.setattr(AppService, 'save_state', save)
    monkeypatch.setattr('app.service.app_svc.time', SimpleNamespace(monotonic=lambda: clock.now))
    return clock


class TestFirstCommands:
    """A new agent gets its first commands with its second beacon at the latest, whatever fails in a save, and however many
    others are new at the same time."""
    AGENTS = 20
    OTHERS = 3  # false agents that a client sends before each beacon of an agent, always new ones
    WORK = 0.1  # the time that a beacon takes, as a part of the time that a save takes
    ERRORS = [OSError(errno.ENOSPC, 'mock error'), PermissionError('mock error'), pickle.PicklingError('mock error'), MemoryError('mock error'), RecursionError('mock error')]

    @pytest.fixture
    def watch(self, clock, monkeypatch):
        """watch.call is told each call that the app makes in a save. An error that it raises comes from this call."""
        save_state, watch = AppService.save_state, SimpleNamespace(call=mock.Mock())

        def tell(frame, event, called):
            code = frame.f_code
            if event in ('call', 'c_call') and code.co_filename.startswith(str(ROOT / 'app')) and (event, code.co_qualname) != ('call', 'AppService.save_state'):
                watch.call('%s %s' % (code.co_qualname, getattr(called, '__qualname__', '')))

        async def save(app_svc):
            sys.setprofile(tell)
            try:
                await save_state(app_svc)
            finally:
                sys.setprofile(None)

        monkeypatch.setattr(AppService, 'save_state', save)
        return watch

    @pytest.fixture
    async def agents(self, server, clock, caplog):
        """Sends one beacon of each agent, with those of the others in between. -> The agents that got no command"""
        async def beacon(paw):
            clock.now += self.WORK
            return (await server.services['contact_svc'].handle_heartbeat(paw=paw, platform='linux', executors=['sh']))[1]

        async def agents(names):
            waiting = []
            for number, name in enumerate(names):
                for other in range(self.OTHERS):
                    await beacon('false-%s-%s-%s' % (clock.now, number, other))
                if not await beacon(name):
                    waiting.append(name)
            return waiting

        caplog.set_level(logging.INFO)
        await server.services['data_svc'].store(Obfuscator(name='plain-text', description='', module='app.obfuscators.plain_text'))
        return agents

    @staticmethod
    def _log(caplog):
        return [record.getMessage() for record in caplog.records if 'later beacon' in record.getMessage()]

    async def test_one_save_is_enough_for_all_that_wait(self, clock, agents, caplog):
        """The first agent that comes makes the server save, and the first one after the pause does it for all others. The log
        says that they wait, but not for each of them."""
        waiting = await agents(['agent-%d' % number for number in range(self.AGENTS)])
        assert len(waiting) == self.AGENTS and len(self._log(caplog)) == 1
        clock.now += 1000
        assert await agents(waiting) == []
        assert clock.saves == 2

    async def test_whatever_fails_in_a_save(self, server, clock, watch, agents, caplog):
        """Each call that a save makes fails in turn, always the same one until all agents have been there twice."""
        steps, problems = [], {}
        watch.call = steps.append
        await server.services['app_svc'].save_state()
        steps = list(dict.fromkeys(steps))
        assert len(steps) >= 15, steps
        for number, (step, error) in enumerate(product(steps, self.ERRORS)):
            def fail(call, failing_step=step, error=error):
                if call == failing_step:
                    raise error

            clock.now += 1000
            watch.call = mock.Mock()
            waiting = await agents(['first'])  # it comes in the pause after a save that works
            assert waiting == ['first']
            watch.call, saves = fail, clock.saves
            caplog.clear()
            names = [*waiting, *('agent-%d-%d' % (number, count) for count in range(self.AGENTS))]
            waiting = await agents(names)
            clock.now += 1000
            waiting = await agents(waiting)
            failed = sum('Failed to save the state' in record.getMessage() for record in caplog.records)
            if waiting or failed != clock.saves - saves or not failed:
                problems[step, error] = waiting, failed, clock.saves - saves
            server.services['data_svc'].ram['agents'].clear()
        assert problems == {}


class TestAgentCalls:
    REQUESTS = 30  # of each kind, to each route
    WORK = 0.1  # the time that a request takes, as a part of the time that a save takes

    @staticmethod
    def _bodies(name):
        """What agents send: one that is new, and one that is known, with the results of a known and of an unknown command."""
        result = dict(output='', stderr='', exit_code='0', status='0', pid='1')
        beacons = [dict(paw=name, platform='linux', executors=['sh'], contact='http'), dict(paw=NAME, results=[dict(result, id=NAME)]),
                   dict(paw=NAME, results=[dict(result, id=name)])]
        return [BaseWorld.encode_string(json.dumps(beacon)) for beacon in beacons]

    async def test_saves_take_little_of_the_time(self, server, clock):
        """Many requests of all kinds, one after the other, to each route of the app: no more than one save, and then a
        twentieth of the time."""
        await server.services['data_svc'].store(Obfuscator(name='plain-text', description='', module='app.obfuscators.plain_text'))
        app = server.services['app_svc'].application
        routes = {(method, route.resource.canonical) for route in app.router.routes()
                  for method in (['GET', 'POST'] if route.method == '*' else [route.method])}
        client, problems, reached = test_utils.TestClient(server.client.server), {}, set()
        await client.start_server()
        for number, (method, path) in enumerate(sorted(routes)):
            clock.now, clock.saves = clock.now + 1000, 0
            start, agents = clock.now, len(server.services['data_svc'].ram['agents'])
            for body in (body for count in range(self.REQUESTS) for body in self._bodies('new-%s-%s' % (number, count))):
                async with client.request(method, path.replace('{', '').replace('}', ''), data=body, allow_redirects=False):
                    clock.now += self.WORK
            if clock.saves > 1 + (clock.now - start) / 20:
                problems[method, path] = clock.saves
            if len(server.services['data_svc'].ram['agents']) > agents:
                reached.add(path)
                assert clock.saves, 'A new agent got its first commands without a save: %s' % path
        assert problems == {}
        assert len(routes) >= 145 and len(reached) >= 2
