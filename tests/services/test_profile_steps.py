import base64
import inspect
import pickle
import uuid

import marshmallow as ma
import pytest

from app.objects.c_adversary import Adversary, AdversarySchema
from app.objects.c_obfuscator import Obfuscator
from app.objects.c_objective import Objective
from app.objects.c_planner import Planner
from app.objects.c_source import Source
from app.objects.secondclass.c_fact import Fact
from app.objects.secondclass.c_goal import Goal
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
             {'ability_id': 'touch', 'metadata': {'executor_facts': {'linux': [{'trait': 'a', 'value': 'b'}, {'trait': 'a', 'value': 'c'}]}}}]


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

    @pytest.mark.parametrize('value', [
        value if value == 'plain' else pytest.param(value, marks=pytest.mark.xfail(
            strict=True, reason='Step values are stripped, not escaped, and dropped when they are not text.'))
        for value in VALUES], ids=repr)
    async def test_step_value_gives_the_same_command_as_a_fact(self, world, planning_svc, value):
        expected = commands(await run_atomic(await world(['touch'], facts=[Fact('file.name', value)]), planning_svc))
        assert commands(await run_atomic(await world([step('touch', file_name=value)]), planning_svc)) == expected

    @pytest.mark.xfail(strict=True, reason='A limited variable, #{trait[filters(...)]}, ignores the step value.')
    async def test_step_value_wins_for_a_limited_variable(self, world, planning_svc):
        operation = await world([step('first', file_name='own')], facts=[Fact('file.name', 'known')])
        assert commands(await run_atomic(operation, planning_svc)) == ['cat own']

    @pytest.mark.xfail(strict=True, reason='Step values skip the allow and deny rules of the fact source.')
    async def test_step_values_obey_the_source_rules(self, world, planning_svc):
        rules = [Rule(action=RuleAction.DENY, trait='file.name', match='forbidden')]
        operation = await world([step('touch', file_name='forbidden')], rules=rules)
        assert commands(await run_atomic(operation, planning_svc)) == []

    @pytest.mark.xfail(strict=True, reason='Requirements are not checked when the step supplies every variable.')
    async def test_step_values_do_not_skip_requirements(self, world, planning_svc):
        operation = await world([step('guarded', file_name='own')])
        assert commands(await run_atomic(operation, planning_svc)) == []

    @pytest.mark.xfail(strict=True, reason='A step equal to an earlier one counts as already completed.')
    async def test_equal_steps_run_once_each(self, world, planning_svc):
        steps = [step('touch', 'a', file_name='one'), 'who', step('touch', 'b', file_name='one')]
        assert commands(await run_atomic(await world(steps), planning_svc)) == ['touch one', 'whoami', 'touch one']

    @pytest.mark.xfail(strict=True, reason='An ability id listed twice now runs twice with the batch and buckets planners.')
    async def test_repeated_ability_ids_of_old_profiles_run_once(self, world, planning_svc):
        assert commands(await run_batch(await world(['who', 'touch', 'who']), planning_svc)) == ['whoami']

    @pytest.mark.xfail(strict=True, reason='A value for a variable the command does not have is recorded as used.')
    async def test_only_used_values_are_recorded(self, world, planning_svc):
        links = await run_atomic(await world([step('who', file_name='one')]), planning_svc)
        assert links[0].used == []

    @pytest.mark.parametrize('value', ['two words', '#{file.target}'])
    @pytest.mark.xfail(strict=True, reason='The command gets the raw step value, its clean-up command the escaped one.')
    async def test_cleanup_gets_the_same_value_as_the_command(self, world, planning_svc, value):
        operation = await world([step('touch', file_name=value)], facts=[Fact('file.target', 'known')])
        command = commands(await run_atomic(operation, planning_svc))[0]
        assert commands(await planning_svc.get_cleanup_links(operation)) == [command.replace('touch', 'rm', 1)]

    @pytest.mark.xfail(strict=True, reason='Nothing in a link shows which profile step it came from.')
    async def test_link_shows_its_step(self, world, planning_svc):
        operation = await world([step('touch', 'a', file_name='one'), 'who', step('touch', 'b', file_name='two')])
        await run_atomic(operation, planning_svc)
        for link in await planning_svc.get_cleanup_links(operation):
            operation.add_link(link)
        assert [link.display.get('step_id') for link in operation.chain] == ['a', None, 'b', 'b', 'a']

    @pytest.mark.xfail(strict=True, reason='Skipped abilities are looked up by id, so a step with values is never listed.')
    async def test_report_lists_every_step_that_did_not_run(self, world, planning_svc, data_svc):
        operation = await world([step('copy', file_name='one')])
        await run_atomic(operation, planning_svc)
        skipped = await operation.get_skipped_abilities_by_agent(data_svc)
        assert [entry['ability_id'] for entry in skipped[0]['linux']] == ['copy']

    @pytest.mark.xfail(strict=True, reason='An ability that ran in one step hides its other steps that did not run.')
    async def test_report_lists_a_second_use_that_did_not_run(self, world, planning_svc, data_svc, file_svc):
        operation = await world([step('touch', file_name='one'), step('touch')])
        for link in await run_atomic(operation, planning_svc):
            link.plaintext_command = link.command
        report = await operation.report(file_svc, data_svc)
        skipped = [entry['ability_id'] for key in report if key.startswith('skipped') for agent in report[key]
                   for entries in agent.values() for entry in entries]
        assert skipped == ['touch']

    @pytest.mark.parametrize('bad', [
        bad if bad is None else pytest.param(bad, marks=pytest.mark.xfail(
            strict=True, reason='The schema accepts any value as a step.')) for bad in BAD_STEPS], ids=repr)
    async def test_schema_rejects_malformed_steps(self, bad):
        with pytest.raises(ma.ValidationError):
            AdversarySchema().load(dict(adversary_id='a', name='a', atomic_ordering=[bad]))

    @pytest.mark.xfail(strict=True, reason='The schema does not look at step ids.')
    async def test_schema_rejects_a_step_id_used_twice(self):
        with pytest.raises(ma.ValidationError):
            AdversarySchema().load(dict(name='a', atomic_ordering=[step('touch', 'a'), step('touch', 'a')]))

    @pytest.mark.xfail(strict=True, reason='A parser that names a variable of the command stores its step value as a found fact.')
    async def test_step_value_is_not_stored_as_a_found_fact(self, world, planning_svc):
        operation = await world([step('touch', 'a', file_name='own')])
        link = (await run_atomic(operation, planning_svc))[0]
        found = Relationship(source=Fact('file.name', 'own'), edge='has_owner', target=Fact('file.owner', 'bob'))
        await link.create_relationships([found], operation)
        assert [fact.trait for fact in await operation.all_facts()] == ['file.owner']

    @pytest.mark.xfail(strict=True, reason='has_ability() compares the id with the whole step.')
    async def test_profile_knows_the_abilities_of_its_steps(self):
        assert Adversary(atomic_ordering=[step('touch', file_name='one')]).has_ability('touch')

    @pytest.mark.xfail(strict=True, reason='The legacy API looks a step up as if it were an ability id.')
    async def test_legacy_api_lists_the_abilities_of_all_steps(self, world):
        await world([step('touch', file_name='one'), 'who'])
        shown = await RestService().display_objects('adversaries', dict(adversary_id='profile'))
        assert [entry['ability_id'] for entry in shown[0]['atomic_ordering']] == ['touch', 'who']

    @pytest.mark.xfail(strict=True, reason='The profile accepts metadata, and any other name, that its schema silently drops.')
    async def test_profile_accepts_only_what_its_schema_shows(self):
        arguments = set(inspect.signature(Adversary.__init__).parameters) - {'self'}
        assert arguments <= set(AdversarySchema().fields)
