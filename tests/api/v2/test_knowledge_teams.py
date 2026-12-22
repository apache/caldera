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

"""Uses each route for facts and relationships as the users of two teams do: a user reads and changes what belongs to
the own team and to everyone, and what belongs to the other team is neither shown nor changed.

The routes come from the app, so a new route is tested without a change here: a route is about facts or relationships if
its path or one of its schemas says so. PLACES has each kind of id a fact can have as its source.
"""

import asyncio
import itertools
import json
import os
import re
from collections import namedtuple
from http import HTTPStatus
from unittest import mock

import pytest
from aiohttp import test_utils, web
from argon2 import PasswordHasher

from app.api.v2 import make_app
from app.api.v2.handlers.fact_api import FactApi
from app.objects.c_ability import Ability
from app.objects.c_agent import Agent
from app.objects.c_operation import Operation
from app.objects.c_source import Source
from app.objects.secondclass.c_executor import Executor
from app.objects.secondclass.c_fact import Fact, FactSchema, FactUpdateRequestSchema, WILDCARD_STRING
from app.objects.secondclass.c_link import Link
from app.objects.secondclass.c_relationship import Relationship, RelationshipSchema, RelationshipUpdateSchema
from app.service.app_svc import AppService
from app.service.auth_svc import CONFIG_API_KEY_BLUE, CONFIG_API_KEY_RED, HEADER_API_KEY, AuthService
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

Access = BaseWorld.Access
Caller = namedtuple('Caller', 'teams key')
Place = namedtuple('Place', 'id exists')

TEAMS = dict(red=Access.RED, blue=Access.BLUE)
PASSWORDS = {name: 'password of %s' % name for name in ('user', CONFIG_API_KEY_RED, CONFIG_API_KEY_BLUE)}
HASHES = {name: PasswordHasher(time_cost=1, memory_cost=8, parallelism=1).hash(password) for name, password in PASSWORDS.items()}
CALLERS = {
    'red user': Caller(('red',), None),
    'blue user': Caller(('blue',), None),
    'red API key': Caller(('red',), CONFIG_API_KEY_RED),
    'blue API key': Caller(('blue',), CONFIG_API_KEY_BLUE),
    'user of both teams': Caller(('red', 'blue'), None),
}
SCHEMAS = {
    'fact': (FactSchema, FactUpdateRequestSchema),
    'relationship': (RelationshipSchema, RelationshipUpdateSchema),
}


def _places(owner):
    """Where the facts and relationships of an owner are: a team, or 'every' for what both teams share."""
    places = {
        'operation': Place('operation-of-%s' % owner, True),
        'fact source': Place('source-of-%s' % owner, True),
        'no operation': Place(WILDCARD_STRING, False),
    }
    if owner in TEAMS:
        places.update({
            'agent': Place('agent-of-%s' % owner, True),
            'link of an agent': Place('link-of-%s' % owner, True),
            'deleted fact source of an operation': Place('copied-source-of-%s' % owner, True),
            'deleted operation': Place('deleted-operation-of-%s' % owner, False),
            'deleted agent': Place('deleted-link-of-%s' % owner, False),
            'unknown id': Place('notes', False),
        })
    return places


PLACES = {owner: _places(owner) for owner in (*TEAMS, 'every')}
IDS = sorted({place.id for places in PLACES.values() for place in places.values()})
EXISTING = {place.id for places in PLACES.values() for place in places.values() if place.exists}
ADDED_BY_USER = ('no operation', 'unknown id')
LEARNED = ('deleted operation', 'deleted agent')


def _schemas(handler):
    responses = getattr(handler, '__apispec__', {}).get('responses', {}).values()
    return [s['schema'] for s in (*getattr(handler, '__schemas__', []), *responses) if s.get('schema')]


def _kind(path, handler):
    """'fact' or 'relationship' if the route is about them, else None."""
    for kind, schemas in SCHEMAS.items():
        if any(kind in part for part in path.split('/')) or any(isinstance(s, schemas) for s in _schemas(handler)):
            return kind


