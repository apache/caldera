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

import asyncio
import pickle
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

import pytest

from app.objects.c_ability import Ability
from app.objects.c_adversary import Adversary, DEFAULT_OBJECTIVE_ID
from app.objects.c_agent import Agent
from app.objects.c_obfuscator import Obfuscator
from app.objects.c_objective import Objective
from app.objects.c_operation import Operation
from app.objects.c_planner import Planner
from app.objects.c_source import Source
from app.objects.secondclass.c_executor import Executor
from app.objects.secondclass.c_fact import Fact
from app.objects.secondclass.c_goal import Goal
from app.objects.secondclass.c_link import Link
from app.utility.base_world import BaseWorld

STEPS = 4


class StuckPlanner:
    """A planner that hands out one batch, then waits for something that never comes."""

    def __init__(self, operation, planning_svc, stopping_conditions=()):
        self.operation = operation
        self.planning_svc = planning_svc

    async def execute(self):
        for link in await self.planning_svc.get_links(self.operation):
            await self.operation.apply(link)
        await asyncio.Event().wait()


LogicalPlanner = StuckPlanner


@pytest.fixture(scope='module', autouse=True)
def own_config():
    """The services of these tests read it, whatever configuration an earlier test left behind."""
    before = dict(BaseWorld._app_configuration)
    for name, file_name in (('main', 'default'), ('agents', 'agents')):
        BaseWorld.apply_config(name, BaseWorld.strip_yml('conf/%s.yml' % file_name)[0])
    yield
    BaseWorld._app_configuration.clear()
    BaseWorld._app_configuration.update(before)


@pytest.fixture
def fast_waits(monkeypatch):
    sleep, wait = asyncio.sleep, asyncio.wait
    monkeypatch.setattr(asyncio, 'sleep', lambda delay, *args: sleep(min(delay, 0.01), *args))
    monkeypatch.setattr(asyncio, 'wait', lambda tasks, timeout=None, **kwargs: wait(tasks, timeout=0.01, **kwargs))


@pytest.fixture
async def services(data_svc, planning_svc, knowledge_svc, contact_svc, event_svc, fire_event_mock):
    for collection in data_svc.ram.values():
        collection.clear()
    await data_svc.store(Obfuscator(name='plain-text', description='', module='app.obfuscators.plain_text'))
    return dict(data_svc=data_svc, planning_svc=planning_svc, contact_svc=contact_svc, event_svc=event_svc,
                rest_svc=AsyncMock(), file_svc=AsyncMock())


@pytest.fixture
def make_operation(services, monkeypatch):
    monkeypatch.setattr(Operation, 'write_event_logs_to_disk', AsyncMock())

    async def _make(limits=None, goals=None, planner='app.planners.atomic', objective=None, **kwargs):
        data_svc = services['data_svc']
        executors = [Executor(name='sh', platform='linux', command='run %d' % i, cleanup=['clean %d' % i])
                     for i in range(STEPS)]
        for i, executor in enumerate(executors):
            await data_svc.store(Ability(ability_id=str(i), tactic='test', name='step %d' % i, executors=[executor]))
        await data_svc.store(objective or Objective(id='limited', name='limited', goals=goals or [Goal()], limits=limits))
        agent = Agent(paw='paw', sleep_min=0, sleep_max=0, watchdog=0, executors=['sh'], platform='linux')
        await data_svc.store(agent)
        operation = Operation(name='test', agents=[agent], source=Source(id='source', name='source'), **{
            'adversary': Adversary(name='profile', objective='limited', atomic_ordering=[str(i) for i in range(STEPS)]),
            'planner': Planner(planner_id='p', name='p', module=planner, params={}), **kwargs})
        operation.set_start_details()
        await data_svc.store(operation)
        return operation
    return _make


async def run_with_agent(operation, services, finish=True):
    """Run the operation while an agent asks for work; returns the commands that the agent got."""
    commands = []
    run = asyncio.ensure_future(operation.run(services))
    for _ in range(3000):
        for instruction in await services['contact_svc']._get_instructions(operation.agents[0]):
            commands.append(operation.decode_bytes(instruction.command))
            link = next(link for link in operation.chain if link.unique == instruction.id)
            if finish or link.cleanup:
                link.finish, link.status = operation.get_current_timestamp(), 0
        if run.done():
            break
        await asyncio.sleep(0.01)
    assert run.done(), 'The operation did not close.'
    run.result()
    return commands


