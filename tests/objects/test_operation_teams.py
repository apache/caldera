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

"""Tests which facts and relationships an operation uses of those that were added without an operation: its own team's
and those of no team. Everything that an operation does with them is tested with each kind of owner."""

import json
import re
import sys
from base64 import b64decode
from types import SimpleNamespace

import pytest

from app.objects.c_ability import Ability
from app.objects.c_adversary import Adversary
from app.objects.c_agent import Agent
from app.objects.c_obfuscator import Obfuscator
from app.objects.c_objective import Objective
from app.objects.c_operation import Operation
from app.objects.c_planner import Planner
from app.objects.c_source import Source
from app.objects.secondclass.c_executor import Executor
from app.objects.secondclass.c_fact import Fact, OriginType, WILDCARD_STRING
from app.objects.secondclass.c_goal import Goal
from app.objects.secondclass.c_link import Link, update_scores
from app.objects.secondclass.c_relationship import Relationship
from app.objects.secondclass.c_requirement import Requirement
from app.utility.base_world import BaseWorld

Access = BaseWorld.Access
ALWAYS = {'of no team', 'of its fact source', 'learned'}
USED = {  # what an operation uses, by its access; one of no team or a hidden one keeps using everything
    Access.RED: {'of RED', *ALWAYS},
    Access.BLUE: {'of BLUE', *ALWAYS},
    Access.APP: {'of RED', 'of BLUE', *ALWAYS},
    Access.HIDDEN: {'of RED', 'of BLUE', *ALWAYS},
}


def _values(text):
    return set(re.findall(r'<([\w ]+)>', text))


class RequirementOfTest:
    """A requirement as the plugins have them: the operation knows a fact, and a relationship from it."""

    def __init__(self, info):
        self.info = info

    async def enforce(self, link, operation):
        used = {(fact.trait, fact.value) for fact in link.used}
        return used <= {(fact.trait, fact.value) for fact in await operation.all_facts()} and \
            used <= {(r.source.trait, r.source.value) for r in await operation.all_relationships()}


@pytest.fixture
async def knowledge(data_svc, knowledge_svc, fire_event_mock):
    """The knowledge service, without facts and relationships."""
    async def clear():
        for objects in data_svc.ram.values():
            objects.clear()
        await knowledge_svc.delete_fact(criteria=None)
        await knowledge_svc.delete_relationship(criteria=None)

    await clear()
    yield knowledge_svc
    await clear()


@pytest.fixture
def add(knowledge):
    async def _add(name, source=WILDCARD_STRING, access=Access.APP, trait='test.trait'):
        """Stores a fact, and a relationship from it to another fact."""
        ends = [Fact(trait=t, value='<%s>' % name, source=source, origin_type=OriginType.USER) for t in (trait, 'test.other')]
        relationship = Relationship(source=ends[0], edge='has', target=ends[1], origin=source)
        for item in (*ends, relationship):
            item.access = access
        for fact in ends:
            await knowledge.add_fact(fact)
        await knowledge.add_relationship(relationship)
        return ends[0]
    return _add


@pytest.fixture
def start(knowledge, data_svc, monkeypatch):
    async def _start(access):
        """An operation with an agent and an ability that needs the fact test.trait."""
        monkeypatch.setitem(sys.modules, 'requirement_of_test', SimpleNamespace(Requirement=RequirementOfTest))
        executor = Executor(name='sh', platform='linux', command='echo "#{test.trait}"')
        ability = Ability(ability_id='needs-a-fact', name='needs a fact', tactic='test', executors=[executor],
                          requirements=[Requirement(module='requirement_of_test', relationship_match=[dict(source='test.trait')])])
        agent = Agent(paw='paw', platform='linux', executors=['sh'], group='blue' if access is Access.BLUE else 'red')
        source = Source(id='source', name='source', facts=[Fact(trait='test.trait', value='<of its fact source>')],
                        relationships=[Relationship(source=Fact('test.trait', '<of its fact source>'), edge='has',
                                                    target=Fact('test.other', '<of its fact source>'))])
        operation = Operation(name='operation', id='operation', agents=[agent], source=source, access=access,
                              adversary=Adversary(adversary_id='1', name='a', description='', atomic_ordering=['needs-a-fact']),
                              planner=Planner(planner_id='1', name='p', module='', params={}))
        operation.objective = Objective(id='1', name='o', goals=[Goal(target='test.trait', value='<of RED>', count=1)])
        operation.set_start_details()
        obfuscator = Obfuscator(name='plain-text', description='', module='app.obfuscators.plain_text')
        for obj in (source, ability, agent, operation, obfuscator):
            await data_svc.store(obj)
        await operation._init_source()
        return operation
    return _start


