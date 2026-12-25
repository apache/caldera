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

import ast
import base64
import datetime
import inspect
import json
import pickle
import uuid
from pathlib import Path
from unittest.mock import AsyncMock

import marshmallow as ma
import pytest

from app.api.v2.schemas.operation_steps_schemas import OperationStepsSchema
from app.objects.c_ability import AbilitySchema
from app.objects.c_adversary import Adversary, AdversarySchema
from app.objects.c_obfuscator import Obfuscator
from app.objects.c_objective import Objective
from app.objects.c_planner import Planner
from app.objects.c_source import Source
from app.objects.secondclass.c_fact import Fact, OriginType
from app.objects.secondclass.c_goal import Goal
from app.objects.secondclass.c_link import Link
from app.objects.secondclass.c_relationship import Relationship
from app.objects.secondclass.c_requirement import Requirement
from app.objects.secondclass.c_rule import Rule
from app.planners.atomic import LogicalPlanner
from app.service.rest_svc import RestService
from app.utility.base_service import BaseService
from app.utility.rule_set import RuleAction

APP = Path(__file__).parents[2] / 'app'
VALUES = ['plain', 'two words', '"quoted"', "it's", 'a$b', ' padded ', 'back\\slash', 10, 1.5, True]
BAD_STEPS = [5, None, [], {}, {'metadata': {}}, {'ability_id': None}, {'ability_id': 'touch', 'metadata': None},
             {'ability_id': 'touch', 'metadata': []}, {'ability_id': 'touch', 'metadata': {'executor_facts': None}},
             {'ability_id': 'touch', 'metadata': {'executor_facts': {'linux': {'trait': 'a', 'value': 'b'}}}},
             {'ability_id': 'touch', 'metadata': {'executor_facts': {'linux': [{'trait': 'a', 'value': 'b'}, {'trait': 'a', 'value': 'c'}]}}},
             {'ability_id': 'touch', 'metadata': {'executor_facts': {'linux': [{'trait': 'a'}]}}},
             {'ability_id': 'touch', 'metadata': {'executor_facts': {'linux': [{'value': 'b'}]}}},
             {'ability_id': 'touch', 'metadata': {'executor_facts': {'linux': [{'trait': 'a', 'value': None}]}}},
             {'ability_id': 'touch', 'metadata': {'executor_facts': {'linux': [{'trait': 'a', 'value': ['b']}]}}},
             {'ability_id': 'touch', 'metadata': {'executor_facts': {'linux': [{'trait': 'a', 'value': 'b', 'score': 2}]}}},
             {'ability_id': 'touch', 'metadata': {'executor_facts': {'linx': [{'trait': 'a', 'value': 'b'}]}}},
             {'ability_id': 'touch', 'metadata': {'executor_facts': {'linux': [], 'Linux': []}}},
             {'ability_id': 'touch', 'metadata': {'step_id': ''}}, {'ability_id': 'touch', 'metadata': {'step_id': 5}},
             {'ability_id': 'touch', 'metadata': {'group': 5}}, {'ability_id': 'touch', 'note': datetime.date(2026, 1, 1)}]


def step(ability_id, step_id=None, **values):
    facts = [dict(trait=trait.replace('_', '.'), value=value) for trait, value in values.items()]
    metadata = dict(executor_facts=dict(linux=facts))
    if step_id:
        metadata['step_id'] = step_id
    return dict(ability_id=ability_id, metadata=metadata)


def commands(links):
    return [base64.b64decode(link.command).decode() for link in links]


class NeverMet:
    """Requirement that no link can satisfy."""
    async def enforce(self, link, operation):
        return False


@pytest.fixture(scope='module', autouse=True)
def use_own_config(own_config):
    """Every test of this file starts from the shipped settings."""


@pytest.fixture
async def world(ability, agent, executor, operation, data_svc, knowledge_svc, planning_svc, file_svc, fire_event_mock):
    async def make(steps, facts=(), rules=(), platforms=('linux',)):
        for key in data_svc.ram:
            data_svc.ram[key] = []
        await data_svc.store(Obfuscator(name='plain-text', description='', module='app.obfuscators.plain_text'))
        await data_svc.store(Objective(id='495a9828-cab1-44dd-a0ca-66e58177d8cc', name='default', goals=[Goal()]))
        specs = dict(touch=dict(command='touch #{file.name}', cleanup='rm #{file.name}'),
                     copy=dict(command='cp #{file.name} #{file.target}'),
                     first=dict(command='cat #{file.name[filters(max=1)]}'),
                     who=dict(command='whoami'), empty=dict(command=None))
        for ability_id, spec in specs.items():
            executors = [executor(name='sh', platform=platform, **spec) for platform in ('linux', 'darwin')]
            await data_svc.store(ability(ability_id=ability_id, name=ability_id, executors=executors, buckets=['test']))
        await data_svc.store(ability(ability_id='guarded', name='guarded', buckets=['test'],
                                     executors=[executor(name='sh', platform='linux', command='cat #{file.name}')],
                                     requirements=[Requirement(module='never.met', relationship_match=[{}])]))
        await data_svc.store(ability(ability_id='once', name='once', buckets=['test', 'other'], singleton=True,
                                     executors=[executor(name='sh', platform='linux', command='mkdir #{file.name}')]))
        agents = [agent(sleep_min=1, sleep_max=2, watchdog=0, executors=['sh'], platform=platform, paw=platform)
                  for platform in platforms]
        for item in agents:
            await data_svc.store(item)
        source = await data_svc.store(Source(id=str(uuid.uuid4()), name='source', facts=list(facts), rules=list(rules)))
        source = Source.load(Source.schema.dump(source))  # The v2 API gives the operation its own copy.
        adversary = await data_svc.store(Adversary(adversary_id='profile', name='profile', atomic_ordering=steps))
        op = operation(name='op', agents=agents, adversary=adversary, source=source, planner=Planner(name='test', planner_id='t'))
        op.objective = data_svc.ram['objectives'][0]
        op.set_start_details()
        await op._init_source()
        await data_svc.store(op)
        return op

    async def load_never_met(*_):
        return NeverMet()
    planning_svc.load_module = load_never_met
    return make


async def finish(operation, link):
    link.finish, link.status = operation.get_current_timestamp(), link.states['SUCCESS']
    operation.add_link(link)


async def run_atomic(operation, planning_svc):
    """Run the operation the way the atomic planner does: one link per agent and turn."""
    planner = LogicalPlanner(operation, planning_svc)
    for _ in range(50):
        turn = [await planner._get_next_atomic_link(await planning_svc.get_links(operation, agent=agent)) for agent in operation.agents]
        if not any(turn):
            return operation.chain
        for link in filter(None, turn):
            await finish(operation, link)
    raise AssertionError('The operation does not end.')