def _knowledge_routes():
    """{route: kind} of the app."""
    routes = {}
    for route in make_app(mock.MagicMock()).router.routes():
        kind = _kind(route.resource.canonical, route.handler)
        if kind and route.method != 'HEAD':
            routes['%s %s' % (route.method, route.resource.canonical)] = kind
    return routes


ROUTES = _knowledge_routes()
LISTS = [route for route in ROUTES if route.startswith('GET') and '{' not in route]


class Server:
    """The v2 API with its login and two teams, in a data folder of its own. The facts and relationships hold the name
    of their owner and place as value, so that an answer tells whose they are."""

    def __init__(self):
        self.loop = asyncio.new_event_loop()
        self.run = self.loop.run_until_complete

    async def start(self):
        app_svc = AppService(web.Application())
        self.auth_svc, self.data_svc, self.knowledge_svc = AuthService(), DataService(), KnowledgeService()
        for service in (ContactService, FileSvc, LearningService, PlanningService, RestService):
            service()
        EventService().fire_event = self._fire_event
        self.app = app_svc.application
        await self.auth_svc.apply(self.app, {'red': {'red user': HASHES['user']}, 'blue': {'blue user': HASHES['user']}})
        both = self.auth_svc.User('user of both teams', HASHES['user'], (*TEAMS, 'app'))
        self.auth_svc.user_map[both.username] = both
        await self.auth_svc.set_login_handlers(app_svc.get_services())
        self.app.router.add_post('/enter', self.auth_svc.login_user)
        app_svc.register_subapp('/api/v2', make_app(app_svc.get_services()))
        server = test_utils.TestServer(self.app)
        self.clients = {}
        for name, caller in CALLERS.items():
            headers = {HEADER_API_KEY: PASSWORDS[caller.key]} if caller.key else {}
            self.clients[name] = test_utils.TestClient(server, headers=headers)
            await self.clients[name].start_server()
            if not caller.key:
                login = dict(username=name, password=PASSWORDS['user'])
                await self.clients[name].post('/enter', data=login, allow_redirects=False)

    async def _fire_event(self, **kwargs):
        """Events are sent as JSON."""
        self.last_event = json.loads(json.dumps(kwargs))

    async def stop(self):
        for client in self.clients.values():
            await client.close()
        tasks = asyncio.all_tasks() - {asyncio.current_task()}
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def request(self, caller, route, body=None, **ids):
        method, path = route.split()
        async with self.clients[caller].request(method, '/api/v2' + path.format(**ids), json=body) as response:
            return response.status, await response.text()

    async def seed(self):
        """Store a fact and a relationship in each place of each owner."""
        for objects in self.data_svc.ram.values():
            objects.clear()
        for delete in (self.knowledge_svc.delete_fact, self.knowledge_svc.delete_relationship):
            await delete(criteria=None)
        for owner in PLACES:
            await self._store_objects(owner, TEAMS.get(owner, Access.APP))
            for name, place in PLACES[owner].items():
                await self._store_knowledge(owner, name, place)

    async def _store_objects(self, owner, access):
        def named(cls, kind, **kwargs):
            obj = cls(id='%s-of-%s' % (kind, owner), name=owner, **kwargs)
            obj.access = access
            return obj

        self.data_svc.ram['sources'].append(named(Source, 'source'))
        self.data_svc.ram['operations'].append(named(Operation, 'operation'))
        if owner in TEAMS:
            self.data_svc.ram['operations'][-1].source = named(Source, 'copied-source')
            for deleted, prefix in ((True, 'deleted-'), (False, '')):
                agent = Agent(paw='%sagent-of-%s' % (prefix, owner), group=owner)
                executor = Executor('sh', 'linux')
                link = Link(paw=agent.paw, ability=Ability(ability_id='1', executors=[executor]), command='',
                            executor=executor, id='%slink-of-%s' % (prefix, owner))
                agent.links.append(link)
                self.data_svc.ram['agents'].append(agent)
                if deleted:
                    await link.create_relationships([self.relationship(owner, 'deleted agent')], None)
                    await link.create_relationships([self.relationship(owner, 'deleted operation')],
                                                    named(Operation, 'deleted-operation'))
                    self.data_svc.ram['agents'].remove(agent)

    async def _store_knowledge(self, owner, name, place):
        if owner in TEAMS and name in ADDED_BY_USER:
            body = dict(source=self.end(owner, name, 'source'), edge='seeded', target=self.end(owner, name, 'target'),
                        origin=place.id)
            status, answer = await self.request('%s user' % owner, 'POST /relationships', body)
            assert status == HTTPStatus.OK, answer
        elif name not in LEARNED:
            relationship = self.relationship(owner, name)
            relationship.origin = relationship.source.source = relationship.target.source = place.id
            for fact in (relationship.source, relationship.target):
                await self.knowledge_svc.add_fact(fact)
            await self.knowledge_svc.add_relationship(relationship)

    @staticmethod
    def end(owner, name, trait):
        return dict(trait=trait, value='<%s: %s>' % (owner, name))

    def relationship(self, owner, name):
        ends = [Fact(**self.end(owner, name, trait)) for trait in ('source', 'target')]
        return Relationship(source=ends[0], edge='seeded', target=ends[1])

    async def stored(self):
        """Each stored fact and relationship as text."""
        items = [*await self.knowledge_svc.get_facts(criteria=None),
                 *await self.knowledge_svc.get_relationships(criteria=None)]
        return ['%s %s' % (item._knowledge_id, json.dumps(self._display(item), default=str)) for item in items]

    @staticmethod
    def _display(item):
        return item.flat_display if isinstance(item, Relationship) else item.display


