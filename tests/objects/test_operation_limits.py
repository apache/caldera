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
import itertools
import math
import pickle
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, Mock

import pytest

from app.objects.c_ability import Ability
from app.objects.c_adversary import Adversary, DEFAULT_OBJECTIVE_ID
from app.objects.c_agent import Agent
from app.objects.c_obfuscator import Obfuscator
from app.objects.c_objective import LimitsSchema, Objective
from app.objects.c_operation import Operation
from app.objects.c_planner import Planner
from app.objects.c_source import Source
from app.objects.secondclass.c_executor import Executor
from app.objects.secondclass.c_fact import Fact
from app.objects.secondclass.c_goal import Goal
from app.objects.secondclass.c_link import Link
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld

STEPS = 4
REPORTED = [status for status in Link.states.fget(Link).values() if status >= 0]  # what an agent can say about a command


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
def use_own_config(own_config):
    """Every test of this file starts from the shipped settings."""


@pytest.fixture
def fast_waits(monkeypatch):
    sleep, wait = asyncio.sleep, asyncio.wait
    monkeypatch.setattr(asyncio, 'sleep', lambda delay, *args: sleep(min(delay, 0.01), *args))
    monkeypatch.setattr(asyncio, 'wait', lambda tasks, timeout=None, **kwargs: wait(tasks, timeout=0.01, **kwargs))


@pytest.fixture
async def services(monkeypatch, data_svc, planning_svc, knowledge_svc, contact_svc, event_svc, fire_event_mock):
    for collection in data_svc.ram.values():
        collection.clear()
    await data_svc.store(Obfuscator(name='plain-text', description='', module='app.obfuscators.plain_text'))
    app_svc = AsyncMock(note_commands_given=Mock())
    monkeypatch.setitem(BaseService._services, 'app_svc', app_svc)
    return dict(data_svc=data_svc, planning_svc=planning_svc, contact_svc=contact_svc, event_svc=event_svc,
                rest_svc=AsyncMock(), file_svc=AsyncMock(), app_svc=app_svc)


@pytest.fixture
def make_operation(services, monkeypatch):
    monkeypatch.setattr(Operation, 'write_event_logs_to_disk', AsyncMock())

    async def _make(limits=None, goals=None, planner='app.planners.atomic', objective=None, **kwargs):
        data_svc = services['data_svc']
        executors = [Executor(name='sh', platform='linux', command='run %d' % i, cleanup=['clean %d' % i])
                     for i in range(STEPS)]
        for i, executor in enumerate(executors):
            await data_svc.store(Ability(ability_id=str(i), tactic='test', name='step %d' % i, executors=[executor]))
        own = Objective(id='limited', name='limited', goals=goals or [Goal()], limits=limits)
        own.access = BaseWorld.Access.RED  # one that is shared by all teams has no limits
        await data_svc.store(objective or own)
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
    for agent in operation.agents:
        agent.created -= timedelta(minutes=minutes)  # a command from before that would be one of a deleted agent
    for link in operation.chain:
        if link.collect:
            link.collect -= timedelta(minutes=minutes)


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


