import base64
import datetime
import inspect
import json
import pickle
import uuid
from unittest.mock import AsyncMock

import marshmallow as ma
import pytest

from app.objects.c_adversary import Adversary, AdversarySchema
from app.objects.c_obfuscator import Obfuscator
from app.objects.c_objective import Objective
from app.objects.c_planner import Planner
from app.objects.c_source import Source
from app.objects.secondclass.c_fact import Fact
from app.objects.secondclass.c_goal import Goal
from app.objects.secondclass.c_link import Link
from app.objects.secondclass.c_relationship import Relationship
from app.objects.secondclass.c_requirement import Requirement
from app.objects.secondclass.c_rule import Rule
from app.planners.atomic import LogicalPlanner
from app.service.rest_svc import RestService
from app.utility.rule_set import RuleAction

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


@pytest.fixture
async def world(ability, agent, executor, operation, data_svc, knowledge_svc, planning_svc, file_svc, fire_event_mock,
                init_base_world):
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
