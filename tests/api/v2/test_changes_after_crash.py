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
after the answer.

The routes that delete come from the app, and for the legacy API from the kinds of objects that are stored. The routes that
make or change an operation or a schedule come from the app too; CHANGES and LEGACY_CHANGES say what to send.
"""

import os
from datetime import datetime, timezone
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
        method, path = route.split()
        server.before = await server.stored()
        body = None if '{' in path else dict(edge=NAME) if 'relationships' in path else dict(trait=NAME)
        await server.request(method, '/api/v2' + '/'.join(NAME if part.startswith('{') else part for part in path.split('/')), body)
        deleted, back = await _deleted(server)
        assert deleted and not back

    async def test_legacy(self, server):
        """The same request for each kind. Kinds that this API cannot delete stay."""
        ids = dict(abilities='ability_id', adversaries='adversary_id', agents='paw')
        server.before = await server.stored()
        for kind in server.services['data_svc'].schema:
            await server.request('DELETE', '/api/rest', {'index': kind, ids.get(kind, 'id'): NAME}, refused=400)
        deleted, back = await _deleted(server)
        assert {kind for kind, _ in deleted} >= {'abilities', 'adversaries', 'agents', 'operations'} and not back


class TestChanged:
    def test_the_routes_are_found(self):
        assert set(CHANGES) == set(_routes(['PATCH', 'POST', 'PUT'], ('operations', 'schedules'))) - READS

    @pytest.mark.parametrize('request_line', [*CHANGES, *LEGACY_CHANGES])
    async def test_operations_and_schedules(self, server, request_line):
        before = await server.stored()
        method, target = request_line.split()
        if request_line in CHANGES:
            path = '/api/v2' + '/'.join(NAME if part.startswith('{') else part for part in target.split('/'))
            await server.request(method, path, CHANGES[request_line])
        else:
            await server.request(method, '/api/rest', dict(LEGACY_CHANGES[request_line], index=target))
        after = await server.stored()
        assert after != before
        await server.crash()
        assert await server.stored() == after
