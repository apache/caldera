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

import copy
import json
import os
from unittest import mock

import pytest

from app.objects.secondclass.c_fact import Fact, OriginType
from app.objects.secondclass.c_relationship import Relationship
from app.objects.secondclass.c_rule import Rule
from app.objects.secondclass.c_link import Link
from app.utility.base_knowledge_svc import BaseKnowledgeService


class TestKnowledgeService:

    async def test_no_duplicate_fact(self, knowledge_svc, fire_event_mock):
        await knowledge_svc.add_fact(Fact(trait='test', value='demo', score=1,
                                     collected_by=['thin_air'], technique_id='T1234'))
        await knowledge_svc.add_fact(Fact(trait='test', value='demo', score=1,
                                     collected_by=['thin_air'], technique_id='T1234'))
        facts = await knowledge_svc.get_facts(dict(trait='test'))
        assert len(facts) == 1

    async def test_no_duplicate_rules(self, knowledge_svc):
        await knowledge_svc.add_rule(Rule(action='BLOCK', trait='a.c', match='.*'))
        await knowledge_svc.add_rule(Rule(action='BLOCK', trait='a.c', match='.*'))
        rules = await knowledge_svc.get_rules(dict(trait='a.c'))
        assert len(rules) == 1

    async def test_no_duplicate_relationship(self, knowledge_svc):
        dummy = Fact(trait='test', value='demo', score=1, collected_by=['thin_air'], technique_id='T1234')
        await knowledge_svc.add_relationship(Relationship(source=dummy, edge='potato', target=dummy))
        await knowledge_svc.add_relationship(Relationship(source=dummy, edge='potato', target=dummy))
        relationships = await knowledge_svc.get_relationships(dict(edge='potato'))
        assert len(relationships) == 1

    async def test_remove_fact(self, knowledge_svc, event_svc, fire_event_mock):
        await knowledge_svc.add_fact(Fact(trait='rtest', value='rdemo', score=1,
                                     collected_by=['thin_air'], technique_id='T1234'),
                                     constraints=dict(test_field='test_value'))
        await knowledge_svc.add_fact(Fact(trait='ktest', value='rdemo', score=1,
                                          collected_by=['thin_air'], technique_id='T1234'))
        await knowledge_svc.delete_fact(dict(trait='rtest'))
        facts = await knowledge_svc.get_facts(dict(value='rdemo'))
        assert len(facts) == 1
        assert len(knowledge_svc._KnowledgeService__loaded_knowledge_module.fact_ram['constraints']) == 0

    async def test_remove_rules(self, knowledge_svc):
        await knowledge_svc.add_rule(Rule(action='rBLOCK', trait='ra.c', match='.*'),
                                     constraints=dict(test_field='test_value'))
        await knowledge_svc.delete_rule(dict(trait='ra.c'))
        rules = await knowledge_svc.get_rules(dict(trait='ra.c'))
        assert len(rules) == 0
        assert len(knowledge_svc._KnowledgeService__loaded_knowledge_module.fact_ram['constraints']) == 0

    async def test_remove_relationship(self, knowledge_svc):
        dummy = Fact(trait='rtest', value='rdemo', score=1, collected_by=['thin_air'], technique_id='T1234')
        await knowledge_svc.add_relationship(Relationship(source=dummy, edge='rpotato', target=dummy),
                                             constraints=dict(test_field='test_value'))
        await knowledge_svc.delete_relationship(dict(edge='rpotato'))
        relationships = await knowledge_svc.get_relationships(dict(edge='rpotato'))
        assert len(relationships) == 0
        assert len(knowledge_svc._KnowledgeService__loaded_knowledge_module.fact_ram['constraints']) == 0

    async def test_update_fact(self, knowledge_svc, fire_event_mock):
        await knowledge_svc.add_fact(Fact(trait='utest', value='udemo', score=1,
                                     collected_by=['thin_air'], technique_id='T1234'))
        await knowledge_svc.update_fact(criteria=dict(trait='utest'),
                                        updates=dict(trait='utest2', value='udemo2'))
        facts = await knowledge_svc.get_facts(dict(trait='utest2'))
        assert len(facts) == 1
        assert facts[0].value == 'udemo2'

    async def test_update_fact_with_empty_values(self, knowledge_svc, fire_event_mock):
        await knowledge_svc.add_fact(Fact(trait='utest', value='empty', score=0))
        updates = dict(score=5, technique_id='T1234', links=['a'], collected_by=['thin_air'])
        await knowledge_svc.update_fact(criteria=dict(trait='utest', value='empty'), updates=updates)
        fact = (await knowledge_svc.get_facts(dict(trait='utest', value='empty')))[0]
        assert {name: getattr(fact, name) for name in updates} == updates

    async def test_update_fact_with_falsy_current_value(self, knowledge_svc, fire_event_mock):
        await knowledge_svc.add_fact(Fact(trait='ftest', value='fdemo', score=0))
        await knowledge_svc.update_fact(criteria=dict(trait='ftest'),
                                        updates=dict(score=2, technique_id='T1234', not_a_field='ignored'))
        facts = await knowledge_svc.get_facts(dict(trait='ftest'))
        assert len(facts) == 1
        assert facts[0].score == 2
        assert facts[0].technique_id == 'T1234'
        assert not hasattr(facts[0], 'not_a_field')

    async def test_update_relationship(self, knowledge_svc):
        dummy = Fact(trait='utest', value='udemo', score=1, collected_by=['thin_air'], technique_id='T1234')
        dummy2 = Fact(trait='utest2', value='udemo2', score=1, collected_by=['thin_air'], technique_id='T4321')
        await knowledge_svc.add_relationship(Relationship(source=dummy, edge='upotato', target=dummy))
        await knowledge_svc.update_relationship(criteria=dict(edge='upotato'),
                                                updates=dict(source=dummy2, edge='ubacon'))
        relationships = await knowledge_svc.get_relationships(dict(edge='ubacon'))
        assert len(relationships) == 1
        assert relationships[0].source == dummy2

    async def test_update_relationship_removes_its_target(self, knowledge_svc):
        target = Fact('t', 'x')
        relationship = Relationship(source=Fact('s', '1'), edge='removed', target=target)
        await knowledge_svc.add_relationship(relationship)
        await knowledge_svc.update_relationship(dict(edge='removed'), dict(target=None, score=3))
        assert relationship.flat_display['target'] == {**Relationship(source=None).flat_display['target'], 'created': mock.ANY}
        assert (relationship.score, target.trait) == (3, 't')
        await knowledge_svc.delete_relationship(dict(edge='removed'))

    async def test_retrieve_fact(self, knowledge_svc, fire_event_mock):
        await knowledge_svc.add_fact(Fact(trait='ttestA', value='tdemoB', score=24,
                                     collected_by=['thin_airA'], technique_id='T1234'))
        await knowledge_svc.add_fact(Fact(trait='ttestB', value='tdemoA', score=42,
                                          collected_by=['thin_airB'], technique_id='T4321'))
        facts = await knowledge_svc.get_facts(dict(trait='ttestB'))
        assert len(facts) == 1
        readable = facts[0].display
        assert readable['value'] == 'tdemoA'
        assert readable['score'] == 42

    @pytest.mark.parametrize('fact', [Fact('shown', '7', source='s', origin_type=OriginType.USER, technique_id='T1', links=['l']),
                                      Fact('shown', 7)])
    async def test_retrieve_by_what_is_shown(self, knowledge_svc, fire_event_mock, fact):
        """A fact is found by each value it shows and by all of them, a relationship by those of its facts."""
        relationship = Relationship(source=fact, edge='shown', target=Fact('other', 'x'))
        await knowledge_svc.add_fact(fact)
        await knowledge_svc.add_relationship(relationship)
        shown = json.loads(json.dumps(fact.display))
        for criteria in (shown, *({name: value} for name, value in shown.items())):
            assert fact in await knowledge_svc.get_facts(criteria), criteria
            assert relationship in await knowledge_svc.get_relationships(dict(source=criteria)), criteria
            assert await knowledge_svc.get_relationships(dict(target=criteria, edge='none')) == []
        for name, value in dict(value='8', origin_type='SEEDED', score=2, created='2000-01-01T00:00:00Z', source='x').items():
            assert fact not in await knowledge_svc.get_facts({**shown, name: value}), name
        await knowledge_svc.delete_fact(shown)
        await knowledge_svc.delete_relationship(dict(edge='shown'))
        assert fact not in await knowledge_svc.get_facts(dict(trait='shown'))

    async def test_facts_by_their_own_ids(self, knowledge_svc, fire_event_mock):
        """This is how the API changes and deletes many at once. No id is made into the text that the API would show."""
        for number in range(200):
            await knowledge_svc.add_fact(Fact(trait='many', value=number))
        ids = tuple(fact._knowledge_id for fact in await knowledge_svc.get_facts(dict(trait='many')))
        with mock.patch.object(BaseKnowledgeService, '_as_shown', wraps=BaseKnowledgeService._as_shown) as as_shown:
            await knowledge_svc.update_fact(criteria=dict(_knowledge_id=ids[:150]), updates=dict(score=7))
            await knowledge_svc.delete_fact(dict(_knowledge_id=ids[100:]))
        assert not as_shown.called
        assert [(fact.value, fact.score) for fact in await knowledge_svc.get_facts(dict(trait='many'))] == [(number, 7) for number in range(100)]

    async def test_retrieve_relationship(self, knowledge_svc):
        dummy = Fact(trait='ttest', value='tdemo', score=1, collected_by=['thin_air'], technique_id='T1234')
        dummy2 = Fact(trait='ttest2', value='tdemo2', score=1, collected_by=['thin_air'], technique_id='T1234')
        await knowledge_svc.add_relationship(Relationship(source=dummy, edge='tpotato', target=dummy2))
        await knowledge_svc.add_relationship(Relationship(source=dummy2, edge='tpotato', target=dummy))
        relationships = await knowledge_svc.get_relationships(dict(edge='tpotato'))
        assert len(relationships) == 2
        specific = await knowledge_svc.get_relationships(dict(source=dummy))
        assert len(specific) == 1
        readable = specific[0].display
        assert readable['edge'] == 'tpotato'
        assert readable['target'].trait == 'ttest2'

    async def test_retrieve_rule(self, knowledge_svc):
        await knowledge_svc.add_rule(Rule(action='tBLOCK', trait='ta.d', match='4.5.*'))
        await knowledge_svc.add_rule(Rule(action='tALLOW', trait='ta.d', match='*.5.*'))
        rules = await knowledge_svc.get_rules(dict(trait='ta.d'))
        assert len(rules) == 2

        fuzzy1 = await knowledge_svc.get_rules(dict(trait='ta.d', match='4.5.6'))
        assert len(fuzzy1) == 2
        fuzzy2 = await knowledge_svc.get_rules(dict(trait='ta.d', match='6.5.4'))
        assert len(fuzzy2) == 1
        assert fuzzy2[0].action == 'tALLOW'
        fuzzy3 = await knowledge_svc.get_rules(dict(trait='ta.d', match='5.*'))
        assert len(fuzzy3) == 2

    async def test_fact_origin(self, knowledge_svc, ability, executor):
        texecutor = executor(name='sh', platform='darwin', command='mkdir test', cleanup='rm -rf test')
        tability = ability(ability_id='123', executors=[texecutor], repeatable=True, buckets=['test'])
        link = Link.load(dict(command='', paw='n1234', ability=tability, executor=next(tability.executors), status=0,
                              id='ganymede'))
        type1_fact = Fact(trait='t1', value='d1', score=1, collected_by=['thin_air'], technique_id='T1234',
                          links=[link.id], origin_type=OriginType.LEARNED)
        type2_fact = Fact(trait='t2', value='d2', score=1, collected_by=['thin_air'], technique_id='T1234',
                          links=[link.id], origin_type=OriginType.LEARNED)
        type3_fact = Fact(trait='t3', value='d3', score=1, collected_by=['tiny_lightning_bolts_running_through_sand'],
                          technique_id='T1234', origin_type=OriginType.SEEDED, source="Europa")
        await knowledge_svc.add_fact(type1_fact)
        await knowledge_svc.add_fact(type2_fact)
        await knowledge_svc.add_fact(type3_fact)
        origin_1, type_1 = await knowledge_svc.get_fact_origin(type1_fact)
        origin_2, type_2 = await knowledge_svc.get_fact_origin(type2_fact.trait)
        origin_3, type_3 = await knowledge_svc.get_fact_origin(type3_fact.trait)
        assert origin_1 == link.id
        assert origin_2 == link.id
        assert origin_3 == 'Europa'
        assert type_1 == OriginType.LEARNED
        assert type_2 == OriginType.LEARNED
        assert type_3 == OriginType.SEEDED

    async def test_restore_state_keeps_a_fact_constraint(self, data_svc, file_svc, knowledge_svc, fire_event_mock,
                                                         tmp_path, monkeypatch):
        """Fix test for the fact store failing to restore once any object has a constraint."""
        module = knowledge_svc._KnowledgeService__loaded_knowledge_module
        saved = module.fact_ram
        monkeypatch.chdir(tmp_path)
        os.mkdir('data')
        monkeypatch.setattr('app.utility.base_knowledge_svc.FACT_STORE_PATH', os.path.join('data', 'fact_store'))
        try:
            module.fact_ram = copy.deepcopy(module.schema)
            await knowledge_svc.add_fact(Fact(trait='restored', value='demo'), constraints=dict(limit='value'))
            await knowledge_svc.save_state()
            module.fact_ram = copy.deepcopy(module.schema)  # forget everything, as a fresh server would
            await knowledge_svc.restore_state()
            facts = await knowledge_svc.get_facts(dict(trait='restored'))
            assert len(facts) == 1
            assert module.fact_ram['constraints'] == {facts[0]._knowledge_id: dict(limit='value')}
        finally:
            module.fact_ram = saved

    async def test_restore_state_round_trips_every_object_kind_with_constraints(self, data_svc, file_svc, knowledge_svc,
                                                                                fire_event_mock, tmp_path, monkeypatch):
        """Type test: restoring the store must reload every object kind it can load, each with its own constraint.

        The class of bug is a part of the store being reloaded wrongly (the id-keyed constraints map read as
        objects, or a kind's constraints silently dropped). The loadable kinds are discovered from the store's
        own loader, so a new kind added without restore coverage fails here instead of losing data at a restart.
        """
        module = knowledge_svc._KnowledgeService__loaded_knowledge_module
        marker = 'kind_round_trip'
        # The code cannot invent a valid sample object, so a builder for each kind is given here; the test fails
        # below if the store learns a loadable kind this table does not cover.
        builders = {
            'facts': dict(
                add=lambda c: knowledge_svc.add_fact(Fact(trait=marker, value='facts'), constraints=c),
                get=lambda: knowledge_svc.get_facts(dict(trait=marker))),
            'relationships': dict(
                add=lambda c: knowledge_svc.add_relationship(
                    Relationship(source=Fact(marker, 'relationships'), edge=marker, target=Fact('t', '1')),
                    constraints=c),
                get=lambda: knowledge_svc.get_relationships(dict(edge=marker))),
            'rules': dict(
                add=lambda c: knowledge_svc.add_rule(Rule(action='BLOCK', trait=marker, match='.*'), constraints=c),
                get=lambda: knowledge_svc.get_rules(dict(trait=marker))),
        }
        loadable = {key for key in module.schema if module._load_wrapper(key) is not None}
        assert loadable == set(builders), \
            'the fact store has a loadable object kind with no restore coverage: %s' % (loadable ^ set(builders))
        assert len(loadable) >= 3  # floor: found 3 on 2026-12-26; lower only with a written reason

        saved = module.fact_ram
        monkeypatch.chdir(tmp_path)
        os.mkdir('data')
        monkeypatch.setattr('app.utility.base_knowledge_svc.FACT_STORE_PATH', os.path.join('data', 'fact_store'))
        try:
            module.fact_ram = copy.deepcopy(module.schema)
            for kind, builder in builders.items():
                await builder['add'](dict(kind=kind))
            await knowledge_svc.save_state()
            module.fact_ram = copy.deepcopy(module.schema)  # forget everything, as a fresh server would
            await knowledge_svc.restore_state()
            expected_constraints = {}
            for kind, builder in builders.items():
                found = await builder['get']()
                assert len(found) == 1, 'expected one restored %s, got %d' % (kind, len(found))
                expected_constraints[found[0]._knowledge_id] = dict(kind=kind)
            assert module.fact_ram['constraints'] == expected_constraints
        finally:
            module.fact_ram = saved

    @pytest.mark.parametrize('empty', [[], {}, None], ids=['as a list', 'as a mapping', 'left out'])
    async def test_restore_state_keeps_every_other_part_beside_an_empty_one(self, data_svc, file_svc, knowledge_svc, fire_event_mock,
                                                                            tmp_path, monkeypatch, empty):
        """Type test: a part of the store without entries may be saved in any form that a version has used, or be left out.

        Version 5.3.0 restores every part as a list, so after its second start it saves the constraints as an empty list.
        The parts come from the store itself, so a new one is tested without a change here.
        """
        module = knowledge_svc._KnowledgeService__loaded_knowledge_module
        marker = Fact('beside', 'an empty part', source='a')
        saved = module.fact_ram
        monkeypatch.chdir(tmp_path)
        os.mkdir('data')
        monkeypatch.setattr('app.utility.base_knowledge_svc.FACT_STORE_PATH', os.path.join('data', 'fact_store'))
        assert len(module.schema) >= 4 and 'constraints' in module.schema
        try:
            for part in module.schema:
                module.fact_ram = copy.deepcopy(module.schema)
                await knowledge_svc.add_fact(copy.copy(marker))
                await knowledge_svc.add_relationship(Relationship(source=marker, edge='beside', target=marker))
                await knowledge_svc.add_rule(Rule(action='BLOCK', trait='beside', match='.*'))
                expected = {name: 0 if name == part else len(content) for name, content in module.fact_ram.items()}
                module.fact_ram[part] = empty
                if empty is None:
                    del module.fact_ram[part]
                await knowledge_svc.save_state()
                module.fact_ram = copy.deepcopy(module.schema)  # forget everything, as a fresh server would
                await knowledge_svc.restore_state()
                assert {name: len(content) for name, content in module.fact_ram.items()} == expected, part
                assert {name: type(content) for name, content in module.fact_ram.items()} == \
                    {name: type(content) for name, content in module.schema.items()}, part
                # and what it holds now can be used: a new fact gets its constraints
                await knowledge_svc.add_fact(Fact('new', part), constraints=dict(limit='value'))
                assert list(module.fact_ram['constraints'].values()) == [dict(limit='value')], part
        finally:
            module.fact_ram = saved
