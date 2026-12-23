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

"""After a restart, what belongs to a team (RED or BLUE) has a fact source of that team or a shared one, whatever it was
saved with. Everything else is as it was saved.

What can have a fact source is found in the schemas of the stored objects, so a new kind is tested without a change here.
"""

import inspect
import json
import pkgutil
import re
from importlib import import_module
from itertools import product
from unittest import mock

import marshmallow as ma
import pytest

import app.objects
from app.objects.c_operation import Operation
from app.objects.c_schedule import Schedule
from app.objects.c_source import Source, SourceSchema
from app.objects.interfaces.i_object import FirstClassObjectInterface
from app.objects.secondclass.c_fact import Fact
from app.objects.secondclass.c_link import Link
from app.objects.secondclass.c_relationship import Relationship
from app.objects.secondclass.c_rule import Rule
from app.service.app_svc import AppService
from app.service.data_svc import DataService
from app.service.file_svc import FileSvc
from app.service.knowledge_svc import KnowledgeService
from app.service.rest_svc import RestService
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld
from app.utility.rule_set import RuleAction

Access = BaseWorld.Access
TEAMS = (Access.RED, Access.BLUE)
# How it was saved: with the stored fact source, with one that was deleted later, or with a copy of the stored one
FORMS = ('stored', 'deleted', 'copy')


@pytest.fixture
def start(init_base_world, monkeypatch, tmp_path):
    """Starts the services as the server does, in a new folder -> its DataService."""
    monkeypatch.setattr(BaseService, '_services', {})
    file_svc = FileSvc()
    monkeypatch.chdir(tmp_path)
    (tmp_path / 'data').mkdir()

    def start():
        data_svc = file_svc.data_svc = DataService()
        data_svc.add_service('file_svc', file_svc)
        data_svc.add_service('event_svc', mock.AsyncMock())
        KnowledgeService()
        RestService()
        return data_svc
    return start


async def _restart(data_svc, start):
    await data_svc.save_state()
    await data_svc.get_service('knowledge_svc').save_state()
    data_svc = start()
    await data_svc.get_service('knowledge_svc').restore_state()
    await data_svc.restore_state()
    return data_svc


def _source(access, form='stored'):
    """A fact source that has the name of its team in every text."""
    text = '%s fact source of %s' % (form, access.name)
    fact = Fact(trait='host', value=text)
    source = Source(id=text, name=text, facts=[fact], rules=[Rule(action=RuleAction.DENY, trait='host', match=text)],
                    relationships=[Relationship(source=fact, edge='has', target=Fact(trait='port', value=text))])
    source.access = access
    return source


def _paths(schema):
    """The fields that lead from an object with this schema to a fact source."""
    for name, field in schema.fields.items():
        field = getattr(field, 'inner', field)
        if isinstance(field, ma.fields.Nested):
            if isinstance(field.schema, SourceSchema):
                yield (name,)
            yield from ((name, *path) for path in _paths(field.schema))


def _kinds():
    """[(class, fields)] of everything that is stored and can have a fact source."""
    modules = [import_module('app.objects.%s' % module.name) for module in pkgutil.iter_modules(app.objects.__path__) if not module.ispkg]
    return [(cls, path) for module in modules for _, cls in inspect.getmembers(module, inspect.isclass)
            if issubclass(cls, FirstClassObjectInterface) and cls.__module__ == module.__name__ and cls.schema for path in _paths(cls.schema)]


def _data(schema, path, source):
    """What the schema loads for an object with this fact source: no more than it needs."""
    if not path:
        return schema.dump(source)
    data = {name: field.metadata.get('example', 'example') for name, field in schema.fields.items() if field.required}
    return {**data, path[0]: _data(schema.fields[path[0]].schema, path[1:], source)}


def _saved(cls, path, source, form, owners):
    """An object of the class with the fact source, and with these owners from the outside to the inside."""
    obj = saved = cls.schema.load(_data(cls.schema, path, source))
    for owner, name in zip(owners, path):
        obj.access = owner
        if name == path[-1] and form != 'copy':
            setattr(obj, name, source)
        obj = getattr(obj, name)
    return saved


def _shown(obj, path=()):
    """What the APIs answer for the object. With a path: without the fact source there -> (the answer, the fact source)."""
    shown = holder = json.loads(re.sub(' at 0x[0-9a-f]+', '', json.dumps(obj.display)))  # a relationship shows where its facts are in memory
    for name in path[:-1]:
        holder = holder[name]
    return (shown, holder.pop(path[-1])) if path else shown


