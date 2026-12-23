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

"""A fact or relationship stays with its team, whatever happens to the object that it belongs to.

One team changes, replaces and deletes its objects, in every order of two ways, and then deletes the rest. After each
step the other team finds what it found before, and nothing else.

- The ways come from the app: the routes of the v2 API for one object, the methods of the rest service that delete or
  save an object, and WHILE_RUNNING, which holds what else happens.
- The facts and relationships have every id that the stored objects hold as their source. Which of these ids belong to
  a team is what the other team does not find at first.
"""

import asyncio
import copy
import inspect
import itertools
import json
import os
import pickle
import re
from collections import defaultdict
from http import HTTPStatus
from pathlib import Path
from unittest import mock

import pytest
import yaml
from aiohttp import test_utils, web

from app.api.v2 import make_app
from app.api.v2.handlers.base_object_api import BaseObjectApi
from app.api.v2.handlers.fact_api import FactApi
from app.api.v2.managers.base_api_manager import BaseApiManager
from app.objects.c_ability import Ability
from app.objects.c_adversary import Adversary
from app.objects.c_agent import Agent
from app.objects.c_obfuscator import Obfuscator
from app.objects.c_objective import Objective
from app.objects.c_operation import Operation
from app.objects.c_planner import Planner
from app.objects.c_plugin import Plugin
from app.objects.c_schedule import Schedule
from app.objects.c_source import Source, SourceSchema
from app.objects.secondclass.c_executor import Executor
from app.objects.secondclass.c_fact import Fact
from app.objects.secondclass.c_link import Link
from app.objects.secondclass.c_relationship import Relationship
from app.service.app_svc import AppService
from app.service.contact_svc import ContactService
from app.service.data_svc import DataService
from app.service.event_svc import EventService
from app.service.file_svc import FileSvc
from app.service.knowledge_svc import KnowledgeService
from app.service.learning_svc import LearningService
from app.service.planning_svc import PlanningService
from app.service.rest_svc import RestService
from app.utility.base_object import BaseObject
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld

Access = BaseWorld.Access
TEAMS = (Access.RED, Access.BLUE)
HANDLERS = {'%s %s' % (route.method, route.resource.canonical): getattr(route.handler, '__self__', None)
            for route in make_app(mock.MagicMock()).router.routes() if route.method != 'HEAD'}
READ = [route for route, api in HANDLERS.items() if isinstance(api, FactApi) and re.fullmatch(r'GET /\w+', route)]
KINDS = {api.ram_key: api.id_property for api in HANDLERS.values() if isinstance(api, BaseObjectApi)}
WHILE_RUNNING = ('restart', 'run the schedules', 'go on with the operations', 'let the other team take the free ids',
                 'let agents of the other team come and go', 'turn off the plugin that brought them')


def _routes_for_objects():
    """{route: kind} of the v2 API for a whole object: make, replace, change and delete it."""
    return {route: api.ram_key for route, api in HANDLERS.items() if isinstance(api, BaseObjectApi) and not
            route.startswith('GET') and re.fullmatch(r'\w+ /\w+(/{%s})?' % api.id_property, route)}


def _methods_for_objects():
    """{name: kind} of the methods of the rest service that delete or save an object."""
    names = {name: re.fullmatch(r'(?:delete|persist)_(\w+?)(y?)', name) for name, _ in inspect.getmembers(RestService, inspect.isfunction)}
    return {name: match[1] + ('ies' if match[2] else 's') for name, match in names.items() if match}