async def run_batch(operation, planning_svc, buckets=None):
    """Run the operation the way the batch and buckets planners do: every available link at once."""
    for _ in range(50):
        links = await planning_svc.get_links(operation, buckets=buckets)
        if not links:
            return operation.chain
        for link in links:
            await finish(operation, link)
    raise AssertionError('The operation does not end.')


class TestProfileSteps:

    async def test_one_ability_with_different_values(self, world, planning_svc):
        steps = [step('touch', file_name='one'), 'who', step('touch', file_name='two')]
        assert commands(await run_atomic(await world(steps), planning_svc)) == ['touch one', 'whoami', 'touch two']
        for buckets in (None, ['test']):
            links = await run_batch(await world(steps), planning_svc, buckets)
            assert commands(links) == ['touch one', 'whoami', 'touch two']

    async def test_cleanup_uses_the_values_of_each_step(self, world, planning_svc):
        operation = await world([step('touch', file_name='one'), step('touch', file_name='two')])
        await run_atomic(operation, planning_svc)
        assert commands(await planning_svc.get_cleanup_links(operation)) == ['rm two', 'rm one']

    async def test_missing_values_come_from_the_operation(self, world, planning_svc):
        operation = await world([step('copy', file_name='one')], facts=[Fact('file.name', 'known'), Fact('file.target', 'known')])
        assert commands(await run_atomic(operation, planning_svc)) == ['cp one known']

    async def test_values_per_platform(self, world, planning_svc):
        both = step('touch', file_name='linux-file')
        both['metadata']['executor_facts']['darwin'] = [dict(trait='file.name', value='mac-file')]
        operation = await world([both, step('touch', file_name='two')], platforms=('linux', 'darwin'))
        links = await run_atomic(operation, planning_svc)
        assert [(link.paw, command) for link, command in zip(links, commands(links))] == \
            [('linux', 'touch linux-file'), ('darwin', 'touch mac-file'), ('linux', 'touch two')]

    async def test_steps_survive_a_restart(self, world, planning_svc):
        operation = await world([step('touch', file_name='one'), step('touch', file_name='two')])
        await finish(operation, (await planning_svc.get_links(operation, agent=operation.agents[0]))[0])
        operation = pickle.loads(pickle.dumps(operation))
        assert commands(await run_atomic(operation, planning_svc)) == ['touch one', 'touch two']

    async def test_steps_round_trip_through_the_schema(self):
        steps = ['who', step('touch', 'a', file_name='one'), step('touch', 'b', file_name='two'), 'no-such-ability']
        steps[1]['metadata'].update(group='files', later='kept')
        steps[2]['note'] = 'kept'
        schema = AdversarySchema()
        assert schema.dump(schema.load(dict(adversary_id='a', name='a', atomic_ordering=steps)))['atomic_ordering'] == steps

    async def test_ability_without_command_is_left_out(self, world, planning_svc):
        assert commands(await run_atomic(await world(['empty', 'who']), planning_svc)) == ['whoami']

    async def test_potential_links_need_no_step(self, world, planning_svc, data_svc):
        operation = await world(['who'])
        links = await planning_svc.generate_and_trim_links(operation.agents[0], operation, data_svc.ram['abilities'])
        assert commands(links) == ['whoami']

    @pytest.mark.parametrize('value', VALUES, ids=repr)
    async def test_step_value_gives_the_same_command_as_a_fact(self, world, planning_svc, value):
        expected = commands(await run_atomic(await world(['touch'], facts=[Fact('file.name', value)]), planning_svc))
        assert commands(await run_atomic(await world([step('touch', file_name=value)]), planning_svc)) == expected

    @pytest.mark.parametrize('value, shown', [('café', 'café'), ('Übung 日本語', 'Übung\\ 日本語'), ('back\\slash', 'back\\\\slash')])
    async def test_a_value_reaches_the_command_and_its_clean_up(self, world, planning_svc, value, shown):
        for steps, facts in (([step('touch', file_name=value)], []), (['touch'], [Fact('file.name', value)])):
            operation = await world(steps, facts=facts)
            assert commands(await run_atomic(operation, planning_svc)) == ['touch ' + shown]
            assert commands(await planning_svc.get_cleanup_links(operation)) == ['rm ' + shown]

    async def test_step_value_wins_for_a_limited_variable(self, world, planning_svc):
        operation = await world([step('first', file_name='own')], facts=[Fact('file.name', 'known')])
        assert commands(await run_atomic(operation, planning_svc)) == ['cat own']

    async def test_step_values_obey_the_source_rules(self, world, planning_svc):
        rules = [Rule(action=RuleAction.DENY, trait='file.name', match='forbidden')]
        operation = await world([step('touch', file_name='forbidden')], rules=rules)
        assert commands(await run_atomic(operation, planning_svc)) == []

    async def test_step_values_do_not_skip_requirements(self, world, planning_svc):
        operation = await world([step('guarded', file_name='own')])
        assert commands(await run_atomic(operation, planning_svc)) == []

    async def test_equal_steps_run_once_each(self, world, planning_svc):
        steps = [step('touch', 'a', file_name='one'), 'who', step('touch', 'b', file_name='one')]
        assert commands(await run_atomic(await world(steps), planning_svc)) == ['touch one', 'whoami', 'touch one']

    async def test_repeated_ability_ids_of_old_profiles_run_once(self, world, planning_svc):
        assert commands(await run_batch(await world(['who', 'touch', 'who']), planning_svc)) == ['whoami']

    async def test_only_used_values_are_recorded(self, world, planning_svc):
        links = await run_atomic(await world([step('who', file_name='one')]), planning_svc)
        assert links[0].used == []

    @pytest.mark.parametrize('value', ['two words', '#{file.target}'])
    async def test_cleanup_gets_the_same_value_as_the_command(self, world, planning_svc, value):
        operation = await world([step('touch', file_name=value)], facts=[Fact('file.target', 'known')])
        command = commands(await run_atomic(operation, planning_svc))[0]
        assert commands(await planning_svc.get_cleanup_links(operation)) == [command.replace('touch', 'rm', 1)]

    async def test_link_shows_its_step(self, world, planning_svc):
        operation = await world([step('touch', 'a', file_name='one'), 'who', step('touch', 'b', file_name='two')])
        await run_atomic(operation, planning_svc)
        for link in await planning_svc.get_cleanup_links(operation):
            operation.add_link(link)
        assert [link.display.get('step_id') for link in operation.chain] == ['a', None, 'b', 'b', 'a']

    async def test_report_lists_every_step_that_did_not_run(self, world, planning_svc, data_svc):
        operation = await world([step('copy', file_name='one')])
        await run_atomic(operation, planning_svc)
        skipped = await operation.get_skipped_abilities_by_agent(data_svc)
        assert [entry['ability_id'] for entry in skipped[0]['linux']] == ['copy']

    async def test_report_lists_a_second_use_that_did_not_run(self, world, planning_svc, data_svc, file_svc):
        operation = await world([step('touch', file_name='one'), step('touch')])
        for link in await run_atomic(operation, planning_svc):
            link.plaintext_command = link.command
        report = await operation.report(file_svc, data_svc)
        skipped = [entry['ability_id'] for key in report if key.startswith('skipped') for agent in report[key]
                   for entries in agent.values() for entry in entries]
        assert skipped == ['touch']

    @pytest.mark.parametrize('bad', BAD_STEPS, ids=repr)
    async def test_schema_rejects_malformed_steps(self, bad):
        with pytest.raises(ma.ValidationError):
            AdversarySchema().load(dict(adversary_id='a', name='a', atomic_ordering=[bad]))

    async def test_schema_rejects_a_step_id_used_twice(self):
        with pytest.raises(ma.ValidationError):
            AdversarySchema().load(dict(name='a', atomic_ordering=[step('touch', 'a'), step('touch', 'a')]))

    async def test_step_value_is_not_stored_as_a_found_fact(self, world, planning_svc):
        operation = await world([step('touch', 'a', file_name='own')])
        link = (await run_atomic(operation, planning_svc))[0]
        found = Relationship(source=Fact('file.name', 'own'), edge='has_owner', target=Fact('file.owner', 'bob'))
        await link.create_relationships([found], operation)
        assert [fact.trait for fact in await operation.all_facts()] == ['file.owner']

    async def test_profile_knows_the_abilities_of_its_steps(self):
        assert Adversary(atomic_ordering=[step('touch', file_name='one')]).has_ability('touch')

    async def test_legacy_api_lists_the_abilities_of_all_steps(self, world):
        await world([step('touch', file_name='one'), 'who'])
        shown = await RestService().display_objects('adversaries', dict(adversary_id='profile'))
        assert [entry['ability_id'] for entry in shown[0]['atomic_ordering']] == ['touch', 'who']

    async def test_profile_accepts_only_what_its_schema_shows(self):
        arguments = set(inspect.signature(Adversary.__init__).parameters) - {'self'}
        assert arguments <= set(AdversarySchema().fields)

    async def test_profile_lists_the_ability_id_of_every_step(self):
        adversary = Adversary(atomic_ordering=['who', step('touch', 'a'), {'ability_id': 'who'}, 'who'])
        assert adversary.ability_ids == ['who', 'touch', 'who', 'who']
        assert Adversary().ability_ids == []

    async def test_platform_names_are_compared_in_lower_case(self):
        bad = step('touch', file_name='one')
        bad['metadata']['executor_facts'] = {'Linux': [dict(trait='file.name', value=10)]}
        adversary = AdversarySchema().load(dict(name='a', atomic_ordering=[bad]))
        assert adversary.atomic_ordering[0]['metadata']['executor_facts'] == {'linux': [dict(trait='file.name', value='10')]}

    async def test_a_step_without_an_id_gets_its_position_in_the_operation_only(self, world, planning_svc):
        steps = [{'ability_id': 'who'}, 'who', {'ability_id': 'who'}, step('who', '#3')]
        operation = await world(steps)
        assert [link.step_id for link in await run_atomic(operation, planning_svc)] == ['#1', None, '##3', '#3']
        assert operation.adversary.atomic_ordering == [{'ability_id': 'who'}, 'who', {'ability_id': 'who'}, step('who', '#3')]

    async def test_an_ability_in_two_buckets_runs_once_per_step(self, world, planning_svc):
        operation = await world([step('once', 'a', file_name='one'), step('once', 'b', file_name='two')])
        links = await planning_svc.get_links(operation, buckets=['test', 'other'])
        assert [link.step_id for link in links] == ['a', 'b']

    async def test_steps_come_in_profile_order_whatever_their_score(self, world, planning_svc):
        operation = await world(['who', step('touch', 'a', file_name='one'), 'touch', step('who', 'b')],
                                facts=[Fact('file.name', 'known', score=9)])
        assert commands(await planning_svc.get_links(operation)) == ['whoami', 'touch one', 'touch known', 'whoami']

    async def test_a_plain_profile_keeps_the_order_by_score(self, world, planning_svc):
        operation = await world(['who', 'touch'], facts=[Fact('file.name', 'known', score=9)])
        assert commands(await planning_svc.get_links(operation)) == ['touch known', 'whoami']

    async def test_a_value_does_not_reach_another_step(self, world, planning_svc):
        operation = await world([step('touch', 'a', file_name='own'), 'touch', step('touch', 'b')],
                                facts=[Fact('file.name', 'known')])
        assert commands(await run_atomic(operation, planning_svc)) == ['touch own', 'touch known', 'touch known']
        assert [fact.value for fact in await operation.all_facts()] == ['known']

    @pytest.mark.parametrize('trait', ['file.name', 'file.target'])
    async def test_a_value_missing_for_the_platform_skips_the_step(self, world, planning_svc, data_svc, trait):
        mixed = step('copy', 'a', file_name='one', file_target='two')
        mixed['metadata']['executor_facts']['darwin'] = [
            value for value in mixed['metadata']['executor_facts']['linux'] if value['trait'] != trait]
        operation = await world([mixed, 'who'], facts=[Fact(trait, 'known')], platforms=('linux', 'darwin'))
        links = await run_atomic(operation, planning_svc)
        assert sorted(zip([link.paw for link in links], commands(links))) == \
            [('darwin', 'whoami'), ('linux', 'cp one two'), ('linux', 'whoami')]
        linux, darwin = await operation.get_skipped_steps_by_agent(data_svc)
        assert linux == {'linux': []}
        assert [(entry['step_id'], entry['reason']) for entry in darwin['darwin']] == \
            [('a', 'The step has no value for %s on darwin' % trait)]

    async def test_a_singleton_runs_a_command_once_and_the_report_says_so(self, world, planning_svc, data_svc):
        steps = [step('once', 'a', file_name='one'), step('once', 'b', file_name='one'), step('once', 'c', file_name='two')]
        for run in (run_atomic, run_batch):
            operation = await world(steps)
            assert commands(await run(operation, planning_svc)) == ['mkdir one', 'mkdir two']
            skipped = (await operation.get_skipped_steps_by_agent(data_svc))[0]['linux']
            assert [(entry['step_id'], entry['reason']) for entry in skipped] == \
                [('b', 'Singleton ability - the command already ran once in this operation')]

    async def test_report_shows_the_step_of_every_command_and_why_others_did_not_run(
            self, world, planning_svc, data_svc, file_svc, ability, executor):
        operation = await world([step('touch', 'a', file_name='one'), step('copy', 'b', file_name='one'),
                                 step('no-such-ability', 'c'), step('server', 'd'), 'copy', 'who'])
        await data_svc.store(ability(ability_id='server', name='server', buckets=['test'],
                                     executors=[executor(name='sh', platform='linux', command='ping #{server} #{paw}')]))
        for link in (await planning_svc.get_links(operation))[:1]:
            await finish(operation, link)
        report = await operation.report(file_svc, data_svc)
        assert [entry['step_id'] for entry in report['steps']['linux']['steps']] == ['a']
        assert [(entry['step_id'], entry['ability_id'], entry['reason']) for entry in report['skipped_steps'][0]['linux']] == \
            [('b', 'copy', 'Fact dependency not fulfilled'), ('c', 'no-such-ability', 'Ability not found'),
             ('d', 'server', 'Operation not completed'), (None, 'copy', 'Fact dependency not fulfilled'),
             (None, 'who', 'Operation not completed')]

    async def test_a_discarded_command_is_the_reason_for_its_own_step_only(self, world, planning_svc, data_svc):
        operation = await world([step('touch', 'a', file_name='one'), step('touch', 'b', file_name='two')])
        link = (await planning_svc.get_links(operation))[0]
        link.status = link.states['DISCARD']
        operation.add_link(link)
        operation.add_ignored_link(link.id)
        skipped = (await operation.get_skipped_steps_by_agent(data_svc))[0]['linux']
        assert [entry['reason_id'] for entry in skipped] == [operation.Reason.LINK_IGNORED.value, operation.Reason.OP_RUNNING.value]
        assert commands(await planning_svc.get_links(operation)) == ['touch two']

    async def test_an_edited_command_does_not_run_its_step_again(self, world, planning_svc, ability):
        operation = await world([step('touch', 'a', file_name='one')])
        link = (await planning_svc.get_links(operation))[0]
        link.ability, link.command = ability(ability_id='edited'), link.encode_string('touch other')
        await finish(operation, link)
        assert await planning_svc.get_links(operation) == []

    async def test_a_plain_id_listed_twice_counts_once_beside_step_objects(self, world, planning_svc):
        operation = await world(['who', step('who', 'a'), 'who'])
        assert [link.step_id for link in await planning_svc.get_links(operation)] == [None, 'a']

    async def test_a_step_that_ran_stays_done_when_its_values_come_in_another_order(self, world, planning_svc):
        operation = await world([step('copy', 'a', file_name='one', file_target='two')])
        link = (await run_atomic(operation, planning_svc))[0]
        link.used.reverse()  # A restart can change the order in which the variables of a command are filled in.
        assert await planning_svc.get_links(operation) == []

    async def test_a_step_with_its_link_id_in_the_command_runs_once(self, world, planning_svc, data_svc, ability, executor):
        planning_svc.add_global_variable_owner(Link)
        operation = await world([step('report', 'a', file_name='one')])
        await data_svc.store(ability(ability_id='report', name='report', executors=[
            executor(name='sh', platform='linux', command='send #{file.name} #{origin_link_id}')]))
        link = (await run_atomic(operation, planning_svc))[0]
        assert commands(operation.chain) == ['send one %s' % link.id]

    async def test_step_with_several_known_values_runs_each_once(self, world, planning_svc):
        operation = await world([step('copy', 'a', file_name='one')], facts=[Fact('file.target', 'x'), Fact('file.target', 'y')])
        for run in (run_atomic, run_batch):
            operation.chain = []
            assert sorted(commands(await run(operation, planning_svc))) == ['cp one x', 'cp one y']

    async def test_links_and_planners_of_an_older_saved_state_load(self, world, planning_svc, data_svc):
        operation = await world(['touch', 'who'], facts=[Fact('file.name', 'known')])
        await finish(operation, (await planning_svc.get_links(operation, agent=operation.agents[0]))[0])
        for stored, names in ((operation.chain[0], ('step_id', 'step_facts')), (operation.planner, ('supports_steps',))):
            for name in names:
                stored.__dict__.pop(name, None)  # a newer link may already rely on the class default
        operation = pickle.loads(pickle.dumps(operation))
        assert operation.planner.supports_steps is False
        assert operation.chain[0].display['step_id'] is None
        assert commands(await run_atomic(operation, planning_svc)) == ['touch known', 'whoami']
        assert commands(await planning_svc.get_cleanup_links(operation)) == ['rm known']

    async def test_clean_up_of_a_command_without_a_step_can_be_saved(self, world, planning_svc, data_svc, executor):
        operation = await world([])
        link = Link(command='', paw='linux', ability=data_svc.ram['abilities'][0],
                    executor=executor(name='sh', platform='linux', command='touch x', cleanup='rm x'))
        await finish(operation, link)
        for cleanup in await planning_svc.get_cleanup_links(operation):
            operation.add_link(cleanup)
        assert commands(pickle.loads(pickle.dumps(operation)).chain) == ['', 'rm x']

    async def test_step_value_is_not_saved_into_a_source(self, world, planning_svc, data_svc):
        class RestStub:
            async def persist_source(self, access, data):
                self.saved = data
        operation = await world([step('touch', 'a', file_name='own')])
        link = pickle.loads(pickle.dumps((await run_atomic(operation, planning_svc))[0]))
        operation.chain = [link]
        await link.create_relationships([Relationship(source=Fact('file.name', 'own'), edge='has_owner', target=Fact('file.owner', 'bob')),
                                         Relationship(source=Fact('file.name', 'found'), edge='has_owner', target=Fact('file.owner', 'eve'))],
                                        operation)
        rest_svc = RestStub()
        await operation._save_new_source(dict(data_svc=data_svc, rest_svc=rest_svc))
        assert [(fact['trait'], fact['value']) for fact in rest_svc.saved['facts']] == \
            [('file.owner', 'bob'), ('file.name', 'found'), ('file.owner', 'eve')]
        assert [relationship['source']['value'] for relationship in rest_svc.saved['relationships']] == ['found']

    @pytest.mark.parametrize('steps, planner_supports_steps, reason', [
        (['who', 'who'], False, None), (['who', step('who', 'a')], True, None),
        (['who', step('who', 'a')], False, 'planner "test" does not support steps'),
        (['who', dict(step('who', 'a'), note='x')], True, 'Step 2 of the profile "p" has fields that this version does not know: note'),
        ([{'ability_id': 'who', 'metadata': {'executor_fact': {}}}], True, 'does not know: executor_fact')])
    async def test_what_keeps_a_profile_from_starting(self, steps, planner_supports_steps, reason):
        adversary = AdversarySchema().load(dict(name='p', atomic_ordering=steps))
        error = adversary.start_error(Planner(name='test', supports_steps=planner_supports_steps))
        assert reason in error if reason else error is None

    async def test_legacy_api_gives_back_what_it_showed(self, world, data_svc):
        steps = ['who', step('touch', 'a', file_name='one'), dict(step('touch', 'b'), name='kept'), {'ability_id': 'who'},
                 step('no-such-ability', 'c')]
        await world(steps)
        shown = (await RestService().display_objects('adversaries', dict(adversary_id='profile')))[0]['atomic_ordering']
        assert [RestService._entry_to_step(entry) for entry in shown] == steps
        for written, read in ((dict(id='who'), 'who'), (dict(ability_id='who'), 'who'), (steps[1], steps[1]), (steps[2], steps[2])):
            assert RestService._entry_to_step(written) == read

    @pytest.mark.parametrize('field', [*sorted(set(AbilitySchema().fields) - {'ability_id'}), 'step', 'note'])
    async def test_legacy_api_keeps_a_step_field_whatever_its_name(self, field):
        for value in ('own', {'ability_id': 'other'}):
            for given in ({'ability_id': 'who', field: value}, {field: value, 'ability_id': 'who'}):
                assert RestService._entry_to_step(given) == given

    async def test_legacy_api_refuses_a_step_that_it_cannot_keep_whole(self):
        for given in ({'id': 'who', 'note': 'x'}, {'note': 'x', 'id': 'who'}, {'step': {'ability_id': 'who'}, 'note': 'x'}):
            with pytest.raises(ma.ValidationError):
                AdversarySchema().load(dict(name='a', atomic_ordering=[RestService._entry_to_step(given)]))

    async def test_only_the_profile_reads_its_raw_steps(self):
        """A raw step is a text or an object, so all other code has to ask the profile for its ability_ids or steps."""
        files = [path for path in sorted(APP.rglob('*.py')) if path.name != 'c_adversary.py']
        assert len(files) > 100
        assert ['%s:%d' % (path.relative_to(APP), node.lineno) for path in files for node in ast.walk(ast.parse(path.read_text()))
                if isinstance(node, ast.Attribute) and node.attr == 'atomic_ordering' and isinstance(node.ctx, ast.Load)] == []