class TestRestoredFactSource:

    def test_what_can_have_one_is_found(self):
        assert {(Operation, ('source',)), (Schedule, ('task', 'source'))} <= set(_kinds())

    async def test_it_is_one_of_the_team_or_a_shared_one(self, start):
        """Each kind is saved for each team with a fact source of each owner in each form. One that is made of others is
        also saved with an owner for only one of its parts, as earlier versions did."""
        data_svc, saved = start(), {}
        sources = {(owner, form): _source(owner, form) for owner in Access for form in ('stored', 'deleted')}
        sources.update({(owner, 'copy'): sources[owner, 'stored'] for owner in Access})
        for owner in Access:
            await data_svc.store(sources[owner, 'stored'])
        for (cls, path), team, form, owner in product(_kinds(), TEAMS, FORMS, Access):
            for owners in product((team, Access.APP), repeat=len(path)):
                if team in owners:
                    obj = await data_svc.store(_saved(cls, path, sources[owner, form], form, owners))
                    saved[obj.unique] = (cls.__name__, path, team, form, owner), _shown(obj, path)
        assert len(saved) >= 96
        stored = [_shown(source) for source in data_svc.ram['sources']]

        for _ in range(2):
            data_svc, problems, found = await _restart(data_svc, start), set(), set()
            for obj in [obj for objects in data_svc.ram.values() for obj in objects if obj.unique in saved]:
                (cls, path, team, form, owner), (shown, source) = saved[obj.unique]
                found.add(obj.unique)
                shown_now, source_now = _shown(obj, path)
                if owner in TEAMS and owner != team:
                    right = source_now['name'] == 'not available' and owner.name not in json.dumps(source_now)
                else:
                    right = source_now == source
                if not right or shown_now != shown or obj.access != team:
                    problems.add((cls, team.name, form, owner.name))
            assert problems == set()
            assert found == set(saved)
            assert [_shown(source) for source in data_svc.ram['sources']] == stored

    @pytest.mark.parametrize('team, other', [TEAMS, TEAMS[::-1]], ids=lambda access: access.name)
    async def test_what_an_operation_stored_of_a_deleted_one_stays_with_its_team(self, start, team, other):
        """The operation gets an empty fact source, so the team is recorded on the facts and relationships."""
        data_svc, source = start(), _source(other, 'deleted')
        operation = _saved(Operation, ('source',), source, 'deleted', (team,))
        await data_svc.store(operation)
        knowledge_svc = data_svc.get_service('knowledge_svc')
        fact = Fact(trait='host', value='deleted', source=source.id)
        await knowledge_svc.add_fact(fact)
        await knowledge_svc.add_relationship(Relationship(source=fact, edge='has', origin=source.id))

        data_svc = await _restart(data_svc, start)

        knowledge_svc = data_svc.get_service('knowledge_svc')
        [fact], [relationship] = await knowledge_svc.get_facts(None), await knowledge_svc.get_relationships(None)
        assert [fact.access, relationship.access, relationship.source.access] == [other] * 3


@pytest.mark.parametrize('team, other', [TEAMS, TEAMS[::-1]], ids=lambda access: access.name)
@pytest.mark.parametrize('form', ('stored', 'copy'))
class TestGoingOn:
    """The operations go on with what they learn, and with the rules that they had."""

    @staticmethod
    async def _save_for_operations(data_svc, source):
        """Stores the fact source, and its facts as each operation that uses it does."""
        await data_svc.store(source)
        for fact in source.facts:
            await data_svc.get_service('knowledge_svc').add_fact(Fact(trait=fact.trait, value=fact.value, source=source.id))

    @staticmethod
    async def _learn(operation, value):
        link = Link(command='', paw='paw', ability=mock.Mock(technique_id=None))
        await link.save_fact(operation, Fact(trait='host', value=value), 1, None)
        return [fact.value for fact in await operation.all_facts()]

    async def test_an_operation(self, start, team, other, form):
        data_svc, source = start(), _source(other)
        await self._save_for_operations(data_svc, source)
        operation = _saved(Operation, ('source',), source, form, (team,))
        await data_svc.store(operation)

        data_svc = await _restart(data_svc, start)

        [restored] = await data_svc.locate('operations')
        assert await restored.all_facts() == []
        assert [rule.match for rule in restored.rules] == [rule.match for rule in operation.rules] == [source.name]
        assert await self._learn(restored, source.name) == [source.name]  # also a value that the other one has

    async def test_the_operations_of_a_schedule(self, start, stop_scheduler, monkeypatch, team, other, form):
        data_svc, source, run = start(), _source(other), mock.AsyncMock()
        await self._save_for_operations(data_svc, source)
        for owners in ((team, Access.APP), (Access.APP, team)):
            await data_svc.store(_saved(Schedule, ('task', 'source'), source, form, owners))

        data_svc = await _restart(data_svc, start)
        for schedule in data_svc.ram['schedules']:
            schedule.schedule = '* * * * *'
        monkeypatch.setattr(Operation, 'run', run)
        monkeypatch.setattr('app.service.app_svc.asyncio.sleep', mock.AsyncMock(side_effect=stop_scheduler))
        with pytest.raises(stop_scheduler):
            await AppService(None).run_scheduler()

        started = await data_svc.locate('operations')
        assert [operation.access for operation in started] == [team, team] and run.call_count == 2
        for operation in started:
            assert operation.source.name == 'not available'
            assert await operation.all_facts() == []
            assert await self._learn(operation, source.name) == [source.name]