def _shown(text):
    """The owners and places named in an answer."""
    return set(re.findall(r'<(\w+): ([\w ]+)>', text))


def _belonging_to(caller, source=None):
    """The owners and places the caller may see, of one source only if it is given. What belongs to no operation is
    found with every source."""
    return {(owner, name) for owner in (*CALLERS[caller].teams, 'every') for name, place in PLACES[owner].items()
            if source in (None, place.id) or place.id == WILDCARD_STRING}


def _refused(caller):
    """The ids of the objects of the other team."""
    return {place.id for team in TEAMS if team not in CALLERS[caller].teams for place in PLACES[team].values() if place.exists}


@pytest.fixture(scope='module')
def running_server(tmp_path_factory):
    services, config, folder = dict(BaseService._services), dict(BaseWorld._app_configuration), os.getcwd()
    BaseWorld.apply_config('main', {**HASHES, 'encryption_key': 'key', 'crypt_salt': 'salt'})
    os.chdir(tmp_path_factory.mktemp('teams'))
    os.mkdir('data')
    server = Server()
    try:
        server.run(server.start())
        yield server
    finally:
        server.run(server.stop())
        server.loop.close()
        os.chdir(folder)
        BaseWorld._app_configuration = config
        BaseService._services.clear()
        BaseService._services.update(services)


@pytest.fixture
def server(running_server):
    running_server.run(running_server.seed())
    return running_server


def _routes(method, with_id=None):
    return pytest.mark.parametrize('route', [r for r in ROUTES if r.split()[0] == method and
                                             with_id in (None, '{' in r)])


def test_every_route_is_tested():
    """A route with another method needs a test in TestKnowledgeOfTwoTeams."""
    fact_api = {'%s %s' % (route.method, route.resource.canonical) for route in make_app(mock.MagicMock()).router.routes()
                if isinstance(getattr(route.handler, '__self__', None), FactApi) and route.method != 'HEAD'}
    assert fact_api and fact_api <= set(ROUTES)
    assert {route.split()[0] for route in ROUTES} == {'GET', 'POST', 'PATCH', 'DELETE'}
    assert set(ROUTES.values()) == set(SCHEMAS)