@pytest.mark.usefixtures('fast_waits')
class TestLostAnswers:
    """The answer of an agent can come late, or get lost, for example while the server is off. The operation waits for it until
    the agent is not trusted any more. After a restart, it is also lost when the agent calls again and does not bring it."""

    @pytest.fixture
    def leave_with_a_command(self, app_svc, services, make_operation, monkeypatch):
        """Start an operation and let the agent call once, for its command. The next hour goes by without a call: the agent
        sleeps, or the server is off."""
        async def _leave(restart, planner=__name__):
            operation = await make_operation(dict(max_steps=1), planner=planner)
            run = asyncio.ensure_future(operation.run(services))
            await wait_until(lambda: operation.chain)
            assert len((await services['contact_svc'].handle_heartbeat(paw='paw'))[1]) == 1
            if restart:
                run.cancel()
                services['data_svc'].ram = pickle.loads(pickle.dumps(services['data_svc'].ram))
                [operation] = services['data_svc'].ram['operations']
            hour, [agent] = timedelta(hours=1), operation.agents
            agent.last_seen -= hour
            agent.last_trusted_seen -= hour
            operation.start -= hour
            operation.chain[0].collect -= hour
            if restart:
                monkeypatch.setattr(app_svc, 'get_services', lambda: services)
                await app_svc.resume_operations()
            await self._keeps_running(operation)
            operation.base_timeout = operation.link_timeout = 0  # Nobody runs the clean-up.
            return operation, agent
        return _leave

    @staticmethod
    async def _keeps_running(operation):
        for _ in range(20):
            await asyncio.sleep(0.01)
            assert not await operation.is_finished()

    @pytest.mark.parametrize('state', [state.value for state in Operation.States])
    @pytest.mark.parametrize('planner', ['app.planners.atomic', __name__])
    @pytest.mark.parametrize('limit', LimitsSchema().fields)
    async def test_operation_ends_after_a_restart_whatever_was_open(self, app_svc, services, make_operation, monkeypatch,
                                                                    limit, planner, state):
        """A command of each status, which its agent has since yesterday or never got, and nobody who answers. No command or
        clean-up gets time here. When the time is up, the operation waits for nobody. At a step limit, or when it was in its
        clean-up, it waits for its agent, until the server trusts it no more."""
        operation = await make_operation({limit: 1}, planner=planner, auto_close=False)
        operation.base_timeout = operation.link_timeout = 0
        await operation._load_objective(services['data_svc'])
        rewind(operation, 24 * 60)
        for status in Link.states.fget(Link).values():
            for collect in (operation.start, None):
                operation.add_link(make_link(operation, status=status))
                operation.chain[-1].collect = collect
                operation.chain[-1].executor.timeout, operation.chain[-1].executor.cleanup = 0, ['clean']
        operation.state = state
        assert len(LimitsSchema().fields) >= 2 and len(Operation.States) >= 6 and len(operation.chain) >= 16

        restored = pickle.loads(pickle.dumps(operation))
        services['data_svc'].ram['operations'][:] = [restored]
        monkeypatch.setattr(app_svc, 'get_services', lambda: services)
        await app_svc.resume_operations()
        time_is_up = restored.minutes_used >= restored.objective.limits.get('max_minutes', math.inf)
        if state in Operation.get_finished_states() or not time_is_up:
            asyncio.get_running_loop().call_later(0.1, setattr, restored.agents[0], 'trusted', False)
        await wait_until(lambda: restored.finish)

    @pytest.mark.parametrize('limit', LimitsSchema().fields)
    async def test_what_is_awaited_in_the_clean_up_after_a_limit(self, services, make_operation, limit):
        """The server stopped in the clean-up after a limit. When the time is up, the answer to a command of before is not
        awaited any more. At a step limit it is, until the agent calls again and does not bring it."""
        operation = await make_operation({limit: 1})
        await operation._load_objective(services['data_svc'])
        rewind(operation, 60)
        operation.add_link(make_link(operation))
        operation.chain[0].collect, operation.chain[0].executor.cleanup = operation.start, ['clean']
        operation.state = 'cleanup'
        asyncio.get_running_loop().call_later(0.1, setattr, operation.agents[0], 'last_seen',
                                              datetime.now(timezone.utc) + timedelta(minutes=1))
        assert await run_with_agent(operation, services) == ['clean']
        time_is_up = operation.minutes_used >= operation.objective.limits.get('max_minutes', math.inf)
        assert operation.finish and bool(operation.chain[0].finish) != time_is_up
        assert operation.chain[0].result_state(operation_ended=True) == ('no_answer' if time_is_up else 'timed_out')

    @pytest.mark.parametrize('limit', LimitsSchema().fields)
    async def test_held_operation_that_a_limit_has_ended(self, services, make_operation, limit):
        """After a kill it has only its clean-up left, and it waits for the user with that."""
        operation = await make_operation({limit: 1})
        await operation._load_objective(services['data_svc'])
        rewind(operation, 60)
        operation.add_link(make_link(operation, status=0))
        operation.chain[0].collect, operation.chain[0].finish = operation.start, '2026-01-01T00:00:00Z'
        operation.add_link(make_link(operation, status=-3))
        reason = operation.limit_reached()
        assert reason and await operation.hold() == 1
        assert (operation.state, operation.stopped_because, operation.autonomous) == ('cleanup', reason, False)

    @pytest.mark.parametrize('restart', [False, True])
    @pytest.mark.parametrize('planner', ['app.planners.atomic', __name__])
    @pytest.mark.parametrize('status', REPORTED)
    async def test_answer_that_comes_with_the_next_call_counts(self, services, leave_with_a_command, monkeypatch, status,
                                                               planner, restart):
        """However late the agent calls, the operation waits for its answer and saves the facts in it."""
        async def _learn(facts, link, *_):
            await read.wait()
            link.facts.append(Fact(trait='found', value='late'))

        read = asyncio.Event()
        monkeypatch.setitem(BaseService._services, 'learning_svc', Mock(learn=_learn))
        monkeypatch.setitem(BaseService._services, 'file_svc', Mock())
        operation, _ = await leave_with_a_command(restart, planner)
        await services['contact_svc'].handle_heartbeat(paw='paw', results=[
            dict(id=operation.chain[0].unique, output=operation.encode_string('late'), pid=1, status=status)])
        await self._keeps_running(operation)
        read.set()
        await wait_until(lambda: operation.finish)
        saved = services['rest_svc'].persist_source.await_args.args[1]
        assert [fact['value'] for fact in saved['facts']] == ['late']
        assert operation.chain[0].status == status and len(REPORTED) >= 3

    @pytest.mark.parametrize('restart', [False, True])
    @pytest.mark.parametrize('calls', [True, False])
    async def test_agent_without_an_answer_is_not_awaited_for_ever(self, app_svc, services, leave_with_a_command, calls, restart):
        """It calls without the answer, or it does not call any more and loses its trust. Without a restart only the second
        ends the operation: an agent that calls can still bring the answer."""
        operation, agent = await leave_with_a_command(restart)
        if calls:
            await services['contact_svc'].handle_heartbeat(paw='paw')
        if calls and not restart:
            await self._keeps_running(operation)
            agent.last_trusted_seen -= timedelta(hours=1)
        watch = asyncio.ensure_future(app_svc.start_sniffer_untrusted_agents())
        await wait_until(lambda: operation.finish)
        watch.cancel()
        assert bool(agent.trusted) == (calls and restart)

    @pytest.mark.parametrize('restart', [False, True])
    @pytest.mark.parametrize('status', Link.states.fget(Link).values())
    async def test_only_a_discarded_command_is_not_awaited(self, services, leave_with_a_command, status, restart):
        """The agent has the command and is still trusted. Whatever status the command gets, the operation waits for the
        answer, unless the command is one to ignore."""
        operation, agent = await leave_with_a_command(restart)
        operation.chain[0].status = status
        if not operation.chain[0].can_ignore():
            await self._keeps_running(operation)
            operation.chain[0].status = Link.states.fget(Link)['DISCARD']
        await wait_until(lambda: operation.finish)
        assert agent.trusted and not operation.chain[0].finish and len(Link.states.fget(Link)) >= 8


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

    @pytest.mark.parametrize('by_itself', [False, True])
    @pytest.mark.parametrize('state', Operation.get_finished_states())
    async def test_after_a_stop_only_clean_up_is_handed_out(self, services, make_operation, state, by_itself):
        """An operation that ends by itself still hands out what was added before."""
        operation = await make_operation()
        await operation._load_objective(services['data_svc'])
        operation.state, operation.is_closing = state, by_itself
        for cleanup, status in itertools.product((0, 1), Link.states.fget(Link).values()):
            operation.add_link(make_link(operation, cleanup=cleanup, status=status))
        given = {i.id for i in await services['contact_svc']._get_instructions(operation.agents[0])}
        wanted = {link.unique for link in operation.chain if link.collect and (link.cleanup or by_itself)}
        assert given == wanted and len(wanted) == 1 + by_itself
        refused = [link for link in operation.chain if link.refused]
        assert len(refused) == (not by_itself) and all(link.can_ignore() and not link.cleanup for link in refused)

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

    @pytest.mark.usefixtures('fast_waits')
    @pytest.mark.parametrize('options, reason', [
        (dict(adversary=Adversary(name='profile', objective='gone')), 'does not exist'),
        (dict(limits=dict(max_steps='ten')), 'cannot be read'),
        (dict(limits=dict(max_steps=1)), 'step limit'),
        ({}, '')], ids=['no objective', 'unreadable limits', 'limit', 'all steps done'])
    async def test_the_end_is_saved_whatever_ends_it(self, services, make_operation, options, reason):
        """Otherwise the operation starts again, or goes on, when the server was killed."""
        operation, saved = await make_operation(**options), []
        services['app_svc'].save_state.side_effect = lambda: saved.append(pickle.loads(pickle.dumps(operation)))
        await run_with_agent(operation, services)
        assert saved, 'The end was not saved.'
        assert saved[-1].finish and saved[-1].state == 'finished' and reason in saved[-1].stopped_because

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
