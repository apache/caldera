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

"""Deleting one thing deletes only what belongs to it.

The ways to delete come from the app: the DELETE routes of the v2 API and the delete methods of the rest service, so a
new one is tested without a change here. The objects have ids that are easily mistaken for each other, and each object,
file, link, fact and relationship that is stored has to be the same after a delete, unless it belongs to what was
deleted. Two ways to delete the same kind of object take the same things away. The tables hold what the app cannot tell:

- FILES, OBJECTS: how to make an object of each kind.
- WITH_KNOWLEDGE: the kinds of objects whose facts and relationships are deleted with them.
- CHANGED_WITH: what else a delete changes.
"""

import glob
import inspect
import json
import os
import re
from http import HTTPStatus
from unittest import mock

import marshmallow as ma
import pytest
import yaml
from aiohttp import web

from app.api.v2 import make_app
from app.api.v2.handlers.base_object_api import BaseObjectApi
from app.objects.c_ability import Ability
from app.objects.c_adversary import Adversary
from app.objects.c_agent import Agent
from app.objects.c_objective import Objective
from app.objects.c_operation import Operation
from app.objects.c_schedule import Schedule
from app.objects.c_source import Source
from app.objects.secondclass.c_executor import Executor
from app.objects.secondclass.c_fact import Fact, WILDCARD_STRING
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
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld
from tests.stopped_clock import stopped_clock

Access = BaseWorld.Access
CONF = os.path.join(os.path.dirname(os.path.abspath(inspect.getfile(BaseWorld))), '..', '..', 'conf')

DELETED = ('one', 'o ne')
OTHERS = ('one-2', 'not-one', 'o_ne')
OF_THE_OTHER_TEAM = 'not-one'
OF_ANOTHER_OWNER = 'o ne'  # the fact source with the id of this operation does not belong to it
WITHOUT_AN_OBJECT = (WILDCARD_STRING, 'notes')

# kind: (class, content of its file)
FILES = {
    'abilities': (Ability, dict(tactic='discovery', executors=[dict(name='sh', platform='linux', command='whoami')])),
    'adversaries': (Adversary, dict(description='', atomic_ordering=['one', 'one-2'])),
    'objectives': (Objective, dict(description='', goals=[])),
    'sources': (Source, dict(facts=[dict(trait='same', value='same')])),
}
OBJECTS = {
    'agents': lambda object_id: Agent(paw=object_id, sleep_min=1, sleep_max=2, watchdog=0),
    'operations': lambda object_id: Operation(id=object_id, name=object_id, state='finished'),
    'schedules': lambda object_id: Schedule(id=object_id, schedule='0 0 1 1 *', task=Operation(name=object_id)),
}
WITH_KNOWLEDGE = ('operations', 'sources')
CHANGED_WITH = {
    'DELETE /abilities/{ability_id}': {('adversaries', '785baa02-df5d-450a-ab3a-1a863f22b4b0')},  # has all abilities
}


def _plural(name):
    return name[:-1] + 'ies' if name.endswith('y') else name + 's'


ROUTES = {'%s %s' % (route.method, route.resource.canonical): route.handler
          for route in make_app(mock.MagicMock()).router.routes()}
ID_PROPERTIES = {handler.__self__.ram_key: handler.__self__.id_property for handler in ROUTES.values()
                 if isinstance(getattr(handler, '__self__', None), BaseObjectApi)}
BY_ID = {route: route.split('/')[1] for route in ROUTES if route.startswith('DELETE ') and '{' in route}
BY_CRITERIA = [route for route in ROUTES if route.startswith('DELETE ') and '{' not in route]
BY_ID.update({name: _plural(name[len('delete_'):]) for name, _ in inspect.getmembers(RestService, inspect.isfunction)
              if name.startswith('delete_')})
CASES = {'%s %s' % (way, name): (way, name) for way in BY_ID for name in DELETED}
SEVERAL_WAYS = sorted({kind for kind in BY_ID.values() if list(BY_ID.values()).count(kind) > 1})
SAME_OWNER = [name for name in (*DELETED, *OTHERS) if name not in (OF_THE_OTHER_TEAM, OF_ANOTHER_OWNER)][:2]


def _object_id(kind, name):
    """Kinds with files may use the same id, the ids of the others are kept apart."""
    return name if kind in FILES else '%s %s' % (kind, name)