async def wait_until(condition):
    for _ in range(1000):
        if condition():
            return
        await asyncio.sleep(0.01)
    pytest.fail('Waited too long.')


def rewind(operation, minutes):
    operation.start = datetime.now(timezone.utc) - timedelta(minutes=minutes)


def make_link(operation, **kwargs):
    ability = Ability(ability_id='hand', name='by hand', tactic='test', executors=[Executor(name='sh', platform='linux')])
    link = Link(command=operation.encode_string('by hand'), paw='paw', ability=ability,
                executor=next(iter(ability.executors)), **kwargs)
    link.apply_id('host')
    return link


@pytest.mark.usefixtures('fast_waits')
class TestStepLimit:

    @pytest.mark.parametrize('planner', ['app.planners.atomic', __name__])
    @pytest.mark.parametrize('auto_close', [True, False])
    @pytest.mark.parametrize('max_steps', [1, 2])
    async def test_operation_stops_cleans_up_and_closes(self, services, make_operation, planner, auto_close, max_steps):
        operation = await make_operation(dict(max_steps=max_steps), planner=planner, auto_close=auto_close)
        commands = await run_with_agent(operation, services)
        assert commands == ['run %d' % i for i in range(max_steps)] + ['clean %d' % i for i in reversed(range(max_steps))]
        assert operation.state == 'finished' and operation.finish
        assert operation.stopped_because == 'The step limit of the objective is reached: %d.' % max_steps
        assert operation.steps_used == max_steps
        for link in operation.chain:
            assert bool(link.refused) != bool(link.collect)
            assert link.can_ignore() == bool(link.refused)

    async def test_without_limits_every_step_runs(self, services, make_operation):
        operation = await make_operation()
        commands = await run_with_agent(operation, services)
        assert len(commands) == 2 * STEPS
        assert operation.stopped_because == ''

    async def test_steps_that_wait_for_approval_do_not_keep_the_operation_open(self, services, make_operation):
        """With a step by step approval, nobody has to discard the steps that can no longer run."""
        operation = await make_operation(dict(max_steps=1), planner=__name__, autonomous=0)
        operation.base_timeout = operation.link_timeout = 0
        run = asyncio.ensure_future(operation.run(services))
        await wait_until(lambda: len(operation.chain) == STEPS)
        operation.chain[0].status = -3
        await services['contact_svc']._get_instructions(operation.agents[0])
        operation.chain[0].finish, operation.chain[0].status = operation.get_current_timestamp(), 0
        await wait_until(run.done)
        assert [bool(link.refused) for link in operation.chain[:STEPS]] == [False, True, True, True]
        assert operation.finish

    async def test_goal_that_is_met_ends_the_operation_before_the_limit(self, services, make_operation, monkeypatch):
        operation = await make_operation(dict(max_steps=STEPS), goals=[Goal(target='found', value='x', count=1)])
        monkeypatch.setattr(operation, 'all_facts', AsyncMock(return_value=[Fact(trait='found', value='x')]))
        assert await run_with_agent(operation, services) == []
        assert operation.stopped_because == ''
        assert operation.progress['goals'][0]['facts'][0]['value'] == 'x'


@pytest.mark.usefixtures('fast_waits')
class TestTimeLimit:

    @pytest.mark.parametrize('state', ['running', 'paused'])
    @pytest.mark.parametrize('planner', ['app.planners.atomic', __name__])
    async def test_operation_ends_even_if_a_step_never_finishes(self, services, make_operation, planner, state):
        operation = await make_operation(dict(max_minutes=5), planner=planner)
        operation.base_timeout = operation.link_timeout = 0
        run = asyncio.ensure_future(operation.run(services))
        await wait_until(lambda: operation.chain)
        assert len(await services['contact_svc']._get_instructions(operation.agents[0])) >= 1
        operation.state = state
        await asyncio.sleep(0.01)
        assert not run.done()
        rewind(operation, 5)
        await wait_until(run.done)
        assert operation.stopped_because == 'The time limit of the objective is reached: 5 min.'
        assert operation.finish
        assert any(link.cleanup for link in operation.chain)

    async def test_time_is_checked_when_the_step_is_handed_out(self, services, make_operation):
        operation = await make_operation(dict(max_minutes=5))
        await operation._load_objective(services['data_svc'])
        operation.add_link(make_link(operation))
        rewind(operation, 5)
        assert await services['contact_svc']._get_instructions(operation.agents[0]) == []
        assert operation.chain[0].refused