@pytest.mark.parametrize('access', USED)
class TestOperationUsesFactsOfItsTeam:
    @pytest.fixture
    async def operation(self, access, start, add):
        for team in (Access.RED, Access.BLUE):
            await add('of %s' % team.name, access=team)
        await add('of no team')
        operation = await start(access)
        await add('learned', source=operation.id, access=access)
        return operation

    async def test_facts(self, operation, access):
        assert {f.value for f in await operation.all_facts()} == {'<%s>' % name for name in USED[access]}
        for name in set.union(*USED.values()):
            assert await operation.has_fact('test.trait', '<%s>' % name) == (name in USED[access])

    async def test_relationships(self, operation, access):
        relationships = await operation.all_relationships()
        assert {r.source.value for r in relationships} == {'<%s>' % name for name in USED[access]}
        facts = {fact.unique for fact in await operation.all_facts()}
        assert {end.unique for r in relationships for end in (r.source, r.target)} - facts == \
            {Fact('test.other', '<of its fact source>').unique}, 'the ends are facts of the operation, if the source has them'

    async def test_report(self, operation, access, data_svc):
        report = await operation.report(file_svc=None, data_svc=data_svc)  # files are only read for the output
        assert _values(json.dumps(report['facts'])) == USED[access]

    async def test_commands(self, operation, access, planning_svc, data_svc):
        """The links that a planner gets, which includes the check of the requirement."""
        links = await planning_svc.get_links(operation, agent=operation.agents[0])
        commands = [b64decode(link.command).decode().replace('\\', '') for link in links]  # without the escaping
        assert _values(' '.join(commands)) == USED[access]
        assert len(links) == len(USED[access])

    async def test_stopping_condition(self, operation, access, planning_svc):
        for name in set.union(*USED.values()):
            condition = Fact(trait='test.trait', value='<%s>' % name)
            assert await planning_svc.check_stopping_conditions([condition], operation) == (name in USED[access])

    async def test_objective(self, operation, access):
        assert operation.objective.completed(await operation.all_facts()) == ('of RED' in USED[access])


@pytest.mark.parametrize('access', USED)
async def test_one_team(access, start, add, knowledge):
    """With one team an operation uses everything that is stored for it, for its fact source and without an operation."""
    team = access if access is not Access.APP else Access.RED
    await add('of the team', access=team)
    await add('of no team')
    operation = await start(access)
    await add('learned', source=operation.id, access=access)
    stored = await knowledge.get_facts(dict(source=operation.id))
    assert [f.value for f in stored] == ['<of the team>'] * 2 + ['<of no team>'] * 2 + ['<learned>'] * 2
    assert await operation.all_facts() == operation.source.facts + stored
    assert await operation.all_relationships() == await knowledge.get_relationships(dict(origin='source')) + \
        await knowledge.get_relationships(dict(origin=operation.id))


class TestLearnWhatTheOtherTeamHasAdded:
    """An operation or agent learns a fact that the other team has added without an operation."""

    @pytest.fixture(params=['operation', 'agent'])
    async def learner(self, request, start):
        """The team is BLUE: (the link that learns, its operation or None)."""
        operation = await start(Access.BLUE)
        ability = Ability(ability_id='1', executors=[Executor('sh', 'linux')])
        link = Link(command='', paw='paw', ability=ability, id='link', executor=Executor('sh', 'linux'))
        return link, operation if request.param == 'operation' else None

    @staticmethod
    async def _learn(link, operation):
        ends = [Fact(trait, '<learned>') for trait in ('test.trait', 'learned.trait')]
        await link.create_relationships([Relationship(source=ends[0], edge='learned', target=ends[1])], operation)

    async def _check(self, link, operation, fact, before):
        assert fact.display == before, 'the fact of the other team changes'
        found = [f for f in (await operation.all_facts() if operation else link.facts) if f.trait == 'test.trait' and
                 f.value == '<learned>']
        assert [f.access for f in found] == [Access.BLUE]
        assert (found[0].links, found[0].relationships, found[0].collected_by) == \
            (['link'], ['test.trait(<learned>) : learned : learned.trait(<learned>)'], ['paw'])
        return found[0]

    async def test_learn(self, learner, add):
        link, operation = learner
        fact = await add('learned', access=Access.RED)
        fact.relationships.append('added by hand')
        before = fact.display
        for _ in range(2):  # the second time the fact is known
            await self._learn(link, operation)
            await self._check(link, operation, fact, before)

    async def test_added_later(self, learner, add):
        link, operation = learner
        await self._learn(link, operation)
        fact = await add('learned', access=Access.RED)
        before = fact.display
        await self._learn(link, operation)
        await self._check(link, operation, fact, before)

    async def test_update_scores(self, learner, add):
        link, operation = learner
        fact = await add('learned', access=Access.RED)
        before = fact.display
        await self._learn(link, operation)
        await update_scores(operation, 4, [Fact('test.trait', '<learned>')], link.facts)
        assert (await self._check(link, operation, fact, before)).score == 5

    async def test_same_fact_of_both_teams(self, learner, add):
        """The own team's copy is used and updated."""
        link, operation = learner
        red, blue = [await add('learned', access=team) for team in (Access.RED, Access.BLUE)]
        before = red.display
        await self._learn(link, operation)
        await update_scores(operation, 4, [Fact('test.trait', '<learned>')], link.facts)
        assert red.display == before
        if operation:
            assert [f.score for f in await operation.all_facts() if f is blue] == [5]