@pytest.mark.parametrize('caller', CALLERS)
class TestKnowledgeOfTwoTeams:
    @staticmethod
    def _request(server, caller, route, body=None, **ids):
        """Sends a request -> (status, owners and places in the answer, those of the stored objects it changed)."""
        before = server.run(server.stored())
        status, answer = server.run(server.request(caller, route, body, **ids))
        after = server.run(server.stored())
        assert status < 500, answer
        return status, _shown(answer), _shown(' '.join(set(before) ^ set(after)))

    @staticmethod
    def _origin(route):
        return 'origin' if ROUTES[route] == 'relationship' else 'source'

    @staticmethod
    def _criteria(route):
        """Criteria that match everything."""
        return dict(edge='seeded') if ROUTES[route] == 'relationship' else dict(limit_count=-1)

    def _all_criteria(self, route):
        """Criteria, and the source they name."""
        yield self._criteria(route), None
        for source in IDS:
            yield {**self._criteria(route), self._origin(route): source}, source

    @_routes('GET', with_id=False)
    def test_list(self, server, caller, route):
        for criteria, source in self._all_criteria(route):
            status, shown, changed = self._request(server, caller, route, criteria)
            assert (status, shown, changed) == (HTTPStatus.OK, _belonging_to(caller, source), set()), criteria

    @_routes('GET', with_id=True)
    def test_list_of_an_operation(self, server, caller, route):
        names = re.findall(r'{(\w+)}', route)
        for source in set(IDS) - {WILDCARD_STRING}:
            expected = (HTTPStatus.FORBIDDEN, set(), set()) if source in _refused(caller) else \
                (HTTPStatus.OK, _belonging_to(caller, source), set())
            assert self._request(server, caller, route, **dict.fromkeys(names, source)) == expected, source

    @_routes('POST')
    def test_add(self, server, caller, route):
        added = {('new', 'one')}
        body = server.end('new', 'one', 'source')
        if ROUTES[route] == 'relationship':
            body = dict(source=body, edge='new', target=server.end('new', 'one', 'target'))
        for source in [None, *IDS]:
            server.run(server.seed())
            place = {self._origin(route): source} if source else {}
            expected = (HTTPStatus.FORBIDDEN, set(), set()) if source in _refused(caller) else (HTTPStatus.OK, added, added)
            assert self._request(server, caller, route, {**body, **place}) == expected, source

    @_routes('PATCH')
    def test_update(self, server, caller, route):
        updates = [dict(score=7)]
        if ROUTES[route] == 'relationship':
            updates += [dict(source=dict(score=8)), dict(target=dict(score=9))]
        for update in updates:
            for criteria, source in self._all_criteria(route):
                server.run(server.seed())
                own = _belonging_to(caller, source)
                assert self._request(server, caller, route, dict(criteria=criteria, updates=update)) == \
                    (HTTPStatus.OK, own, own), (criteria, update)

    @_routes('PATCH')
    def test_move(self, server, caller, route):
        """What a user moves belongs to the new operation, or stays with the team if there is no such object. A place
        of the other team is refused."""
        own = _belonging_to(caller)
        moves = [lambda source: {self._origin(route): source}]
        if ROUTES[route] == 'relationship':
            moves += [lambda source: dict(source=dict(source=source)), lambda source: dict(target=dict(source=source))]
        for source, move in itertools.product(IDS, moves):
            server.run(server.seed())
            body = dict(criteria=self._criteria(route), updates=move(source))
            status, shown, changed = self._request(server, caller, route, body)
            if source in _refused(caller):
                assert (status, shown, changed) == (HTTPStatus.FORBIDDEN, set(), set()), body
                continue
            assert (status, shown) == (HTTPStatus.OK, own), body
            for other, listed in itertools.product(CALLERS, LISTS):
                may_see = _belonging_to(other) | (own if source in EXISTING - _refused(other) else set())
                assert self._request(server, other, listed, self._criteria(listed))[1] <= may_see, (body, other)

    @_routes('DELETE')
    def test_delete(self, server, caller, route):
        for criteria, source in self._all_criteria(route):
            server.run(server.seed())
            own = _belonging_to(caller, source)
            assert self._request(server, caller, route, criteria) == (HTTPStatus.OK, own, own), criteria

    @pytest.mark.parametrize('name, path', [('operation', '/operations/{id}'), ('fact source', '/sources/{id}')])
    def test_delete_with_the_operation(self, server, caller, name, path):
        """Only what belongs to the deleted object, or to no operation, is deleted with it."""
        for team in CALLERS[caller].teams:
            server.run(server.seed())
            place = PLACES[team][name]
            own = _belonging_to(caller, place.id)
            assert self._request(server, caller, 'DELETE %s' % path, id=place.id) == (HTTPStatus.NO_CONTENT, set(), own)