class TestGate:

    async def test_only_the_steps_within_the_limit_pass_whoever_added_them(self, services, make_operation):
        operation = await make_operation(dict(max_steps=2))
        await operation._load_objective(services['data_svc'])
        for _ in range(4):
            operation.add_link(make_link(operation))
        operation.add_link(make_link(operation, cleanup=1))
        instructions = await services['contact_svc']._get_instructions(operation.agents[0])
        assert [i.id for i in instructions] == [operation.chain[i].unique for i in (0, 1, 4)]
        refused = operation.chain[2]
        assert refused.display['refused'] == operation.limit_reached()
        refused.status = refused.states['EXECUTE']  # The old API can set any status.
        assert await services['contact_svc']._get_instructions(operation.agents[0]) == []
        assert refused.status == refused.states['DISCARD']

    async def test_command_in_both_lists_keeps_to_the_limit(self, services, make_operation):
        """A plugin that answers by itself puts its commands into the operation and gives them to the agent as well."""
        operation = await make_operation(dict(max_steps=1))
        await operation._load_objective(services['data_svc'])
        agent = operation.agents[0]
        for _ in range(3):
            operation.add_link(make_link(operation))
            agent.links.append(operation.chain[-1])
        for given in (1, 0):  # The agent asks twice.
            assert len(await services['contact_svc']._get_instructions(agent)) == given
        assert [bool(link.collect) for link in operation.chain] == [True, False, False]
        assert [bool(link.refused) for link in operation.chain] == [False, True, True]

    @pytest.mark.parametrize('in_operation, for_agent', [(True, False), (False, True), (True, True)])
    async def test_ignored_commands_are_not_handed_out(self, services, make_operation, in_operation, for_agent):
        """Nobody waits for a command that can be ignored, so no agent may get it, whichever list it is in."""
        operation = await make_operation()
        await operation._load_objective(services['data_svc'])
        agent = operation.agents[0]
        links = [make_link(operation) for _ in Link.states.fget(Link)]
        for link, status in zip(links, Link.states.fget(Link).values()):
            link.status = status
            if in_operation:
                operation.add_link(link)
            if for_agent:
                agent.links.append(link)
        ignored = {link.unique for link in links if link.can_ignore()}
        assert len(ignored) >= 2
        given = {instruction.id for instruction in await services['contact_svc']._get_instructions(agent)}
        assert given
        assert not given & ignored

    async def test_without_readable_limits_only_clean_up_passes(self, services, make_operation):
        """Plugins add steps to operations that nobody started, so the check at the start is not enough."""
        operation = await make_operation()
        await operation._load_objective(services['data_svc'])
        operation.objective.limits = None
        for cleanup in (0, 1):
            operation.add_link(make_link(operation, cleanup=cleanup))
        instructions = await services['contact_svc']._get_instructions(operation.agents[0])
        assert [i.id for i in instructions] == [operation.chain[1].unique]
        assert 'cannot be read' in operation.chain[0].refused

    async def test_refused_steps_are_not_cleaned_up(self, services, make_operation):
        operation = await make_operation(dict(max_steps=1))
        await operation._load_objective(services['data_svc'])
        for link in await services['planning_svc'].get_links(operation):
            operation.add_link(link)
        await services['contact_svc']._get_instructions(operation.agents[0])
        links = list(await services['planning_svc'].get_cleanup_links(operation, operation.agents[0]))
        assert [operation.decode_bytes(link.command) for link in links] == ['clean 0']

    async def test_steps_added_by_hand(self, services, make_operation):
        operation = await make_operation(dict(max_steps=1))
        await operation._load_objective(services['data_svc'])
        assert operation.get_refusal(make_link(operation)) == ''
        assert 'clean-up' in operation.get_refusal(make_link(operation, cleanup=1))
        operation.add_link(make_link(operation))
        await services['contact_svc']._get_instructions(operation.agents[0])
        assert operation.get_refusal(make_link(operation)) == operation.limit_reached() != ''
        operation.objective.limits = {}
        assert operation.get_refusal(make_link(operation, cleanup=1)) == ''