class Stored:
    """The services, with an object of each kind for each name, and what belongs to it."""

    def __init__(self):
        self.app_svc = AppService(web.Application())
        self.data_svc = DataService()
        self.knowledge_svc = KnowledgeService()
        for service in (ContactService, FileSvc, LearningService, PlanningService):
            service()
        self.rest_svc = RestService()
        EventService().fire_event = mock.AsyncMock()
        self.access = (Access.RED, Access.APP)
        self.app_svc.add_service('auth_svc', mock.Mock(is_request_authenticated=mock.AsyncMock(return_value=True),
                                                       get_permissions=mock.AsyncMock(return_value=self.access)))
        self.app_svc.register_subapp('/api/v2', make_app(self.app_svc.get_services()))

    async def seed(self):
        for name in (*DELETED, *OTHERS):
            access = Access.BLUE if name == OF_THE_OTHER_TEAM else Access.RED
            self._write('data/payloads/%s.yml' % name)
            for kind in FILES:
                await self._load(kind, name, access)
            for kind in OBJECTS:
                await self._store(kind, _object_id(kind, name), access)
            for source in {_object_id(kind, name) for kind in (*FILES, *OBJECTS)}:
                await self._learn(source, access)
            source = Source(id=_object_id('operations', name), name='facts of ' + name)
            source.access = Access.APP if name == OF_ANOTHER_OWNER else access
            await self.data_svc.store(source)
        for source in WITHOUT_AN_OBJECT:
            await self._learn(source, Access.APP)
        await self.data_svc.create_or_update_everything_adversary()

    @staticmethod
    def _write(path, text='text'):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'w') as f:
            f.write(text)

    async def _load(self, kind, name, access):
        cls, content = FILES[kind]
        content = dict(content, id=name, name='%s %s' % (kind, name))
        folder = content.get('tactic', '') if kind == 'abilities' else ''
        path = os.path.join('data', kind, folder, '%s.yml' % name)
        self._write(path, yaml.safe_dump([content] if kind == 'abilities' else content))
        if kind == 'abilities':
            await self.data_svc.load_ability_file(path, access)
        else:
            await self.data_svc.load_yaml_file(cls, path, access)

    async def _store(self, kind, object_id, access):
        obj = OBJECTS[kind](object_id)
        obj.access = access
        links = getattr(obj, 'chain', getattr(obj, 'links', None))
        if links is not None:
            executor = Executor('sh', 'linux')
            links.append(Link(id='link of %s' % object_id, command='', paw='', executor=executor,
                              ability=Ability(ability_id='one', executors=[executor])))
            self._write('data/results/link of %s' % object_id)
        self._write('data/facts/%s.yml' % object_id)
        await self.data_svc.store(obj)

    async def _learn(self, source, access):
        """The same fact and relationship for every source."""
        fact = Fact('same', 'same', source=source)
        relationship = Relationship(Fact('same', 'same', source=source), 'same', Fact('other', 'same', source=source), origin=source)
        fact.access = relationship.access = relationship.source.access = relationship.target.access = access
        await self.knowledge_svc.add_fact(fact)
        await self.knowledge_svc.add_relationship(relationship)

    async def everything(self):
        """{(kind, id): content} of all that is stored. A fact and a relationship has its source as id."""
        found = {('file', path): open(path, 'rb').read() for path in glob.glob('data/**', recursive=True) if os.path.isfile(path)}
        with stopped_clock():
            for kind, objects in self.data_svc.ram.items():
                for obj in objects:
                    found[kind, getattr(obj, ID_PROPERTIES.get(kind, 'unique'))] = self._text(obj)
                    for link in getattr(obj, 'chain', getattr(obj, 'links', ())):
                        found['link', link.id] = self._text(link)
        for fact in await self.knowledge_svc.get_facts(criteria=None):
            found['facts', fact.source] = self._text(fact)
        for relationship in await self.knowledge_svc.get_relationships(criteria=None):
            found['relationships', relationship.origin] = self._text(relationship)
        return found

    @staticmethod
    def _text(obj):
        shown = obj.flat_display if isinstance(obj, Relationship) else obj.display
        return json.dumps([shown, str(obj.access)], default=str, sort_keys=True)

    @staticmethod
    def belongs_to(kind, name):
        """What has to be gone after a delete, and what may be gone as well."""
        object_id = _object_id(kind, name)
        if kind not in ID_PROPERTIES:
            return {('file', 'data/%s/%s.yml' % (kind, name))}, set()
        own = {(kind, object_id)}
        if kind in FILES:
            folder = '%s/%s' % (kind, FILES[kind][1]['tactic']) if kind == 'abilities' else kind
            own.add(('file', 'data/%s/%s.yml' % (folder, name)))
        also = {('link', 'link of %s' % object_id), ('file', 'data/results/link of %s' % object_id),
                ('file', 'data/facts/%s.yml' % object_id)}
        if kind in WITH_KNOWLEDGE:
            also |= {('facts', object_id), ('relationships', object_id)}
        if kind == 'operations' and name != OF_ANOTHER_OWNER:
            own.add(('sources', object_id))  # it has the id of the operation
        return own, also