class TestSameKnowledgeOfTwoTeams:
    """Each team may have the same fact or relationship, and keeps its own when the other one changes."""

    @pytest.fixture(params=[None, 'notes'])
    def added(self, server, request):
        """Both teams have added a fact and a relationship: {path: criteria that match it}."""
        fact = dict(trait='same', value='<same: fact>')
        relationship = dict(source=dict(trait='one', value='<same: one>'), edge='same', target=dict(trait='two', value='2'))
        if request.param:
            fact['source'] = relationship['origin'] = request.param
        for team in TEAMS:
            for path, body in (('/facts', fact), ('/relationships', relationship)):
                status, answer = server.run(server.request('%s user' % team, 'POST ' + path, body))
                assert (status, len(json.loads(answer)['added'])) == (HTTPStatus.OK, 1), answer
        return {'/facts': dict(trait='same'), '/relationships': dict(edge='same')}

    @staticmethod
    def _found(server, team, path, criteria):
        status, answer = server.run(server.request('%s user' % team, 'GET ' + path, criteria))
        assert status == HTTPStatus.OK, answer
        return json.loads(answer)['found']

    @pytest.mark.parametrize('path', ['/facts', '/relationships'])
    def test_update_and_delete(self, server, added, path):
        criteria = added[path]
        body = dict(criteria=criteria, updates=dict(score=5))
        assert server.run(server.request('red user', 'PATCH ' + path, body))[0] == HTTPStatus.OK
        assert [[item['score'] for item in self._found(server, team, path, criteria)] for team in TEAMS] == [[5], [1]]
        assert server.run(server.request('blue user', 'DELETE ' + path, criteria))[0] == HTTPStatus.OK
        assert [[item['score'] for item in self._found(server, team, path, criteria)] for team in TEAMS] == [[5], []]

    @pytest.mark.parametrize('team', TEAMS)
    def test_event_of_an_update(self, server, added, team):
        """It tells the criteria and updates of the user."""
        body = dict(criteria=dict(trait='same'), updates=dict(score=5))
        assert server.run(server.request('%s user' % team, 'PATCH /facts', body))[0] == HTTPStatus.OK
        assert server.last_event == dict(exchange='fact', queue='updated', **body)

    def test_added_again(self, server, added):
        for path, criteria in added.items():
            [item] = self._found(server, 'red', path, criteria)
            body = {key: item[key] for key in ('trait', 'value', 'edge', 'target', 'source', 'origin') if key in item}
            assert server.run(server.request('red API key', 'POST ' + path, body))[0] == HTTPStatus.OK
            assert [len(self._found(server, team, path, criteria)) for team in TEAMS] == [1, 1]

    @pytest.mark.parametrize('name', PLACES)
    def test_an_operation_uses_it_once(self, server, added, name):
        """An operation uses what was added without an operation, and its own team's copy if there are two."""
        [operation] = server.run(server.data_svc.locate('operations', dict(name=name)))
        used = [fact.access for fact in server.run(operation.all_facts()) if fact.trait == 'same']
        if self._found(server, 'red', '/facts', added['/facts'])[0]['source'] == WILDCARD_STRING:
            assert used == [TEAMS.get(name, Access.RED)]
        else:
            assert used == []

    def test_saved_state(self, server, added):
        """The teams are saved with the facts and relationships."""
        before = {(team, path): self._found(server, team, path, added[path]) for team in TEAMS for path in added}
        server.run(server.knowledge_svc.save_state())
        for delete in (server.knowledge_svc.delete_fact, server.knowledge_svc.delete_relationship):
            server.run(delete(criteria=None))
        server.run(server.knowledge_svc.restore_state())
        assert {(team, path): self._found(server, team, path, added[path]) for team in TEAMS for path in added} == before