class TestLearnAboutAnExistingFact:
    """A link learns something about a fact that is stored already. The fact tells it, unless others see the fact too."""

    @staticmethod
    async def _learn(operation, value, by_operation=True):
        executor = Executor('sh', 'linux')
        link = Link(command='', paw='paw', ability=Ability(ability_id='1', executors=[executor]), id='link', executor=executor)
        operation.chain.append(link)
        for _ in range(2):  # the second time the link knows the fact itself
            ends = Fact('test.trait', value), Fact('learned.trait', '<secret>')
            await link.create_relationships([Relationship(source=ends[0], edge='learned', target=ends[1])],
                                            operation if by_operation else None)
        return link

    @staticmethod
    def _told(fact):
        return fact.links, fact.collected_by, fact.relationships

    @pytest.mark.parametrize('by', ['operation', 'operation without a source', 'agent'])
    @pytest.mark.parametrize('name', ['of its fact source', 'of no team'])
    @pytest.mark.parametrize('access', [Access.RED, Access.BLUE, Access.HIDDEN])
    async def test_shared_fact(self, access, name, by, start, add, knowledge):
        await add('of no team')
        operation = await start(access)
        if by == 'operation without a source':
            operation.source = None
        shared = await knowledge.get_facts(None)
        before = [fact.display for fact in shared]
        link = await self._learn(operation, '<%s>' % name, by != 'agent')
        assert [fact.display for fact in shared] == before
        assert {fact.value for fact in link.facts} == {'<%s>' % name, '<secret>'}
        assert len({id(fact) for fact in link.facts}) == len(link.facts)
        assert [r.edge for r in link.relationships] == ['learned'] * 2
        owner = operation.id if by != 'agent' else link.id
        assert ['<%s>' % name] == [r.source.value for r in await knowledge.get_relationships(dict(origin=owner, edge='learned'))]
        for fact in await knowledge.get_facts(None):
            assert 'secret' not in json.dumps(fact.display) or fact.access != Access.APP, fact.display

    async def test_lists_of_a_restored_state(self, start, add, knowledge):
        """Two facts of a saved state can hold the same lists: only the one of the operation changes."""
        shared = await add('known')
        operation = await start(Access.RED)
        operation.source = None
        own = await add('known', source=operation.id)
        own.links = shared.links
        own.collected_by = shared.collected_by
        own.relationships = shared.relationships
        await self._learn(operation, '<known>')
        assert self._told(shared) == ([], [], [])
        assert self._told(own) == (['link'], ['paw'], ['test.trait(<known>) : learned : learned.trait(<secret>)'])

    @pytest.mark.parametrize('access, source_access', [(Access.RED, Access.RED), (Access.APP, Access.APP)])
    async def test_fact_of_the_own_source(self, access, source_access, start, knowledge, data_svc):
        """Those who see the source also see the operation."""
        operation = await start(access)
        data_svc.ram['sources'][0].access = source_access
        await self._learn(operation, '<of its fact source>')
        [fact] = await knowledge.get_facts(dict(source='source', trait='test.trait'))
        assert self._told(fact) == (['link'], ['paw'], ['test.trait(<of its fact source>) : learned : learned.trait(<secret>)'])

    async def test_shared_fact_that_is_deleted(self, start, knowledge):
        """The link still has the shared fact, which its fact source has too: the new fact of the operation tells what is
        learned."""
        operation = await start(Access.RED)
        link = await self._learn(operation, '<of its fact source>')
        [shared] = [fact for fact in link.facts if fact.trait == 'test.trait']
        before = shared.display
        await knowledge.delete_fact(dict(source='source'))
        for _ in range(2):
            ends = Fact('test.trait', shared.value), Fact('learned.trait', '<secret>')
            await link.create_relationships([Relationship(source=ends[0], edge='learned', target=ends[1])], operation)
        assert shared.display == before
        [own] = await knowledge.get_facts(dict(source=operation.id, trait='test.trait'))
        assert self._told(own) == (['link'], ['paw'], ['test.trait(<of its fact source>) : learned : learned.trait(<secret>)'])