class World:
    """The services with the objects of two teams, and a fact and a relationship for each id that an object has."""

    def __init__(self):
        self.files = {}  # {id of a fact source: its file}
        self.loop = asyncio.new_event_loop()
        self.run = self.loop.run_until_complete

    async def start(self):
        self.app_svc = AppService(web.Application())
        for service in (ContactService, EventService, LearningService, PlanningService):
            service()
        self.app_svc.get_service('event_svc').fire_event = mock.AsyncMock()
        self.app_svc.add_service('auth_svc', mock.Mock(is_request_authenticated=mock.AsyncMock(return_value=True),
                                                       get_permissions=mock.AsyncMock(side_effect=lambda _: self.access)))
        self.data_svc, self.knowledge_svc, self.rest_svc = DataService(), KnowledgeService(), RestService()
        FileSvc()
        self.app_svc.register_subapp('/api/v2', make_app(self.app_svc.get_services()))
        self.client = test_utils.TestClient(test_utils.TestServer(self.app_svc.application))
        await self.client.start_server()

    async def request(self, team, route, body=None, **ids):
        self.access = (team, Access.APP)
        method, path = route.split()
        async with self.client.request(method, '/api/v2' + path.format(**ids), json=body) as response:
            return response.status, await response.text()

    # What there is

    async def seed(self):
        for obj in (Objective(id='objective', name='default'), Planner(planner_id='planner', name='atomic', module='', params={}, description=''),
                    Adversary(adversary_id='adversary', name='empty'),
                    Operation(id='shared', name='shared', state='finished'),
                    Obfuscator(name='plain-text', description='', module='app.obfuscators.plain_text')):
            await self._store(obj, Access.APP)
        shared = await self._store_source(Access.APP)
        for team in TEAMS:
            await self._store_objects(team, shared)
        self.protected = defaultdict(set)
        for objects in self.data_svc.ram.values():
            for obj in objects:
                for object_id in sorted(self._ids(obj)):
                    await self._store_knowledge(obj.access, object_id)
                    self.protected[obj.access].add(object_id)
        for team in TEAMS:  # only a schedule has this fact source, and nothing of it is stored yet
            task = self._operation(team, 'of_scheduled', self._source(team, 'scheduled'))
            await self._store(Schedule(id='%s-schedule-scheduled' % team.name, schedule='* * * * *', task=task), team)
        self.before = {team: await self.found(team) for team in TEAMS}
        for team, other in (TEAMS, TEAMS[::-1]):
            self.protected[team] = {place for place in self.protected[team] if not any(place in item for item in self.before[other])}
        facts, relationships = await self.knowledge_svc.get_facts(criteria=None), await self.knowledge_svc.get_relationships(criteria=None)
        self.saved = pickle.dumps((self.data_svc.ram, facts, relationships))
        self.kept = pickle.loads(self.saved)[0]  # to make the objects again

    async def start_again(self):
        """Everything is as seed() has left it."""
        self.data_svc.ram, facts, relationships = pickle.loads(self.saved)
        await self._store_facts(facts, relationships)
        for name in os.listdir('data/sources'):
            os.remove(os.path.join('data/sources', name))
        for source in self.data_svc.ram['sources']:
            with open('data/sources/%s.yml' % source.id, 'w') as file:
                file.write(self.files[source.id])

    async def _store_facts(self, facts=(), relationships=()):
        """These, and no others."""
        for delete, add, items in ((self.knowledge_svc.delete_fact, self.knowledge_svc.add_fact, facts),
                                   (self.knowledge_svc.delete_relationship, self.knowledge_svc.add_relationship, relationships)):
            await delete(criteria=None)
            for item in items:
                await add(item)

    async def _store(self, obj, access):
        obj.access = access
        return await self.data_svc.store(obj)

    @staticmethod
    def _source(team, name):
        source_id = '%s-%s' % (team.name, name)
        facts = [Fact(trait, '<%s of %s>' % (trait, source_id)) for trait in ('one', 'two')]
        source = Source(id=source_id, name=source_id, facts=facts, relationships=[Relationship(facts[0], 'seeded', facts[1])])
        source.access = team
        return source

    def _operation(self, team, name, source):
        return Operation(id='%s-operation-%s' % (team.name, name), name=name, source=source, state='paused', access=team, group='',
                         adversary=self.data_svc.ram['adversaries'][0], planner=self.data_svc.ram['planners'][0])

    async def _store_source(self, access):
        source = await self._store(self._source(access, 'source'), access)
        self.files[source.id] = yaml.dump(SourceSchema().dump(source))
        return source

    async def _store_objects(self, team, shared):
        """A fact source, and one that was deleted. An operation and a schedule with each of them, with the shared one, and
        with a copy of a deleted one, as the v2 API makes it. An agent, and one object of each other kind."""
        for name, used in dict(stored=await self._store_source(team), shared=shared, deleted=self._source(team, 'deleted'),
                               copy=SourceSchema().load(SourceSchema().dump(self._source(team, 'copied')))).items():
            await self._store(self._operation(team, name, used), team)
            await self._store(Schedule(id='%s-schedule-%s' % (team.name, name), schedule='* * * * *', task=self._operation(team, 'of_' + name, used)), team)
        agent = Agent(paw='%s-agent' % team.name, group=team.name.lower(), sleep_min=1, sleep_max=2, watchdog=0)
        executor = Executor('sh', 'linux')
        agent.links.append(Link(id='%s-link' % team.name, paw=agent.paw, command='', executor=executor,
                                ability=Ability(ability_id='%s-ability' % team.name, executors=[executor])))
        await self._store(agent, team)
        for cls, name in ((Ability, 'ability_id'), (Adversary, 'adversary_id'), (Objective, 'id'), (Planner, 'planner_id')):
            object_id = '%s-%s' % (team.name, cls.__name__)
            await self._store(cls(**{name: object_id}, name=object_id, **(dict(module='', params={}) if cls is Planner else {})), team)

    def kinds_with_facts(self, team):
        """The kinds of objects whose ids, or those of what they hold, tell whose facts these are."""
        return {kind for kind, objects in self.kept.items() for obj in objects if obj.access == team and self._ids(obj) & self.protected[team]}

    def _ids(self, obj):
        """The ids of the object and of everything in it."""
        ids = {value for name, value in vars(obj).items() if name in KINDS.values() and value}
        for value in vars(obj).values():
            for part in value if isinstance(value, (list, tuple)) else [value]:
                if isinstance(part, BaseObject) and not isinstance(part, (Fact, Relationship)):
                    ids |= self._ids(part)
        return ids

    async def _store_knowledge(self, team, source):
        """Without a team, as earlier versions saved them. One relationship is in an operation that everyone sees."""
        def fact(name):
            return Fact(name, '<%s of %s>' % (name, source), source=source)

        await self.knowledge_svc.add_fact(fact('fact'))
        for name, origin in (('own', source), ('in the shared operation', 'shared')):
            await self.knowledge_svc.add_relationship(Relationship(fact(name), 'edge', Fact('end', 'end', source=source), origin=origin))

    # What a team finds

    async def found(self, team):
        found = set()
        for route in READ:
            status, answer = await self.request(team, route, dict(score=1))
            assert status == HTTPStatus.OK, answer
            found |= {'%s: %s' % (route, value) for value in re.findall('<[^<>]+>', answer)}
        return found

    # What a team does with its objects

    async def use(self, way, team):
        """Uses the way for each object of the team -> how often it was successful."""
        if way in WHILE_RUNNING:
            done = await getattr(self, '_' + way.replace(' ', '_'))(team)
            return 1 if done is None else done
        kind, id_property, access = WAYS[way], KINDS[WAYS[way]], (team, Access.APP)
        done = 0
        for obj in [obj for obj in self.kept[kind] if obj.access == team]:
            body, object_id = json.loads(json.dumps(obj.display, default=str)), getattr(obj, id_property)
            if way in METHODS:
                args = (dict(access=access), body) if way.startswith('persist_') else ({id_property: object_id}, dict(access=access))
                before = self._stored(kind)
                await getattr(self.rest_svc, way)(*args)
                done += self._stored(kind) != before or way.startswith('persist_')
            else:
                body = None if way.startswith('DELETE') else BaseApiManager._filter_loadable_fields(body, type(obj))
                status, answer = await self.request(team, way, body, **{id_property: object_id})
                assert status < 500, (way, answer)
                done += status < 400
        await self._settle()
        return done

    def _stored(self, kind):
        return {getattr(obj, KINDS[kind]) for obj in self.data_svc.ram[kind]}

    async def _settle(self):
        """Lets the operations start that were made."""
        tasks = [task for task in asyncio.all_tasks() if 'start_operation' in repr(task.get_coro())]
        await asyncio.gather(*tasks)

    async def _restart(self, team):
        plain = {kind: self.data_svc.ram[kind] for kind in ('plugins', 'obfuscators')}
        await self.data_svc.save_state()
        await self.knowledge_svc.save_state()
        self.data_svc.ram.update(copy.deepcopy(self.data_svc.schema))
        await self._store_facts()
        await self.knowledge_svc.restore_state()
        await self.data_svc.restore_state()
        self.data_svc.ram.update(plain)

    async def _run_the_schedules(self, team):
        with mock.patch('app.service.app_svc.asyncio.sleep', side_effect=asyncio.CancelledError):
            with pytest.raises(asyncio.CancelledError):
                await self.app_svc.run_scheduler()
        await self._settle()

    async def _go_on_with_the_operations(self, team):
        with mock.patch('app.service.app_svc.asyncio.sleep', mock.AsyncMock()):
            await self.app_svc.resume_operations()
        await self._settle()

    async def _let_the_other_team_take_the_free_ids(self, team):
        """It makes fact sources with the ids that nothing stored has, as far as the app lets it."""
        [other] = set(TEAMS) - {team}
        answers = [await self.request(other, 'POST /sources', dict(id=object_id, name='taken')) for object_id in self._all_ids(team)]
        return sum(status < 400 for status, _ in answers)

    async def _let_agents_of_the_other_team_come_and_go(self, team):
        """An agent chooses its paw: any id that no other agent has as its paw."""
        [other] = set(TEAMS) - {team}
        done = 0
        for paw in self._all_ids(team):
            if not await self.data_svc.locate('agents', dict(paw=paw)):
                await self._store(Agent(paw=paw, group=other.name.lower(), sleep_min=1, sleep_max=2, watchdog=0), other)
                status, answer = await self.request(other, 'DELETE /agents/{paw}', paw=paw)
                assert status < 400, answer
                done += 1
        return done

    def _all_ids(self, team):
        return sorted({object_id for objects in self.kept.values() for obj in objects if obj.access == team for object_id in self._ids(obj)})

    async def _turn_off_the_plugin_that_brought_them(self, team):
        """What the team has of the kinds that a plugin can bring is taken away, as if it had come from its data files."""
        brought = [obj for objects in self.data_svc.ram.values() for obj in objects if obj.access == team and hasattr(obj, 'plugin')]
        for obj in brought:
            obj.plugin = 'brought'
            if isinstance(obj, Source):  # its file is in the folder of the plugin, where nothing is found now
                Path('data/sources/%s.yml' % obj.id).unlink(missing_ok=True)
        await self.data_svc.remove_plugin_data(Plugin(name='brought'))
        return len(brought)