class TestWhatAnIdStandsFor:
    """An id can stand for several objects, and a relationship for facts of several places."""

    @staticmethod
    def _shown(server, caller, listed, source=None):
        criteria = dict(edge='seeded') if ROUTES[listed] == 'relationship' else dict(limit_count=-1)
        if source:
            criteria['origin' if ROUTES[listed] == 'relationship' else 'source'] = source
        status, answer = server.run(server.request(caller, listed, criteria))
        assert status == HTTPStatus.OK, answer
        return _shown(answer)

    @staticmethod
    def _add(server, kind, id, team):
        """Another object of the team with that id."""
        if kind == 'agent':
            obj = Agent(paw=id, group=team)
        else:
            obj = dict(operation=Operation, source=Source)[kind](id=id, name='another')
            obj.access = TEAMS[team]
        server.data_svc.ram[kind + 's'].append(obj)

    def test_ends_of_a_relationship(self, server):
        """A relationship that was moved to a shared operation is shown to those who see the facts it connects."""
        body = dict(criteria=dict(origin='operation-of-red'), updates=dict(origin='operation-of-every'))
        assert server.run(server.request('red user', 'PATCH /relationships', body))[0] == HTTPStatus.OK
        shown = {team: ('red', 'operation') in self._shown(server, '%s user' % team, 'GET /relationships') for team in TEAMS}
        assert shown == dict(red=True, blue=False)

    @pytest.mark.parametrize('kind', ['agent', 'operation', 'source'])
    @pytest.mark.parametrize('name', ['operation', 'fact source'])
    @pytest.mark.parametrize('listed', LISTS)
    def test_same_id_as_an_object_of_the_other_team(self, server, listed, name, kind):
        place = PLACES['red'][name].id
        self._add(server, kind, place, 'blue')
        assert ('red', name) not in self._shown(server, 'blue user', listed, place)
        if kind == 'agent':
            assert ('red', name) in self._shown(server, 'red user', listed, place)

    @pytest.mark.parametrize('kind', ['agent', 'operation', 'source'])
    @pytest.mark.parametrize('name', PLACES['every'])
    def test_same_id_as_a_shared_object(self, server, name, kind):
        """What everyone shares stays shared, also what was added without an operation."""
        place = PLACES['every'][name].id
        self._add(server, kind, place, 'blue')
        for team, listed in itertools.product(TEAMS, LISTS):
            assert ('every', name) in self._shown(server, '%s user' % team, listed, place)
            path = '/%ss' % ROUTES[listed]
            if place != WILDCARD_STRING:
                assert server.run(server.request('%s user' % team, 'GET %s/{id}' % path, id=place))[0] == HTTPStatus.OK
        fact = dict(server.end('new', 'one', 'source'), source=place)
        status, answer = server.run(server.request('red user', 'POST /facts', fact))
        assert (status, _shown(answer)) == (HTTPStatus.OK, {('new', 'one')})

    @pytest.mark.parametrize('listed', LISTS)
    def test_learned_about_a_shared_fact(self, server, listed):
        """The other team sees the shared fact, not what was learned about it."""
        link = next(agent for agent in server.data_svc.ram['agents'] if agent.paw == 'agent-of-red').links[0]
        operation = Operation(id='another', name='another', source=Source(id='source-of-every'), access=Access.RED)
        ends = [Fact(**server.end(owner, 'fact source', trait)) for owner, trait in (('every', 'source'), ('red', 'learned'))]
        server.run(link.create_relationships([Relationship(source=ends[0], edge='seeded', target=ends[1])], operation))
        assert {owner for owner, _ in self._shown(server, 'blue user', listed)} == {'blue', 'every'}
        assert ('red', 'fact source') in self._shown(server, 'red user', listed, 'another')