async def run_operation(operation, planning_svc, data_svc, monkeypatch, module='app.planners.atomic', result=0, stop_at=None):
    """Run an operation from start to end with a real planner. Agents answer at once."""
    class Stub:
        def __getattr__(self, _):
            return AsyncMock()

    def add_link(self, link):
        link.collect = datetime.datetime.now(datetime.timezone.utc)
        link.set_result(result, str(result))
        link.finish = self.get_current_timestamp()
        self.chain.append(link)
    monkeypatch.setattr(type(operation), 'add_link', add_link)
    operation.planner = Planner(name='test', planner_id='t', module=module, supports_steps=True, stopping_conditions=stop_at)
    await operation.run(dict(data_svc=data_svc, planning_svc=planning_svc, event_svc=Stub(), rest_svc=Stub(), file_svc=Stub()))
    assert operation.state == 'finished'


class TestStepNotes:

    @pytest.mark.parametrize('steps, options, code, text', [
        (['no-such-ability'], {}, 'ability_not_found', 'This ability is not on the server'),
        (['once'], dict(platforms=('darwin',)), 'wrong_platform', 'Needs linux'),
        (['admin'], {}, 'no_rights', 'Needs Elevated rights'),
        (['empty'], {}, 'no_command', 'The ability has no command for linux'),
        (['touch'], {}, 'value_missing', 'No value for file.name'),
        ([step('touch', 'a', file_name='one')], dict(platforms=('darwin',)), 'value_missing', 'The step has no value for file.name on darwin'),
        (['touch'], dict(facts=[Fact('file.name', 'secret')], rules=[Rule(action=RuleAction.DENY, trait='file.name', match='secret')]),
         'value_blocked', 'All values for file.name are blocked by a rule'),
        ([step('guarded', 'a', file_name='one')], {}, 'condition_not_met', 'Condition not met: never.met'),
    ])
    async def test_a_dropped_step_leaves_its_reason(self, world, planning_svc, data_svc, ability, executor, steps, options, code, text):
        operation = await world(steps, **options)
        await data_svc.store(ability(ability_id='admin', name='admin', privilege='Elevated',
                                     executors=[executor(name='sh', platform='linux', command='id')]))
        operation.agents[0].privilege = 'User'
        for agent in (operation.agents[0], None):
            operation.step_notes = None
            assert await planning_svc.get_links(operation, agent=agent) == []
            (paw, note), = [entry for notes in operation.step_notes.values() for entry in notes.items()]
            assert (paw, note['code'], note['text']) == (operation.agents[0].paw, code, text)

    async def test_a_lost_agent_is_the_reason_for_all_its_steps(self, world, planning_svc):
        operation = await world(['who', step('who', 'a')], platforms=('linux', 'darwin'))
        operation.agents[0].trusted = False
        assert [link.paw for link in await planning_svc.get_links(operation)] == ['darwin', 'darwin']
        assert [{paw: note['code'] for paw, note in notes.items()} for notes in operation.step_notes.values()] == [{'linux': 'agent_lost'}] * 2

    async def test_a_command_that_runs_once_leaves_a_reason_elsewhere(self, world, planning_svc):
        operation = await world(['once'], facts=[Fact('file.name', 'one')], platforms=('linux', 'darwin'))
        operation.agents[1].platform = 'linux'
        link, = await planning_svc.get_links(operation)
        assert operation.step_notes['ability:once']['darwin']['text'] == 'The same command runs elsewhere in this operation'
        link.host = 'lab-ws-01'
        await finish(operation, link)
        assert await planning_svc.get_links(operation) == []
        assert operation.step_notes['ability:once']['darwin']['text'] == 'Already done on lab-ws-01'

    async def test_the_latest_reason_counts_until_the_step_gives_a_command(self, world, planning_svc, knowledge_svc, monkeypatch):
        operation = await world(['touch'])
        for number, blocked in enumerate((False, False, True), start=1):
            monkeypatch.setattr(operation, 'get_current_timestamp', lambda now='time %d' % number: now)
            if blocked:
                operation.rules = [Rule(action=RuleAction.DENY, trait='file.name', match='one')]
                await knowledge_svc.add_fact(Fact('file.name', 'one', source=operation.id))
            await planning_svc.get_links(operation)
            note = operation.step_notes['ability:touch']['linux']
            assert (note['code'], note['first_at'], note['last_at']) == [
                ('value_missing', 'time 1', 'time 1'), ('value_missing', 'time 1', 'time 2'), ('value_blocked', 'time 3', 'time 3')][number - 1]
        operation.rules = []
        assert commands(await planning_svc.get_links(operation)) == ['touch one']
        assert operation.step_notes == {'ability:touch': {}}

    async def test_a_look_at_potential_links_leaves_no_reason(self, world, planning_svc, data_svc):
        operation = await world(['touch', 'guarded', 'empty', 'no-such-ability'])
        operation.agents[0].trusted = False
        assert await RestService().build_potential_links(operation, operation.agents, data_svc.ram['abilities']) == []
        operation.agents[0].trusted = True
        await RestService().build_potential_links(operation, operation.agents, data_svc.ram['abilities'])
        await planning_svc.get_links(operation, trim=False)
        assert operation.step_notes is None

    @pytest.mark.parametrize('prepare, text', [
        (lambda operation: setattr(operation.objective, 'goals', [Goal('file.name', 'x', 1)]), 'The goals of the objective were reached'),
        (lambda operation: setattr(operation, 'state', 'cleanup'), 'The operation was ended'),
        (lambda operation: operation.planner.stopping_conditions.append(Fact('file.name', 'x')), 'A stop condition of the planner was met'),
    ])
    async def test_steps_after_an_early_end_say_why(self, world, planning_svc, data_svc, monkeypatch, prepare, text):
        operation = await world(['who', 'no-such-ability'], facts=[Fact('file.name', 'x')])
        prepare(operation)
        planner = LogicalPlanner(operation, planning_svc, stopping_conditions=operation.planner.stopping_conditions)
        operation.note_step(None, 'no-such-ability', 'linux', 'ability_not_found', 'kept')
        await planning_svc.update_stopping_condition_met(planner, operation)
        await operation._note_steps_left_out(planner)
        assert {key: (notes['linux']['code'], notes['linux']['text']) for key, notes in operation.step_notes.items()} == \
            {'ability:no-such-ability': ('ability_not_found', 'kept'), 'ability:who': ('stopped_early', text)}

    async def test_a_run_that_stops_early_says_so_for_the_steps_left_out(self, world, planning_svc, data_svc, monkeypatch):
        operation = await world(['who', 'touch', 'empty'], facts=[Fact('file.name', 'x')])
        await run_operation(operation, planning_svc, data_svc, monkeypatch, stop_at=[{'file.name': 'x'}])
        assert commands(link for link in operation.chain if not link.cleanup) == ['whoami']
        assert {key: notes['linux']['code'] for key, notes in operation.step_notes.items() if notes} == \
            {'ability:touch': 'stopped_early', 'ability:empty': 'no_command'}

    async def test_the_steps_at_the_start_are_kept(self, world, planning_svc, data_svc, monkeypatch):
        steps = [step('touch', 'a', file_name='one'), 'who', 'no-such-ability', 'who']
        steps[0]['metadata']['group'] = 'files'
        operation = await world(steps)
        await run_operation(operation, planning_svc, data_svc, monkeypatch)
        kept = json.loads(json.dumps(operation.steps_at_start))
        assert [(entry['step_id'], entry['position'], entry['group'], entry['name']) for entry in kept] == \
            [('a', 1, 'files', 'touch'), (None, 2, None, 'who'), (None, 3, None, None)]
        assert kept[0]['values'] == dict(linux=[dict(trait='file.name', value='one')])
        operation.adversary.atomic_ordering[0]['metadata']['executor_facts']['linux'][0]['value'] = 'changed'
        operation.adversary.atomic_ordering.append('touch')
        operation = pickle.loads(pickle.dumps(operation))
        await run_operation(operation, planning_svc, data_svc, monkeypatch)
        assert operation.steps_at_start == kept
        assert json.loads(json.dumps(operation.step_notes)) == operation.step_notes
        assert not {'steps_at_start', 'step_notes'} & set(operation.display)

    async def test_an_operation_that_already_ran_commands_gets_no_steps_at_start(self, world, planning_svc, data_svc, monkeypatch):
        """An older version saved it. What the profile looked like when it started is not known."""
        operation = await world(['who', 'empty'])
        await finish(operation, (await planning_svc.get_links(operation))[0])
        await run_operation(operation, planning_svc, data_svc, monkeypatch)
        assert operation.steps_at_start is None