ROUTES, METHODS = _routes_for_objects(), _methods_for_objects()
WAYS = {**ROUTES, **METHODS}
DELETES = [{kind: way for way, kind in ways.items() if way.lower().startswith('delete')} for ways in (ROUTES, METHODS)]


@pytest.fixture(scope='module')
def world(tmp_path_factory):
    services, config, folder = dict(BaseService._services), dict(BaseWorld._app_configuration), os.getcwd()
    BaseWorld.apply_config('main', dict(encryption_key='key', crypt_salt='salt'))
    BaseWorld.apply_config('agents', dict(sleep_min=1, sleep_max=2, watchdog=0, untrusted_timer=90, deployments=[]))
    os.chdir(tmp_path_factory.mktemp('teams'))
    for kind in KINDS:
        os.makedirs(os.path.join('data', kind))

    async def start_operation(operation, services):
        await operation._init_source()

    world = World()
    try:
        with mock.patch.object(Operation, 'run', start_operation):
            world.run(world.start())
            world.run(world.seed())
            yield world
            world.run(world.client.close())
    finally:
        world.loop.close()
        os.chdir(folder)
        BaseWorld._app_configuration = config
        BaseService._services.clear()
        BaseService._services.update(services)


class TestFactsKeepTheirTeam:

    def test_what_is_found(self, world):
        """The ways and ids are those of the app. An id of no such object belongs to nobody."""
        assert len(READ) == 2 and set(WAYS.values()) <= set(KINDS)
        for team, other in (TEAMS, TEAMS[::-1]):
            assert world.kinds_with_facts(team) == {'agents', 'operations', 'schedules', 'sources'}
            assert len(world.protected[team]) >= 8, world.protected
            assert not any(other.name in item for item in world.before[team] if any(place in item for place in world.protected[other]))
        assert len([way for way, kind in WAYS.items() if kind in world.kinds_with_facts(TEAMS[0])]) >= 17

    @pytest.mark.parametrize('team, other', [TEAMS, TEAMS[::-1]], ids=lambda access: access.name)
    def test_in_every_order(self, world, team, other):
        """The rest is deleted with one API or the other, in turn, and the other way round for the other team."""
        ways = [way for way, kind in WAYS.items() if kind in world.kinds_with_facts(team)] + list(WHILE_RUNNING)
        done, problems = defaultdict(int), []
        for number, pair in enumerate(itertools.product(ways, repeat=2)):
            deletes = DELETES[(number + number // len(ways) + TEAMS.index(team)) % len(DELETES)]
            steps = (*pair, *(way for kind, way in sorted(deletes.items(), reverse=True) if way in ways))
            world.run(world.start_again())
            for last, way in enumerate(steps):
                done[way] += world.run(world.use(way, team))
                found = world.run(world.found(other))
                gained, lost = found - world.before[other], world.before[other] - found
                if lost or any(team.name in item for item in gained):
                    problems.append((steps[:last + 1], sorted(gained), sorted(lost)))
                    break
        assert problems == [], '%d orders of %d' % (len(problems), len(ways) ** 2)
        assert {way for way in ways if not done[way]} == set(), 'each way was used'
