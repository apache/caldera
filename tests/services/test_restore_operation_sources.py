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
saved with. Everything else is as it was saved. When the fact source goes away, its values stay as they were just before that.

What can have a fact source is found in the schemas of the stored objects, so a new kind is tested without a change here.
"""

import copy
import functools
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
from app.api.v2.managers.fact_api_manager import FactApiManager
from app.objects.c_ability import Ability
from app.objects.c_adversary import Adversary
from app.objects.c_agent import Agent
from app.objects.c_obfuscator import Obfuscator
from app.objects.c_operation import Operation
from app.objects.c_plugin import Plugin
from app.objects.c_schedule import Schedule
from app.objects.c_source import Source, SourceSchema
from app.objects.interfaces.i_object import FirstClassObjectInterface
from app.objects.secondclass.c_executor import Executor
from app.objects.secondclass.c_fact import Fact, FactSchema, WILDCARD_STRING
from app.objects.secondclass.c_link import Link
from app.objects.secondclass.c_relationship import Relationship, RelationshipSchema
from app.objects.secondclass.c_rule import Rule
from app.service.app_svc import AppService
from app.service.data_svc import DataService
from app.service.file_svc import FileSvc
from app.service.knowledge_svc import KnowledgeService
from app.service.planning_svc import PlanningService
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


async def _remove_plugin_data(data_svc, source):
    source.plugin = 'demo'
    await data_svc.remove_plugin_data(Plugin(name=source.plugin))


async def _remove_data_of_other_plugins(data_svc, source):
    source.plugin = 'demo'
    await data_svc.remove_data_of_other_plugins(['another'])


# Each method that takes objects out of the store -> how it takes a fact source out
WAYS_TO_GO = {
    'remove': lambda data_svc, source: data_svc.remove('sources', dict(id=source.id)),
    'remove_plugin_data': _remove_plugin_data,
    'remove_data_of_other_plugins': _remove_data_of_other_plugins,
}


async def _change_facts(data_svc, source, facts):
    """As a client does it: the changed fact source is loaded and stored."""
    await data_svc.store(Source.load(dict(id=source.id, name=source.name, facts=facts)))


async def _add_relationship(data_svc, source, origin=None):
    ends = [Fact(trait='host', value=value, source=source.id) for value in ('kept', 'added')]
    relationship = Relationship(source=ends[0], edge='has', target=ends[1], origin=origin or source.id)
    if source.access in TEAMS:
        relationship.access = source.access  # one of no origin belongs to the team of the user
    await data_svc.get_service('knowledge_svc').add_relationship(relationship)


async def _change_relationships(data_svc, source):
    """One has another edge now, one is there as it was, and one is new."""
    ends = [dict(trait=trait, value=value) for trait, value in (('host', 'kept'), ('host', 'changed'), ('port', 'kept'), ('port', 'new'))]
    await data_svc.store(Source.load(dict(id=source.id, name=source.name, facts=ends[:2], relationships=[
        dict(source=ends[0], edge='has', target=ends[2]), dict(source=ends[1], edge='new', target=ends[2]), dict(source=ends[0], edge='has', target=ends[3])])))


# What a user sets for a fact of a fact source, beside its trait and value -> another value than the fact has
SET_FOR_A_FACT = dict(score=7, limit_count=5, technique_id='T1033')
# What the operation knows about a fact that it has. It does not take that from the fact source
KNOWN_ABOUT_A_FACT = {'source', 'origin_type', 'links', 'relationships', 'collected_by'}


async def _set_for_a_fact(data_svc, source, **values):
    """First with one fact more: a stored fact source takes the values of its facts for sure when it gets another list of facts."""
    facts = [dict(trait='host', value='kept'), dict(trait='host', value='changed', **values)]
    await _change_facts(data_svc, source, [*copy.deepcopy(facts), dict(trait='host', value='new')])
    await _change_facts(data_svc, source, facts)


# What a user sets for a relationship -> another value than it has
SET_FOR_A_RELATIONSHIP = dict(edge='new', score=9, target=dict(value='new'))


async def _set_for_a_relationship(data_svc, source, **values):
    await data_svc.get_service('knowledge_svc').update_relationship(dict(origin=source.id, source=dict(value='changed')), values)


# What a user changes while the operation runs. The fact source has two facts, `kept` and `changed`, and a relationship from each
CHANGES = {
    'nothing': lambda data_svc, source: data_svc.locate('sources'),
    'the value of a fact': lambda data_svc, source: _change_facts(data_svc, source, [dict(trait='host', value='kept'), dict(trait='host', value='new')]),
    **{'the %s of a fact' % name: functools.partial(_set_for_a_fact, **{name: value}) for name, value in SET_FOR_A_FACT.items()},
    'a fact is off': functools.partial(_set_for_a_fact, score=0),
    'a fact is gone': lambda data_svc, source: _change_facts(data_svc, source, [dict(trait='host', value='kept')]),
    'every fact is gone': lambda data_svc, source: _change_facts(data_svc, source, []),
    **{'the %s of a relationship' % name: functools.partial(_set_for_a_relationship, **{name: value}) for name, value in SET_FOR_A_RELATIONSHIP.items()},
    'a relationship is there': _add_relationship,
    'a relationship of no origin is there': functools.partial(_add_relationship, origin=WILDCARD_STRING),
    'a relationship is gone': lambda data_svc, source: data_svc.get_service('knowledge_svc').delete_relationship(
        dict(origin=source.id, source=dict(value='changed'))),
    'every relationship is gone': lambda data_svc, source: data_svc.get_service('knowledge_svc').delete_relationship(dict(origin=source.id)),
    'other relationships are in the fact source': _change_relationships,
}
# An operation uses the relationships that it has stored at its start, not those that somebody puts into the fact source later
NOT_USED = {'nothing', 'other relationships are in the fact source'}


def _with_two_facts(access):
    source = _source(access)
    source.facts = [Fact(trait='host', value=value, source=source.id) for value in ('kept', 'changed')]
    source.relationships = [Relationship(source=fact, edge='has', target=Fact(trait='port', value=fact.value, source=source.id)) for fact in source.facts]
    return source


async def _values(operation):
    """The facts and the relationships that it uses."""
    return ([(fact.trait, fact.value, *(getattr(fact, name) for name in SET_FOR_A_FACT)) for fact in await operation.all_facts()],
            sorted((item.source.value, item.edge, item.target.value, item.score) for item in await operation.all_relationships()))


async def _delete_what_is_left(data_svc, source):
    """What the API does after it: the facts and relationships that are stored for the fact source go too."""
    manager = FactApiManager(data_svc=data_svc, file_svc=None, knowledge_svc=data_svc.get_service('knowledge_svc'))
    await manager.delete_facts(dict(source=source.id), dict(access=tuple(Access)))
    await manager.delete_relationships(dict(origin=source.id), dict(access=tuple(Access)))


async def _goes_away(data_svc, source, way):
    await WAYS_TO_GO[way](data_svc, source)
    if way == 'remove':
        await _delete_what_is_left(data_svc, source)


class TestFactSourceThatGoesAway:
    """Somebody deletes it, or its plugin is off. The values that an operation uses are then the same as before, whatever the user has
    changed since the operation started, and so are those of an operation that a schedule starts."""

    def test_the_ways_to_go_are_known(self):
        assert {name for name in vars(DataService) if name.startswith('remove')} == set(WAYS_TO_GO)
        assert {cls for cls, _ in _kinds()} == {Operation, Schedule}, 'What else holds a fact source has to keep its values too'

    def test_what_a_user_sets_is_known(self):
        assert set(FactSchema().load_fields) == {'trait', 'value', *SET_FOR_A_FACT, *KNOWN_ABOUT_A_FACT}
        assert set(RelationshipSchema().load_fields) == {'source', 'origin', *SET_FOR_A_RELATIONSHIP}

    @pytest.mark.parametrize('form', ('stored', 'copy'))
    @pytest.mark.parametrize('way', WAYS_TO_GO)
    async def test_an_operation(self, start, way, form):
        """Also when the server starts before the change: from then on, what the operation has and what is stored are different objects."""
        wrong = {}
        for (name, change), team, owner, server_starts in product(CHANGES.items(), TEAMS, Access, (False, True)):
            if owner in TEAMS and owner != team:
                continue  # see test_the_other_team
            data_svc, source = start(), _with_two_facts(owner)
            await data_svc.store(source)
            operation = await data_svc.store(_saved(Operation, ('source',), source, form, (team,)))
            await operation._init_source()
            if server_starts:
                data_svc = await _restart(data_svc, start)
                [operation], [source] = await data_svc.locate('operations'), await data_svc.locate('sources')
                await operation._init_source()
            at_start = await _values(operation)
            await change(data_svc, source)
            values = [await _values(operation)]
            assert (values[0] == at_start) == (name in NOT_USED), name
            await _goes_away(data_svc, source, way)
            assert data_svc.ram['sources'] == []
            values.append(await _values(operation))
            for _ in range(2):
                data_svc = await _restart(data_svc, start)
                [operation] = await data_svc.locate('operations')
                await operation._init_source()
                values.append(await _values(operation))
            if values != values[:1] * 4:
                wrong[name, team.name, owner.name, server_starts] = values
        assert wrong == {}

    @pytest.mark.parametrize('way', WAYS_TO_GO)
    async def test_a_fact_that_it_has_stays_as_it_is(self, start, way):
        """Also what it knows about the fact, such as its origin, whatever else is changed in the fact source."""
        for name, change in CHANGES.items():
            data_svc, source = start(), _with_two_facts(Access.RED)
            await data_svc.store(source)
            operation = await data_svc.store(_saved(Operation, ('source',), source, 'copy', (Access.RED,)))
            await operation._init_source()
            for fact in operation.source.facts:
                fact.links, fact.relationships, fact.collected_by = ['a step'], ['kept : has : other'], ['paw']
            known = {fact.value: _shown(fact) for fact in operation.source.facts}
            await change(data_svc, source)
            await WAYS_TO_GO[way](data_svc, source)
            now = {fact.value: _shown(fact) for fact in operation.source.facts}
            assert now.get('kept') == (None if name == 'every fact is gone' else known['kept']), name
            if 'changed' in now:
                assert {field for field in known['changed'] if now['changed'][field] != known['changed'][field]} <= set(SET_FOR_A_FACT), name

    @pytest.mark.parametrize('way', WAYS_TO_GO)
    async def test_operations_that_hold_the_same_object(self, start, way):
        """Each keeps what its own team could use, also after a start."""
        data_svc, source = start(), _with_two_facts(Access.APP)
        await data_svc.store(source)
        for team in TEAMS:
            operation = await data_svc.store(_saved(Operation, ('source',), source, 'stored', (team,)))
            await operation._init_source()
            relationship = Relationship(source=source.facts[0], edge='is seen by', target=Fact(trait='team', value=team.name), origin=source.id)
            relationship.access = team
            await data_svc.get_service('knowledge_svc').add_relationship(relationship)

        async def values():
            return {operation.access.name: await _values(operation) for operation in await data_svc.locate('operations')}
        before = await values()
        assert {team: [other.name for other in TEAMS if other.name in str(found)] for team, found in before.items()} == {team.name: [team.name] for team in TEAMS}
        await _goes_away(data_svc, source, way)
        assert await values() == before
        data_svc = await _restart(data_svc, start)
        for operation in await data_svc.locate('operations'):
            await operation._init_source()
        assert await values() == before

    @pytest.mark.parametrize('way', WAYS_TO_GO)
    async def test_its_relationships_can_still_be_changed(self, start, way):
        """They stay in the store when the plugin of the fact source is off, so a user can change and delete them there. Those of a deleted
        fact source are there again after a start."""
        data_svc, source = start(), _with_two_facts(Access.RED)
        await data_svc.store(source)
        operation = await data_svc.store(_saved(Operation, ('source',), source, 'copy', (Access.RED,)))
        await operation._init_source()
        await WAYS_TO_GO[way](data_svc, source)
        if way == 'remove':
            await _delete_what_is_left(data_svc, source)
            data_svc = await _restart(data_svc, start)
            [operation] = await data_svc.locate('operations')
            await operation._init_source()
        for name, expected in {'nothing': [('changed', 'has', 'changed', 1), ('kept', 'has', 'kept', 1)],
                               'the edge of a relationship': [('changed', 'new', 'changed', 1), ('kept', 'has', 'kept', 1)],
                               'a relationship is gone': [('kept', 'has', 'kept', 1)], 'every relationship is gone': []}.items():
            await CHANGES[name](data_svc, source)
            assert (await _values(operation))[1] == expected, name

    @pytest.mark.parametrize('ways', product(WAYS_TO_GO, repeat=2), ids='-'.join)
    async def test_one_that_comes_back(self, start, ways):
        """It is made again with the same id and another fact, and goes away again. The operation has the facts that it could use last,
        and each relationship once, whether another operation starts with the new one, or the server starts again, meanwhile."""
        wrong = {}
        for other_starts, server_starts in product((False, True), repeat=2):
            data_svc, source = start(), _with_two_facts(Access.RED)
            await data_svc.store(source)
            operation = await data_svc.store(_saved(Operation, ('source',), source, 'copy', (Access.RED,)))
            await operation._init_source()
            await CHANGES['the score of a relationship'](data_svc, source)
            given = await _values(operation)
            values, expected = [], []
            for number, way in enumerate(ways):
                await _goes_away(data_svc, source, way)
                values.append(await _values(operation))
                expected.append(given)
                if server_starts:
                    data_svc = await _restart(data_svc, start)
                    [operation] = [restored for restored in await data_svc.locate('operations') if restored.id == operation.id]
                    await operation._init_source()
                source = _with_two_facts(Access.RED)
                source.facts.append(Fact(trait='host', value='new %d' % number, source=source.id))
                given = [*given[0][:2], ('host', 'new %d' % number, 1, -1, None)], given[1]
                await data_svc.store(source)
                if other_starts:
                    await (await data_svc.store(_saved(Operation, ('source',), source, 'copy', (Access.RED,))))._init_source()
                values.append(await _values(operation))
                expected.append(given)
            if values != expected:
                wrong[other_starts, server_starts] = values
        assert wrong == {}

    @pytest.mark.parametrize('form', ('stored', 'copy'))
    @pytest.mark.parametrize('way', WAYS_TO_GO)
    async def test_an_operation_that_is_about_to_start(self, start, way, form):
        """It has stored nothing of the fact source yet. Another operation that uses the fact source may have done that."""
        for other_starts in (False, True):
            data_svc, source = start(), _with_two_facts(Access.RED)
            await data_svc.store(source)
            running, operation = [await data_svc.store(_saved(Operation, ('source',), source, form, (Access.RED,))) for _ in range(2)]
            if other_starts:
                await running._init_source()
            await _goes_away(data_svc, source, way)
            assert len(operation.source.relationships) == 2, 'its copy, which the API shows'
            await operation._init_source()
            assert (await _values(operation))[1] == [('changed', 'has', 'changed', 1), ('kept', 'has', 'kept', 1)], other_starts

    @pytest.mark.parametrize('way', WAYS_TO_GO)
    async def test_an_operation_that_an_earlier_version_saved(self, start, way):
        """It does not note what it has stored. Its fact source goes away before it goes on, as when the plugin is off at that start."""
        wrong = {}
        for name, change in CHANGES.items():
            data_svc, source = start(), _with_two_facts(Access.RED)
            await data_svc.store(source)
            operation = await data_svc.store(_saved(Operation, ('source',), source, 'copy', (Access.RED,)))
            await operation._init_source()
            data_svc = await _restart(data_svc, start)
            [operation], [source] = await data_svc.locate('operations'), await data_svc.locate('sources')
            await change(data_svc, source)
            values = [await _values(operation)]
            for noted in ('has_stored_given', 'has_own_relationships'):
                del vars(operation)[noted]
            await _goes_away(data_svc, source, way)
            values.append(await _values(operation))
            await operation._init_source()
            values.append(await _values(operation))
            if values != values[:1] * 3:
                wrong[name] = values
        assert wrong == {}

    @pytest.mark.parametrize('way', WAYS_TO_GO)
    async def test_an_operation_of_a_schedule(self, start, stop_scheduler, monkeypatch, way):
        monkeypatch.setattr(Operation, 'run', mock.AsyncMock())
        monkeypatch.setattr('app.service.app_svc.asyncio.sleep', mock.AsyncMock(side_effect=stop_scheduler))

        async def values():
            """Those of an operation that the schedule starts now."""
            [schedule] = await data_svc.locate('schedules')
            schedule.schedule, schedule.last_run = '* * * * *', None
            with pytest.raises(stop_scheduler):
                await AppService(None).run_scheduler()
            [operation] = await data_svc.locate('operations')
            await operation._init_source()
            data_svc.ram['operations'].clear()
            found = await _values(operation)
            await _delete_what_is_left(data_svc, source)
            return found

        wrong = {}
        for (name, change), team, owner, owners in product(CHANGES.items(), TEAMS, Access, range(2)):
            if 'relationship' in name:
                continue  # an operation that has not started has stored none
            data_svc, source = start(), _with_two_facts(owner)
            await data_svc.store(source)
            await data_svc.store(_saved(Schedule, ('task', 'source'), source, 'copy', ((team, Access.APP), (Access.APP, team))[owners]))
            await change(data_svc, source)
            before = await values()
            await WAYS_TO_GO[way](data_svc, source)
            after = await values()
            if owner in (team, Access.APP):
                if after != before:
                    wrong[name, team.name, owner.name, owners] = before, after
            elif 'new' in str(after):
                wrong[name, team.name, owner.name, owners] = after
        assert wrong == {}

    @pytest.mark.parametrize('team, other', [TEAMS, TEAMS[::-1]], ids=lambda access: access.name)
    @pytest.mark.parametrize('way', WAYS_TO_GO)
    async def test_the_other_team(self, start, way, team, other):
        """It gets nothing of what is changed, also when it holds a copy of its own with the same id."""
        for name, change in CHANGES.items():
            data_svc, source = start(), _with_two_facts(other)
            await data_svc.store(source)
            copy_of_it = _saved(Operation, ('source',), source, 'copy', (team,))
            theirs = await data_svc.store(_saved(Operation, ('source',), source, 'stored', (other,)))
            await theirs._init_source()
            holder = await data_svc.store(_saved(Operation, ('source',), source, 'stored', (team,)))
            await data_svc.store(copy_of_it)
            await change(data_svc, source)
            own = _shown(copy_of_it)
            assert await _values(holder) == await _values(copy_of_it) == ([], []), name
            await WAYS_TO_GO[way](data_svc, source)
            assert await _values(holder) == ([], []), name
            assert _shown(copy_of_it) == own, name


# What a user changes in the store alone. The facts that an operation uses are those of its fact source
STORED_CHANGES = {
    'a stored fact is gone': lambda knowledge_svc, source_id: knowledge_svc.delete_fact(dict(source=source_id, value='changed')),
    'every stored fact is gone': lambda knowledge_svc, source_id: knowledge_svc.delete_fact(dict(source=source_id)),
    'the value of a stored fact': lambda knowledge_svc, source_id: knowledge_svc.update_fact(dict(source=source_id, value='changed'), dict(value='new')),
}


class TestWhatIsStoredForAFactSource:
    """An operation stores the facts and relationships of its fact source once. From then on they are as the users have left them, also after
    a start of the server."""

    @staticmethod
    async def _stored(data_svc):
        knowledge_svc = data_svc.get_service('knowledge_svc')
        items = [*await knowledge_svc.get_facts({}), *await knowledge_svc.get_relationships({})]
        return sorted(re.sub(' at 0x[0-9a-f]+', '', str(item.schema.dump(item))) for item in items)

    @pytest.mark.parametrize('form', ('stored', 'copy'))
    @pytest.mark.parametrize('off', (False, True), ids=('its plugin is on', 'its plugin is off'))
    async def test_a_start_changes_nothing(self, start, off, form):
        wrong = {}
        for (name, change), starts_before in product({**CHANGES, **STORED_CHANGES}.items(), (False, True)):
            data_svc, source = start(), _with_two_facts(Access.RED)
            await data_svc.store(source)
            operation = await data_svc.store(_saved(Operation, ('source',), source, form, (Access.RED,)))
            await operation._init_source()
            if starts_before:
                data_svc = await _restart(data_svc, start)
                [operation], [source] = await data_svc.locate('operations'), await data_svc.locate('sources')
                await operation._init_source()
            if name in STORED_CHANGES:
                await change(data_svc.get_service('knowledge_svc'), source.id)
            else:
                await change(data_svc, source)
            if off:
                await _goes_away(data_svc, source, 'remove_plugin_data')
            found = [(await self._stored(data_svc), await _values(operation))]
            for _ in range(2):
                data_svc = await _restart(data_svc, start)
                [operation] = await data_svc.locate('operations')
                await operation._init_source()
                found.append((await self._stored(data_svc), await _values(operation)))
            if found != found[:1] * 3:
                wrong[name, starts_before] = found
        assert len({**CHANGES, **STORED_CHANGES}) == len(CHANGES) + len(STORED_CHANGES)
        assert wrong == {}


class TestValueThatIsFoundAgain:
    """An agent finds the values that the operation has, or has had, from its fact source. They are no new ones: the operation gives no
    command twice, whatever a user has changed and wherever the fact source is by then. One that the user has turned off stays off."""

    MOMENTS = ('at the start', 'after the change', 'after it went away', 'after a start of the server')

    @staticmethod
    async def _do_commands(data_svc, operation):
        """An agent does all that the operation gives now -> the commands"""
        await data_svc.store(Obfuscator(name=operation.obfuscator, description='', module='app.obfuscators.plain_text'))
        links = await PlanningService().get_links(operation)
        for link in links:
            link.set_result(link.states['SUCCESS'], None)
            link.finish = link.get_current_timestamp()
            operation.add_link(link)
        return [BaseWorld.decode_bytes(link.command) for link in links]

    @staticmethod
    async def _find_values(operation, commands):
        """Those of the commands, and one that a user gives too in some of the changes, before or after this."""
        for value in sorted({'new', *(command.split()[1] for command in commands)}):
            await Link(command='', paw='paw', ability=Ability(ability_id='finds')).save_fact(operation, Fact(trait='host', value=value), 1, None)

    async def _commands_of_a_run(self, start, form, way, change, found, with_step_ids):
        """The agent finds the values at the moment `found` -> all commands that it got, and the values that the operation has at the end."""
        data_svc, source, commands = start(), _with_two_facts(Access.RED), []
        await data_svc.store(source)
        for ability_id in ('first', 'second'):
            await data_svc.store(Ability(ability_id=ability_id, name=ability_id, executors=[Executor('sh', 'linux', command='%s #{host}' % ability_id)]))
        operation = await data_svc.store(_saved(Operation, ('source',), source, form, (Access.RED,)))
        operation.agents = [await data_svc.store(Agent(paw='paw', platform='linux', executors=['sh']))]
        operation.adversary = Adversary(atomic_ordering=[dict(ability_id='first')] if with_step_ids else ['first'])
        for moment in self.MOMENTS:
            if moment == 'at the start':
                await operation._init_source()
            elif moment == 'after the change':
                await change(data_svc, source)
            elif moment == 'after it went away' and way:
                await _goes_away(data_svc, source, way)
            elif moment == 'after a start of the server':
                data_svc = await _restart(data_svc, start)
                [operation] = await data_svc.locate('operations')
                await operation._init_source()
            commands += await self._do_commands(data_svc, operation)
            if found == moment:
                await self._find_values(operation, commands)
                commands += await self._do_commands(data_svc, operation)
        operation.adversary = Adversary(atomic_ordering=[*operation.adversary.atomic_ordering, dict(ability_id='second') if with_step_ids else 'second'])
        commands += await self._do_commands(data_svc, operation)
        return commands, {fact.value for fact in await operation.all_facts()}

    @pytest.mark.parametrize('form', ('stored', 'copy'))
    @pytest.mark.parametrize('way', (None, *WAYS_TO_GO))
    async def test_no_command_is_given_twice(self, start, way, form):
        wrong = {}
        for (name, change), found, with_step_ids in product(CHANGES.items(), self.MOMENTS, (False, True)):
            if 'relationship' in name:
                continue  # an agent finds no relationship here
            commands, values = await self._commands_of_a_run(start, form, way, change, found, with_step_ids)
            assert set(commands[:2]) == {'first kept', 'first changed'}
            assert {command for command in commands if 'second' in command} == {'second %s' % value for value in values}
            if len(set(commands)) != len(commands) or name == 'a fact is off' and 'changed' in values:
                wrong[name, found, with_step_ids] = commands
        assert wrong == {}