@pytest.fixture
async def stored(tmp_path, monkeypatch):
    services, config = dict(BaseService._services), dict(BaseWorld._app_configuration)
    for name, file_name in dict(main='default.yml', agents='agents.yml', payloads='payloads.yml').items():
        BaseWorld.apply_config(name, BaseWorld.strip_yml(os.path.join(CONF, file_name))[0])
    monkeypatch.chdir(tmp_path)
    everything = Stored()
    await everything.seed()
    yield everything
    BaseWorld._app_configuration = config
    BaseService._services.clear()
    BaseService._services.update(services)


class TestDeleteScope:
    def test_tables_match_the_app(self):
        """Each kind of object that can be deleted is made, and each way to delete is tested."""
        deleted = set(BY_ID.values())
        assert deleted & set(ID_PROPERTIES) <= {*FILES, *OBJECTS}
        assert deleted - set(ID_PROPERTIES) == {'payloads'}
        assert {*FILES, *OBJECTS, *WITH_KNOWLEDGE} <= set(ID_PROPERTIES)
        assert set(CHANGED_WITH) <= set(BY_ID)
        assert len(BY_ID) >= 11 and len(BY_CRITERIA) >= 2 and len(SEVERAL_WAYS) >= 4

    async def test_every_object_is_stored(self, stored):
        everything = await stored.everything()
        for kind in (*FILES, *OBJECTS, 'payloads'):
            for name in (*DELETED, *OTHERS):
                own, also = stored.belongs_to(kind, name)
                assert own <= set(everything), (kind, name)
                assert {key for key in also if key[0] in ('facts', 'relationships')} <= set(everything)
        assert {('facts', source) for source in WITHOUT_AN_OBJECT} <= set(everything)

    @pytest.mark.parametrize('case_id', CASES)
    async def test_delete_one(self, stored, aiohttp_client, case_id):
        way, name = CASES[case_id]
        kind = BY_ID[way]
        own, also = stored.belongs_to(kind, name)
        before = await stored.everything()
        await self._delete(stored, aiohttp_client, way, name)
        after = await stored.everything()
        gone = set(before) - set(after)
        changed = {key for key in set(before) & set(after) if before[key] != after[key]}
        assert (gone - own - also, set(after) - set(before)) == (set(), set()), 'more than what belongs to it'
        assert changed == CHANGED_WITH.get(way, set())
        assert own <= gone
        if way.startswith('DELETE '):
            assert {key for key in also if key[0] in ('facts', 'relationships')} <= gone

    @staticmethod
    async def _delete(stored, aiohttp_client, way, name):
        kind = BY_ID[way]
        if way.startswith('DELETE '):
            deleted_id = _object_id(kind, name) if kind in ID_PROPERTIES else name + '.yml'
            client = await aiohttp_client(stored.app_svc.application)
            answer = await client.delete('/api/v2' + re.sub(r'{\w+}', deleted_id, way.split()[1]))
            assert answer.status == HTTPStatus.NO_CONTENT
        else:
            await getattr(stored.rest_svc, way)({ID_PROPERTIES[kind]: _object_id(kind, name)}, dict(access=stored.access))

    @pytest.mark.parametrize('kind', SEVERAL_WAYS)
    async def test_every_way_takes_the_same_things_away(self, stored, aiohttp_client, kind):
        """Each way deletes another object. What is gone then differs only in the name."""
        ways, gone = [way for way in BY_ID if BY_ID[way] == kind], {}
        for way, name in zip(ways, SAME_OWNER, strict=True):
            before = await stored.everything()
            await self._delete(stored, aiohttp_client, way, name)
            assert ('sources', _object_id('operations', name)) in before
            gone[way] = {(what, key.replace(name, '<name>')) for what, key in set(before) - set(await stored.everything())}
        assert len(gone) > 1 and len({frozenset(things) for things in gone.values()}) == 1, gone

    @pytest.mark.parametrize('route', BY_CRITERIA)
    async def test_delete_by_criteria(self, stored, aiohttp_client, route):
        """All texts of a fact or relationship name that one, also if others have the same content."""
        kind = route.split('/')[-1]
        schema = next(s['schema'] for s in ROUTES[route].__schemas__ if s['location'] == 'json')
        client = await aiohttp_client(stored.app_svc.application)
        items = await getattr(stored.knowledge_svc, 'get_' + kind)(criteria=None)
        items = [item for item in items if item.access in stored.access]
        assert len(items) > len(DELETED) + len(WITHOUT_AN_OBJECT)
        for item in items:
            criteria = {name: getattr(item, name) for name, field in schema.load_fields.items()
                        if isinstance(field, ma.fields.String) and getattr(item, name) is not None}
            before = await stored.everything()
            answer = await client.delete('/api/v2' + route.split()[1], json=criteria)
            assert (answer.status, len((await answer.json())['removed'])) == (HTTPStatus.OK, 1), criteria
            after = await stored.everything()
            assert set(before) - set(after) == {(kind, item.source if kind == 'facts' else item.origin)}
            assert after == {key: before[key] for key in after}