class TestStart:

    @pytest.mark.parametrize('limits', [None, dict(max_steps='ten'), dict(max_hosts=1)])
    async def test_limits_that_cannot_be_read(self, services, make_operation, limits):
        operation = await make_operation(dict(max_steps=1))
        (await services['data_svc'].locate('objectives', dict(id='limited')))[0].limits = limits
        await operation.run(services)
        assert 'cannot be read' in operation.stopped_because
        assert operation.state == 'finished' and operation.finish and not operation.chain

    async def test_own_objective_that_cannot_be_read(self, services, make_operation):
        """A plugin can give an operation its objective, without a start through the API."""
        operation = await make_operation(dict(max_steps=1))
        await operation._load_objective(services['data_svc'])
        operation.objective.limits = None
        assert 'cannot be read' in await operation.get_start_error(services['data_svc'])
        await operation.run(services)
        assert 'cannot be read' in operation.stopped_because
        assert operation.finish and not operation.chain

    @pytest.mark.usefixtures('fast_waits')
    async def test_operation_with_steps_still_cleans_up(self, services, make_operation):
        """It is resumed after a restart, so its steps have to be cleaned up even if it may not start new ones."""
        operation = await make_operation(auto_close=True)
        await operation._load_objective(services['data_svc'])
        operation.add_link((await services['planning_svc'].get_links(operation))[0])
        await services['contact_svc']._get_instructions(operation.agents[0])
        operation.chain[0].finish, operation.chain[0].status = operation.get_current_timestamp(), 0
        operation.objective.limits = None
        assert await run_with_agent(operation, services) == ['clean 0']
        assert 'cannot be read' in operation.stopped_because

    async def test_missing_objective(self, services, make_operation):
        operation = await make_operation(adversary=Adversary(name='profile', objective='gone'))
        await services['data_svc'].store(Objective(id=DEFAULT_OBJECTIVE_ID, name='default', goals=[Goal()]))
        operation.adversary.verify(log=services['data_svc'].log, abilities=[], objectives=[])
        await operation.run(services)
        assert 'gone' in operation.stopped_because
        assert operation.finish and not operation.chain
        report = await operation.report(services['file_svc'], services['data_svc'])
        assert report['stopped_because'] == operation.stopped_because

    @pytest.mark.parametrize('default_id', [DEFAULT_OBJECTIVE_ID, 'own-default'])
    async def test_profile_without_an_objective_gets_the_default(self, services, make_operation, default_id):
        operation = await make_operation(adversary=Adversary(name='profile'),
                                         objective=Objective(id=default_id, name='default', goals=[Goal()]))
        assert await operation.get_start_error(services['data_svc']) == ''
        await operation._load_objective(services['data_svc'])
        assert operation.objective.id == default_id

    async def test_resumed_operation_keeps_its_limits_and_progress(self, services, make_operation):
        operation = await make_operation(dict(max_steps=5))
        await operation._load_objective(services['data_svc'])
        operation.objective.limits = dict(max_steps=2)
        operation.objective.goals[0].achieved = True
        restored = pickle.loads(pickle.dumps(operation))
        await services['data_svc'].remove('objectives', dict(id='limited'))
        assert await restored.get_start_error(services['data_svc']) == ''
        await restored._load_objective(services['data_svc'])
        assert restored.objective.limits == dict(max_steps=2)
        assert restored.objective.goals[0].achieved

    async def test_operation_resumed_during_its_clean_up_still_tells_why_it_ended(self, services, make_operation):
        operation = await make_operation(dict(max_steps=1))
        await operation._load_objective(services['data_svc'])
        operation.stopped_because, operation.state = 'a limit', 'cleanup'
        restored = pickle.loads(pickle.dumps(operation))
        await restored.run(services)
        assert restored.finish
        assert restored.stopped_because == 'a limit'

    async def test_operation_of_an_older_version(self, services, make_operation):
        """Restored objects skip __init__ and only have the fields of the version that saved them."""
        operation = await make_operation()
        for objective in await services['data_svc'].locate('objectives'):
            del objective.__dict__['limits']
        assert await operation.get_start_error(services['data_svc']) == ''
        await operation._load_objective(services['data_svc'])
        operation.objective.limits = {}
        operation.add_link(make_link(operation))
        operation.stopped_because, operation.chain[0].refused = 'a limit', 'a limit'
        operation.objective.goals[0].satisfied([])
        for restored in (operation, operation.objective, operation.objective.goals[0], operation.chain[0]):
            newer_fields = set(vars(restored)) & set(vars(type(restored)))
            assert newer_fields, 'A field with a class default is one that an older version may not have.'
            for field in newer_fields:
                del restored.__dict__[field]
        assert operation.display['stopped_because'] == ''
        assert 'refused' not in operation.display['chain'][0]
        assert len(await services['contact_svc']._get_instructions(operation.agents[0])) == 1