class TestIdsOfASavedState:
    """In a saved state objects of both teams can have the same id: an operation uses nothing of the other team."""

    @pytest.fixture
    async def operation(self, start, add, data_svc):
        """The one of BLUE, its fact source is of BLUE too."""
        operation = await start(Access.BLUE)
        [source] = data_svc.ram['sources']
        source.access = Access.BLUE
        await add('saved without a team', source=operation.id)
        return operation

    @staticmethod
    async def _used(operation):
        return _values(json.dumps([fact.display for fact in await operation.all_facts()] +
                                  [r.flat_display for r in await operation.all_relationships()], default=str))

    @staticmethod
    async def _another(data_svc, id, source=None):
        operation = Operation(id=id, name='another', source=source, access=Access.RED)
        await operation._init_source()
        return await data_svc.store(operation)

    @pytest.mark.parametrize('stored', ['before', 'after'])
    async def test_operation_with_the_id_of_a_fact_source(self, operation, data_svc, stored):
        learn = TestLearnAboutAnExistingFact._learn
        if stored == 'before':
            another = await self._another(data_svc, 'source')
        await learn(operation, '<of its fact source>')
        told = [fact for fact in operation.source.facts if fact.relationships]
        assert bool(told) == (stored == 'after'), 'the fact tells it while only its own team has the id'
        if stored == 'after':
            another = await self._another(data_svc, 'source')
        assert await self._used(another) == set()
        assert await self._used(operation) == {'of its fact source', 'secret', 'saved without a team'}

    async def test_own_fact_tells_what_is_learned(self, operation, add, data_svc):
        """The other team does not see it, whatever has the same id."""
        source = Source(id=operation.id, name='another', facts=[])
        source.access = Access.RED
        await data_svc.store(source)
        fact = await add('known', source=operation.id, access=Access.BLUE)
        await TestLearnAboutAnExistingFact._learn(operation, '<known>')
        assert (fact.links, fact.relationships) == (['link'], ['test.trait(<known>) : learned : learned.trait(<secret>)'])

    async def test_fact_source_with_the_id_of_an_operation(self, operation, data_svc):
        source = Source(id=operation.id, name='another', facts=[Fact('test.trait', '<of the other source>')])
        source.access = Access.RED
        another = await self._another(data_svc, 'another', await data_svc.store(source))
        await TestLearnAboutAnExistingFact._learn(operation, '<of its fact source>')
        assert await self._used(another) == {'of the other source'}
        assert await self._used(operation) == {'of its fact source', 'secret'}  # it is not known whose the saved one is

    async def test_operation_with_the_fact_source_of_the_other_team(self, operation, data_svc):
        another = await self._another(data_svc, 'another', operation.source)
        await TestLearnAboutAnExistingFact._learn(operation, '<of its fact source>')
        assert await self._used(another) == set()
        assert await self._used(operation) == {'of its fact source', 'secret', 'saved without a team'}
        assert 'secret' not in json.dumps([fact.display for fact in another.source.facts])

    async def test_deleted_fact_source_of_the_other_team(self, operation, data_svc):
        """Each operation has only the fact source that it holds itself: its own team goes on with the facts, the other one does not get them."""
        another = await self._another(data_svc, 'another', operation.source)
        await data_svc.remove('sources', dict(id='source'))
        assert await another.all_facts() == []
        assert '<of its fact source>' in [fact.value for fact in await operation.all_facts()]

    async def test_shared_fact_source(self, operation, data_svc):
        """Both teams use it, with what is stored for it without a team."""
        data_svc.ram['sources'][0].access = Access.APP
        another = await self._another(data_svc, 'another', operation.source)
        await TestLearnAboutAnExistingFact._learn(operation, '<of its fact source>')
        assert await self._used(another) == {'of its fact source'}
        assert await self._used(operation) == {'of its fact source', 'secret', 'saved without a team'}