def check_answer(schema, answer):
    """Compare an answer with the schema that documents it: no field missing, none too many, every value allowed."""
    optional = {'step_id', 'link_id'} if 'from' in schema.fields else set()
    assert set(schema.fields) - optional <= set(answer) <= set(schema.fields)
    for name, value in answer.items():
        field = schema.fields[name]
        inner = getattr(field, 'inner', field)
        if isinstance(inner, ma.fields.Nested):
            for entry in value if inner is not field else [value]:
                if entry is not None or not inner.allow_none:
                    check_answer(inner.schema, entry)
        else:
            field.deserialize(value)


async def report_of(operation, data_svc):
    report = json.loads(json.dumps(await operation.steps_report(data_svc)))
    check_answer(OperationStepsSchema(), report)
    return report


def runs_of(report):
    return [[run['link_id'] for run in step['runs']] for step in report['steps']]


def planner_modules():
    names = ['app.planners.' + path.stem for path in sorted((Path(__file__).parents[2] / 'app' / 'planners').glob('[!_]*.py'))]
    assert names, 'No planner found'
    return names


class TestStepsReport:

    @pytest.mark.parametrize('module', planner_modules())
    async def test_every_step_shows_a_command_or_a_reason_for_every_agent(
            self, world, planning_svc, data_svc, monkeypatch, ability, executor, module):
        """Whatever keeps a step from running, the report says so. The steps use every ability of this test world."""
        operation = await world([], facts=[Fact('file.target', 'blocked')], platforms=('linux', 'darwin', 'windows'),
                                rules=[Rule(action=RuleAction.DENY, trait='file.target', match='blocked')])
        await data_svc.store(ability(ability_id='admin', name='admin', privilege='Elevated',
                                     executors=[executor(name='sh', platform='linux', command='id')]))
        operation.agents[0].privilege = 'User'
        operation.agents[2].trusted = False
        abilities = [item.ability_id for item in data_svc.ram['abilities']]
        assert len(abilities) > 7
        operation.adversary.atomic_ordering = [*abilities, 'no-such-ability', 'who'] + \
            [step(ability_id, 'own-%s' % ability_id, file_name='x') for ability_id in [*abilities, 'no-such-ability']]
        await run_operation(operation, planning_svc, data_svc, monkeypatch, module)
        report = await report_of(operation, data_svc)
        assert len(report['steps']) == 2 * len(abilities) + 2
        for entry in report['steps']:
            assert sorted([run['paw'] for run in entry['runs']] + [reason['paw'] for reason in entry['not_run']]) == \
                ['darwin', 'linux', 'windows'], entry['ability_id']
            # This planner tries every step, so none may be left without a reason of its own.
            assert not {'stopped_early', 'not_yet', None} & {reason['code'] for reason in entry['not_run']}, entry['ability_id']
            assert all(reason['recorded'] and reason['text'] and reason['first_at'] for reason in entry['not_run'])
        codes = {reason['code'] for entry in report['steps'] for reason in entry['not_run']}
        assert len(codes) == 8, codes
        assert report['other_runs'] == []

    async def test_two_uses_of_one_ability_stay_apart(self, world, planning_svc, data_svc):
        steps = [step('touch', 'a', file_name='one'), step('touch', 'b', file_name='one'), 'touch', step('touch', 'touch', file_name='two')]
        operation = await world(steps, facts=[Fact('file.name', 'known')])
        operation.steps_at_start = await operation._describe_steps(data_svc)
        links = await run_atomic(operation, planning_svc)
        links[1].add_detection(dict(state='not_detected', note='', evidence=[]), ('dana', 'account'))
        links[2].add_detection(dict(state='detected', note='first', evidence=[]), ('dana', 'account'))
        links[2].add_detection(dict(state='unknown', note='second', evidence=[]), ('dana', 'account'))
        links[2].add_detection(dict(state='detected', note='third', evidence=['ALERT-1']), ('red', 'api_key'))
        report = await report_of(operation, data_svc)
        assert runs_of(report) == [[link.id] for link in links]
        assert [entry['detection_counts'] for entry in report['steps']] == [
            dict(detected=0, not_detected=0, unknown=1), dict(detected=0, not_detected=1, unknown=0),
            dict(detected=1, not_detected=0, unknown=0), dict(detected=0, not_detected=0, unknown=1)]
        assert report['summary'] == dict(steps=4, commands_run=4, steps_skipped=0, detected=1, not_detected=1, unknown=2)
        run = report['steps'][2]['runs'][0]
        assert (run['detection']['note'], run['detection']['set_by_type']) == ('third', 'api_key')
        assert [mark['note'] for mark in run['detection_history']] == ['second', 'first']

    async def test_values_say_where_they_came_from(self, world, planning_svc, data_svc, knowledge_svc):
        operation = await world(['who', step('touch', 'a', file_name='own'), step('copy', 'b'), step('copy', 'c', file_name='own')],
                                facts=[Fact('file.target', 'given')])
        operation.steps_at_start = await operation._describe_steps(data_svc)
        finder, = [link for link in await planning_svc.get_links(operation) if link.ability.ability_id == 'who']
        await finish(operation, finder)
        await finder.create_relationships([Relationship(source=Fact('file.name', 'found'))], operation)
        await knowledge_svc.add_fact(Fact('file.name', 'typed', source=operation.id, origin_type=OriginType.USER))
        await knowledge_svc.add_fact(Fact('file.name', 'old', source=operation.id))
        await run_atomic(operation, planning_svc)
        report = await report_of(operation, data_svc)
        assert report['steps'][0]['runs'][0]['found'] == [dict(name='file.name', value='found')]
        shown = {(entry['step_id'], value['value']): {key: value[key] for key in value if key not in ('name', 'value')}
                 for entry in report['steps'] for run in entry['runs'] for value in run['values'] if value['name'] == 'file.name'}
        assert shown == {('a', 'own'): {'from': 'profile'}, ('c', 'own'): {'from': 'profile'},
                         ('b', 'found'): {'from': 'step', 'step_id': None, 'link_id': finder.id},
                         ('b', 'typed'): {'from': 'user'}, ('b', 'old'): {'from': None}}
        assert {value['from'] for entry in report['steps'] for run in entry['runs'] for value in run['values']
                if value['name'] == 'file.target'} == {'start'}

    @pytest.mark.parametrize('known, origin', [([Fact('file.name', 'known'), Fact('file.target', 'known')], 'start'), ([], 'imported')])
    async def test_a_value_that_came_into_the_source_later_was_not_known_at_the_start(self, world, planning_svc, data_svc, known, origin):
        operation = await world(['copy'], facts=known)
        operation.steps_at_start = await operation._describe_steps(data_svc)
        expected = {('known', origin)}
        for late in ('late', 'later'):  # the second time the fact source is made again, and has one more
            expected.add((late, 'imported'))
            facts = [*(dict(trait='file.name', value=value) for value, _ in sorted(expected) if value != 'known'), dict(trait='file.target', value='known')]
            await data_svc.store(Source.load(dict(id=operation.source.id, name='source', facts=facts)))
            if not operation.chain:
                await run_atomic(operation, planning_svc)
                values = (await report_of(operation, data_svc))['steps'][0]['runs'][0]['values']
                assert {(value['value'], value['from']) for value in values} == expected
            await data_svc.remove('sources', dict(id=operation.source.id))
            for _ in range(2):  # the second time as after a restart, when the operation stores its copy
                operation.chain[0].used = await operation.all_facts()
                values = (await report_of(operation, data_svc))['steps'][0]['runs'][0]['values']
                assert {(value['value'], value['from']) for value in values} == expected, 'the operation goes on without the fact source'
                await operation._init_source()
        operation.chain[0].used = [Fact('file.target', 'known', source=operation.id, origin_type=OriginType.USER)]
        value, = (await report_of(operation, data_svc))['steps'][0]['runs'][0]['values']
        assert value['from'] == 'user', 'typed into the operation, although the source has the same value'

    async def test_every_state_of_a_link_has_a_word(self, world, planning_svc, data_svc):
        operation = await world(['who'])
        operation.steps_at_start = await operation._describe_steps(data_svc)
        link, = await planning_svc.get_links(operation)
        operation.add_link(link)
        words, collected = {}, datetime.datetime.now(datetime.timezone.utc)
        for state in operation.get_states():
            operation.state = state
            for name, status in link.states.items():
                for collect, finish in ((None, None), (collected, None), (collected, link.get_current_timestamp())):
                    link._status, link.collect, link.finish = status, collect, finish
                    report = await report_of(operation, data_svc)
                    result = report['steps'][0]['runs'][0]['result']
                    words.setdefault(result['state'], set()).add((name, bool(link.collect), bool(link.finish)))
                    assert report['summary']['commands_run'] == bool(link.collect)
        assert set(words) == set(OperationStepsSchema().fields['steps'].inner.schema.fields['runs'].inner.schema.fields['result']
                                 .schema.fields['state'].validate.choices)
        assert words['waiting'] == {('PAUSE', False, False)}
        assert ('SUCCESS', True, False) in words['running'], 'the server is still reading the output'
        assert words['discarded'] == {('DISCARD', False, False)}
        assert words['worked'] >= {('SUCCESS', True, True)} and all(name == 'SUCCESS' for name, _, _ in words['worked'])

    @pytest.mark.parametrize('ended, commands_done, state', [
        (False, None, 'waiting'), (True, None, 'not_tried'), (False, [-1], 'waiting'), (False, [0], 'done_not_checked'),
        (True, [0, 0], 'done_not_checked'), (True, [0, 1], 'failed'), (True, [124], 'failed'), (True, [-2], 'not_tried'),
        (True, [-3], 'not_tried'), (True, [0, -4], 'not_known'), (False, [0, -3], 'waiting')])
    async def test_cleanup_tells_how_far_it_got(self, world, planning_svc, data_svc, ended, commands_done, state):
        operation = await world(['touch', 'who'], facts=[Fact('file.name', 'x')])
        operation.steps_at_start = await operation._describe_steps(data_svc)
        touch, who = await run_atomic(operation, planning_svc)
        operation.state = 'finished' if ended else 'running'
        for number, status in enumerate(commands_done or []):
            cleanup = Link(id='c%d' % number, paw='linux', ability=touch.ability, executor=touch.executor, cleanup=1, status=status)
            cleanup.cleans = [touch.id]
            cleanup.finish = operation.get_current_timestamp() if status >= 0 else None
            operation.add_link(cleanup)
        report = await report_of(operation, data_svc)
        assert [entry['runs'][0]['cleanup'] for entry in report['steps']] == \
            [dict(state=state, link_ids=['c%d' % number for number, _ in enumerate(commands_done or [])]), dict(state='not_needed', link_ids=[])]

    async def test_an_operation_of_an_older_version(self, world, planning_svc, data_svc):
        """It has no record of its steps, of reasons, or of what a clean-up link cleans. The report says what is a guess."""
        operation = await world(['who', 'touch', 'no-such-ability', 'copy', 'once'], facts=[Fact('file.name', 'known')])
        await run_atomic(operation, planning_svc)
        for link in [link for link in await planning_svc.get_cleanup_links(operation)] + operation.chain:
            for name in ('step_id', 'step_facts', 'cleans', 'detections', 'decision', 'exit_code', 'fail_reason'):
                link.__dict__.pop(name, None)
            if link.cleanup:
                await finish(operation, link)
        operation.__dict__.pop('step_notes')
        manual = Link(id='manual', paw='linux', ability=data_svc.ram['abilities'][3], executor=operation.chain[0].executor)
        manual.ability.ability_id = 'typed'
        operation.add_link(manual)
        operation = pickle.loads(pickle.dumps(operation))
        operation.state = 'finished'
        report = await report_of(operation, data_svc)
        assert [entry['step_known'] for entry in report['steps']] == ['derived'] * 5
        assert [len(runs) for runs in runs_of(report)] == [1, 1, 0, 0, 1]
        assert [(run['link_id'], run['note']) for run in report['other_runs']] == [('manual', 'Not from a step of the profile')]
        assert report['steps'][1]['runs'][0]['cleanup'] == dict(state='not_known', link_ids=[])
        assert [(reason['code'], reason['recorded']) for entry in report['steps'] for reason in entry['not_run']] == \
            [('ability_not_found', False), ('value_missing', False)]

        operation.adversary.atomic_ordering.append(step('who', 'a'))
        report = await report_of(operation, data_svc)
        assert [entry['step_known'] for entry in report['steps']] == ['ambiguous', 'derived', 'derived', 'derived', 'derived', 'ambiguous']
        assert [run['link_id'] for run in report['other_runs']] == [operation.chain[0].id, 'manual']
        assert 'more than once' in report['other_runs'][0]['note']
        assert report['steps'][0]['not_run'] == report['steps'][5]['not_run'] == []
        assert report['summary']['steps_skipped'] == 2

    async def test_a_step_whose_turn_has_not_come(self, world, planning_svc, data_svc):
        operation = await world(['who', 'touch'], facts=[Fact('file.name', 'x')])
        operation.steps_at_start = await operation._describe_steps(data_svc)
        operation.add_link([link for link in await planning_svc.get_links(operation) if link.ability.ability_id == 'who'][0])
        for state, code in (('running', 'not_yet'), ('out_of_time', 'stopped_early')):
            operation.state = state
            report = await report_of(operation, data_svc)
            assert [[reason['code'] for reason in entry['not_run']] for entry in report['steps']] == [[], [code]]
        assert report['steps'][0]['runs'][0]['result'] == dict(state='skipped', status=-3, exit_code=None, reason='stopped_early')

    async def test_the_objective_shows_how_many_facts_meet_each_goal(self, world, data_svc):
        operation = await world(['who'], facts=[Fact('file.name', 'one'), Fact('file.name', 'two'), Fact('file.target', 'one')])
        assert (await report_of(operation, data_svc))['objective']['goals'][0]['found'] == 0
        operation.objective.goals = [Goal('file.name', '', 3, '*'), Goal('file.name', 'one', 1)]
        report = await report_of(operation, data_svc)
        assert [(goal['found'], goal['count'], goal['achieved']) for goal in report['objective']['goals']] == [(2, 3, False), (1, 1, False)]
        operation.objective = None
        assert (await report_of(operation, data_svc))['objective'] is None

    async def test_a_limit_is_the_reason_for_what_it_kept_from_running(self, world, planning_svc, data_svc, monkeypatch):
        operation = await world(['who', 'touch', 'empty'], facts=[Fact('file.name', 'x')], platforms=('linux', 'darwin'))
        operation.objective.limits = dict(max_steps=1, max_minutes=60)
        await run_operation(operation, planning_svc, data_svc, monkeypatch)
        report = await report_of(operation, data_svc)
        text = 'The step limit of the objective is reached: 1.'
        reasons = [(entry['ability_id'], reason['code'], reason['text']) for entry in report['steps'] for reason in entry['not_run']]
        assert ('touch', 'outside_limits', text) in reasons
        assert {code for ability_id, code, _ in reasons if ability_id != 'empty'} == {'outside_limits'}
        link = operation.chain[0]
        link.finish = link.collect = None
        link.status, link.refused = link.states['DISCARD'], text
        run = (await report_of(operation, data_svc))['steps'][0]['runs'][0]
        assert (run['result']['state'], run['result']['reason']) == ('skipped', 'outside_limits')
        assert run['cleanup'] == dict(state='not_needed', link_ids=[])
        assert run['decision'] is None, 'nobody decided it'

    async def test_limits_look_the_same_in_every_answer(self, world, planning_svc, data_svc, monkeypatch):
        """The operation, its report and its steps tell the objective, what is used of its limits and why it stopped."""
        operation = await world(['who', 'touch'], facts=[Fact('file.name', 'x')])
        operation.objective.limits = dict(max_steps=1, max_minutes=60)
        await run_operation(operation, planning_svc, data_svc, monkeypatch)
        steps, shown, report = await report_of(operation, data_svc), operation.display, await operation.report(None, data_svc)
        assert steps['objective']['limits'] == shown['objective']['limits'] == report['objectives']['limits'] == dict(max_steps=1, max_minutes=60)
        assert steps['progress'] == shown['progress'] == report['progress']
        assert steps['progress']['steps_used'] == steps['summary']['commands_run'] == 1
        assert steps['stopped_because'] == shown['stopped_because'] == report['stopped_because'] == 'The step limit of the objective is reached: 1.'

    @pytest.mark.parametrize('operator', ['==', '<', '>', '<=', '>=', 'in', '*'])
    async def test_a_goal_counts_no_fact_that_it_cannot_be_compared_with(self, world, data_svc, operator):
        operation = await world(['who'], facts=[Fact('file.name', '5')])
        for value in (None, ['5']):
            await BaseService.get_service('knowledge_svc').add_fact(Fact('file.name', value, source=operation.id))
        operation.objective.goals = [Goal('file.name', '5', 9, operator)]
        goal, = (await report_of(operation, data_svc))['objective']['goals']
        assert goal['found'] == {'==': 1, '<': 0, '>': 0, '<=': 1, '>=': 1, 'in': 2, '*': 3}[operator]
