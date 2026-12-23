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
"""An operation ends when a user stops it, it does not wait for an agent that is gone, and a late answer is stored.

The tests act as a user and an agent do: requests to the REST API, calls of an agent to the contact service, and the
server's own watch for silent agents, with the settings of conf/agents.yml. Only the clock is made to run faster.

What an operation can wait for is not listed here: the tests take the states of operations and links, the planners of core
and the routes that delete an agent from the code, and put an operation into each combination.
"""
import asyncio
import datetime as dt
import itertools
import pickle
import pkgutil
import re
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

import app.planners
from app.objects.c_ability import Ability
from app.objects.c_adversary import Adversary
from app.objects.c_obfuscator import Obfuscator
from app.objects.c_objective import Objective
from app.objects.c_operation import Operation
from app.objects.c_planner import Planner
from app.objects.c_source import Source
from app.objects.secondclass.c_executor import Executor
from app.objects.secondclass.c_goal import Goal
from app.objects.secondclass.c_link import Link
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld

MINUTE, HOUR = 60, 3600
NEVER = 10000 * HOUR
STEPS = 3
PLANNERS = {module.name: ('app.planners.%s' % module.name, {}) for module in pkgutil.iter_modules(app.planners.__path__)}
PLANNERS['bucket'] = (__name__, {})
STUCK = {'stuck': (__name__, dict(stuck=True))}
FINISHED = Operation.get_finished_states()
UNFINISHED = [state for state in Operation.get_states() if state not in FINISHED]
SITUATIONS = list(itertools.product(UNFINISHED, Link().states.values(), (False, True)))  # of an operation with an open link


class LogicalPlanner:
    """Runs the tactic with exhaust_bucket() of the planning service, as the planners of the stockpile plugin do. A stuck one
    waits for something of its own after that, and it never comes."""

    def __init__(self, operation, planning_svc, stuck=False, stopping_conditions=()):
        self.operation, self.planning_svc, self.stopping_conditions = operation, planning_svc, stopping_conditions
        self.stopping_condition_met, self.next_bucket, self.stuck = False, 'discovery', stuck

    async def execute(self):
        if self.stuck:
            for link in await self.planning_svc.get_links(self.operation):
                await self.operation.apply(link)
            await asyncio.Event().wait()
        await self.planning_svc.execute_planner(self)

    async def discovery(self):
        await self.planning_svc.exhaust_bucket(self, 'discovery', self.operation)
        self.next_bucket = None


class Clock:
    """The time of the event loop and of Caldera. While it is `fast`, waiting takes no time: when nothing is ready to
    run, the clock moves on to the next moment at which something is."""

    def __init__(self, loop, monkeypatch):
        self.offset, self.fast, clock = 0.0, False, self
        select = loop._selector.select

        def _select(timeout=None):
            if not self.fast or not timeout:
                return select(timeout)
            events = select(min(timeout, 0.001))
            if not events:
                self.offset += timeout
            return events

        class Moment(dt.datetime):
            @classmethod
            def now(cls, tz=None):
                return dt.datetime.now(tz) + dt.timedelta(seconds=clock.offset)

        monkeypatch.setattr(loop._selector, 'select', _select)
        monkeypatch.setattr(loop, 'time', lambda: time.monotonic() + self.offset)
        for name, module in list(sys.modules.items()):
            if name.startswith('app.') and getattr(module, 'datetime', None) is dt.datetime:
                monkeypatch.setattr(module, 'datetime', Moment)

    async def pass_time(self, seconds):
        self.fast = True
        try:
            await asyncio.sleep(seconds)
        finally:
            self.fast = False


class AgentProgram:
    """Calls every 30 seconds, also while it runs a command, and sends each answer once, as sandcat does. It keeps its name when the
    server does not know it any more."""

    def __init__(self, paw):
        self.paw, self.commands, self.loses, self.seconds, self.on = paw, [], (), 1, True
        self.group = 'red'

    async def call(self, **kwargs):
        return await BaseService.get_service('contact_svc').handle_heartbeat(
            paw=self.paw, platform='linux', executors=['sh'], group=self.group, host='host-%s' % self.paw, username='user',
            privilege='User', contact='HTTP', server='http://127.0.0.1:8888', **kwargs)

    async def answer(self, instruction):
        await self.call(results=[dict(id=instruction.id, output=BaseWorld.encode_string('done'), stderr='', exit_code='0',
                                      pid=1, status=0)])

    async def work(self):
        while self.on:
            for instruction in (await self.call())[1]:
                command = BaseWorld.decode_bytes(instruction.command)
                self.commands.append(command)
                asyncio.ensure_future(self.run(command, instruction))
            await asyncio.sleep(30)

    async def run(self, command, instruction):
        await asyncio.sleep(self.seconds)
        if command not in self.loses and self.on:
            await self.answer(instruction)


def running_operations():
    return [task for task in asyncio.all_tasks() if getattr(task.get_coro(), '__qualname__', '') == 'Operation.run']


class User:
    """A signed-in user with a browser."""

    def __init__(self, client, cookies, clock):
        self.client, self.cookies, self.clock = client, cookies, clock

    async def ask(self, method, path, expected=(200, 201, 204), **kwargs):
        response = await self.client.request(method, '/api/v2/' + path, cookies=self.cookies, **kwargs)
        assert response.status in expected, await response.text()
        return await response.json() if response.status in (200, 201) else None

    async def ask_legacy(self, method, index, **data):
        """Returns True if the server did it."""
        response = await self.client.request(method, '/api/rest', cookies=self.cookies, json=dict(index=index, **data))
        return response.status == 200 and 'error' not in (await response.json() or {})

    async def start(self, planner='atomic', **kwargs):
        body = dict(name='mine', group='red', adversary=dict(adversary_id='profile'), source=dict(id='source'),
                    planner=dict(id=planner), obfuscator='plain-text', jitter='0/1', auto_close=True, autonomous=1,
                    state='running')
        return (await self.ask('POST', 'operations', json={**body, **kwargs}))['id']

    async def set_state(self, operation, state):
        """The web page sends the whole operation back with the new state. Its button "Stop" sends "cleanup"."""
        shown = await self.ask('GET', 'operations/' + operation)
        await self.ask('PATCH', 'operations/' + operation, json={**shown, 'state': state})

    async def stop(self, operation):
        await self.set_state(operation, 'cleanup')

    async def stop_legacy(self, operation, state):
        assert await self.ask_legacy('POST', 'operation', op_id=operation, state=state)

    async def find(self, operation):
        [stored] = await BaseService.get_service('data_svc').locate('operations', dict(id=operation))
        return stored

    async def has_ended(self, operation):
        """It has an end time, and nothing of it runs any more."""
        return bool((await self.find(operation)).finish) and not any(
            task.get_coro().cr_frame.f_locals['self'].id == operation for task in running_operations())

    async def look(self, operation):
        """The state that the user sees, and if the operation has an end time."""
        return (await self.ask('GET', 'operations/' + operation))['state'], bool((await self.find(operation)).finish)

    async def links(self, operation):
        return await self.ask('GET', 'operations/%s/links' % operation)

    async def restart_the_server(self):
        """What a stop and a start of the server do to the operations: the objects are saved, read again, and go on."""
        for task in running_operations():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        data_svc = BaseService.get_service('data_svc')
        for kind, objects in pickle.loads(pickle.dumps(dict(data_svc.ram))).items():
            data_svc.ram[kind][:] = objects
        resume = asyncio.ensure_future(BaseService.get_service('app_svc').resume_operations())
        await self.clock.pass_time(MINUTE)
        await resume

    async def wait_for_end(self, operation, limit):
        """Seconds until the operation had ended; fails if that takes longer than the limit."""
        for passed in range(0, limit, MINUTE):
            state, has_end = await self.look(operation)
            if has_end:
                assert state in ('finished', 'out_of_time')
                return passed
            await self.clock.pass_time(MINUTE)
        shown = [(link['paw'], link['command'], link['status'], bool(link['finish']))
                 for link in await self.links(operation)]
        pytest.fail('After %d more minutes the operation is still "%s" and has no end time. (agent, command, status, answered): %s'
                    % (limit // MINUTE, (await self.look(operation))[0], shown))


@pytest.fixture
def clock(event_loop, monkeypatch):
    return Clock(event_loop, monkeypatch)


@pytest.fixture
def user(event_loop, api_v2_client, api_cookies, clock, monkeypatch, tmp_path):
    before = dict(BaseWorld._app_configuration)
    agents = BaseWorld.strip_yml('conf/agents.yml')[0]
    BaseWorld.apply_config('agents', {**agents, 'bootstrap_abilities': [], 'deadman_abilities': [], 'deployments': []})
    BaseWorld.set_config('main', 'reports_dir', str(tmp_path / 'reports'))
    BaseWorld.set_config('main', 'exfil_dir', str(tmp_path / 'exfil'))

    async def _prepare():
        data_svc = BaseService.get_service('data_svc')
        for i in range(STEPS):
            ability = Ability(ability_id='a%d' % i, name='step %d' % i, tactic='discovery', description='',
                              executors=[Executor(name='sh', platform='linux', command='run %d' % i, timeout=60)])
            await ability.add_bucket('discovery')
            await data_svc.store(ability)
        objective = '495a9828-cab1-44dd-a0ca-66e58177d8cc'
        await data_svc.store(Objective(id=objective, name='default', goals=[Goal()]))
        await data_svc.store(Adversary(adversary_id='profile', name='profile', description='', objective=objective,
                                       atomic_ordering=['a%d' % i for i in range(STEPS)]))
        await data_svc.store(Source(id='source', name='source', facts=[]))
        await data_svc.store(Obfuscator(name='plain-text', description='', module='app.obfuscators.plain_text'))
        for name, (module, params) in {**PLANNERS, **STUCK}.items():
            await data_svc.store(Planner(planner_id=name, name=name, module=module, params=params, description=name))

    event_loop.run_until_complete(_prepare())
    known = set(asyncio.all_tasks(event_loop))
    watch = event_loop.create_task(BaseService.get_service('app_svc').start_sniffer_untrusted_agents())
    yield User(api_v2_client, api_cookies, clock)

    async def _end():
        tasks = [task for task in asyncio.all_tasks() if task not in known and task is not asyncio.current_task()]
        for task in [watch, *tasks]:
            task.cancel()
        await asyncio.gather(watch, *tasks, return_exceptions=True)
    event_loop.run_until_complete(_end())
    BaseWorld._app_configuration.clear()
    BaseWorld._app_configuration.update(before)


@pytest.fixture
def deploy():
    """Start an agent program; it is known to the server when this returns."""
    async def _deploy(paw='one', **kwargs):
        program = AgentProgram(paw)
        for name, value in kwargs.items():
            setattr(program, name, value)
        await program.call()
        program.task = asyncio.ensure_future(program.work())
        return program
    return _deploy


planners = pytest.mark.parametrize('planner', PLANNERS)


async def make_each_situation(user, planner):
    """Start one operation for each state of an operation and of its open link, with an agent that never answers, and one that
    was started paused. Returns their ids."""
    operations = [await user.start(planner) for _ in SITUATIONS]
    await user.clock.pass_time(10)
    for operation, (state, status, collected) in zip(operations, SITUATIONS):
        stored = await user.find(operation)
        link = stored.chain[0]
        link.status, link.collect = status, dt.datetime.now(dt.timezone.utc) if collected else None
        await user.set_state(operation, state)
    return operations + [await user.start(planner, state='paused')]


async def wait_until_all_ended(user, operations, limit):
    for _ in range(0, limit, MINUTE):
        await user.clock.pass_time(MINUTE)
        if all([await user.has_ended(operation) for operation in operations]):
            return
    names = [*SITUATIONS, 'started paused']
    pytest.fail('Not ended (state of the operation, status of its link, collected): %s' % [
        names[i] for i, operation in enumerate(operations) if not await user.has_ended(operation)])


def routes_that_delete_an_agent(client):
    paths = [route.resource.canonical for resource in client.app.router.resources() for route in resource
             if route.method == 'DELETE' and '/agents/' in route.resource.canonical]
    assert paths
    return paths


async def delete_agent(user, paw, way):
    if way == 'legacy':
        assert await user.ask_legacy('DELETE', 'agents', paw=paw)
    else:
        [path] = routes_that_delete_an_agent(user.client)
        await user.ask('DELETE', path.replace('{paw}', paw).replace('/api/v2/', '', 1))


class TestTheTestItself:
    """The clock, the agent and the watch for silent agents work as in real use."""

    def test_enough_situations_are_found(self):
        assert len(PLANNERS) >= 2 and len(FINISHED) >= 3 and len(UNFINISHED) >= 3 and len(SITUATIONS) >= 48

    @planners
    async def test_operation_whose_answers_arrive_ends(self, user, deploy, planner):
        agent = await deploy()
        operation = await user.start(planner)
        await user.wait_for_end(operation, HOUR)
        assert agent.commands == ['run %d' % i for i in range(STEPS)]

    @planners
    async def test_operation_waits_for_a_slow_answer(self, user, deploy, planner):
        """An answer that is only late is not given up."""
        agent = await deploy(seconds=3 * HOUR)
        operation = await user.start(planner)
        await user.clock.pass_time(2 * HOUR)
        assert await user.look(operation) == ('running', False)
        assert agent.commands == ['run 0']

    @planners
    async def test_agent_that_falls_silent_is_not_awaited(self, user, deploy, planner):
        agent = await deploy(loses=['run 0'])
        operation = await user.start(planner)
        await user.clock.pass_time(2 * MINUTE)
        agent.on = False
        await user.wait_for_end(operation, HOUR)

    @planners
    async def test_stop_ends_an_operation_whose_answers_arrive(self, user, deploy, planner):
        agent = await deploy(seconds=5 * MINUTE)
        operation = await user.start(planner)
        await user.clock.pass_time(MINUTE)
        await user.stop(operation)
        await user.wait_for_end(operation, HOUR)
        assert agent.commands == ['run 0']


class TestStop:
    """Whatever the operation waits for, it ends when the user stops it."""

    @pytest.mark.parametrize('restarted', [False, True])
    @pytest.mark.parametrize('planner', [*PLANNERS, *STUCK])
    async def test_stop_ends_an_operation_in_each_situation(self, user, deploy, planner, restarted):
        await deploy(seconds=NEVER)
        operations = await make_each_situation(user, planner)
        await (user.restart_the_server() if restarted else user.clock.pass_time(10 * MINUTE))
        assert not any([await user.has_ended(operation) for operation in operations])
        ways = itertools.cycle(itertools.product((user.set_state, user.stop_legacy), FINISHED))
        for operation, (stop, state) in zip(operations, ways):
            await stop(operation, state)
        await wait_until_all_ended(user, operations, 5 * MINUTE)

    @planners
    async def test_answer_was_lost(self, user, deploy, planner):
        """The agent goes on calling, but its answer to one command never reached the server."""
        await deploy(loses=['run 0'])
        operation = await user.start(planner)
        await user.clock.pass_time(10 * MINUTE)
        assert await user.look(operation) == ('running', False)
        await user.stop(operation)
        await user.wait_for_end(operation, 4 * HOUR)

    @planners
    async def test_operation_is_paused(self, user, deploy, planner):
        """All answers arrived. The user pauses after the first step, then stops."""
        await deploy()
        operation = await user.start(planner)
        await user.clock.pass_time(10)
        await user.set_state(operation, 'paused')
        await user.clock.pass_time(10 * MINUTE)
        assert all(link['finish'] for link in await user.links(operation))
        await user.stop(operation)
        await user.wait_for_end(operation, 4 * HOUR)

    @planners
    async def test_operation_was_started_paused(self, user, deploy, planner):
        await deploy()
        operation = await user.start(planner, state='paused')
        await user.clock.pass_time(MINUTE)
        await user.stop(operation)
        await user.wait_for_end(operation, 4 * HOUR)

    @planners
    async def test_command_waits_for_approval(self, user, deploy, planner):
        """Manual approval; the user stops instead of approving."""
        agent = await deploy()
        operation = await user.start(planner, autonomous=0)
        await user.clock.pass_time(5 * MINUTE)
        assert [link['status'] for link in await user.links(operation)] == [-1]
        await user.stop(operation)
        await user.wait_for_end(operation, 4 * HOUR)
        assert agent.commands == []

    @planners
    async def test_agent_was_deleted(self, user, deploy, planner):
        agent = await deploy(loses=['run 0'])
        operation = await user.start(planner)
        await user.clock.pass_time(2 * MINUTE)
        agent.on = False
        await user.ask('DELETE', 'agents/one')
        await user.clock.pass_time(MINUTE)
        await user.stop(operation)
        await user.wait_for_end(operation, 4 * HOUR)

    async def test_step_that_a_paused_operation_holds_is_not_added(self, user, deploy):
        await deploy()
        operation = await user.start(state='paused')
        await user.clock.pass_time(MINUTE)
        await user.stop(operation)
        await user.clock.pass_time(10 * MINUTE)
        assert await user.links(operation) == []

    async def test_command_that_nobody_fetched_before_the_stop_is_not_handed_out(self, user, deploy):
        agent = await deploy()
        agent.on = False
        await user.clock.pass_time(31)
        operation = await user.start()
        await user.clock.pass_time(10)
        assert len(await user.links(operation)) == 1
        await user.stop(operation)
        assert (await agent.call())[1] == []
        await user.wait_for_end(operation, 5 * MINUTE)
        [run] = [run for step in (await (await user.find(operation)).steps_report(BaseService.get_service('data_svc')))['steps']
                 for run in step['runs']]
        assert (run['result']['state'], run['result']['reason']) == ('skipped', 'stopped_early')


class TestAddedCommand:
    """A command cannot be added to an operation that was stopped or has ended, and the user hears it at once."""

    async def add(self, user, operation, way, known):
        """Returns True if the command was added."""
        if way == 'create_potential_link':
            body = dict(paw='one', executor=dict(name='sh', platform='linux', command='whoami'))
            return await user.ask('POST', 'operations/%s/potential-links' % operation, json=body, expected=(200, 403)) is not None
        if way == 'apply_potential_link':
            return await user.ask_legacy('PUT', 'link', **known)
        if way == 'add_manual_command':
            return await user.ask_legacy('PUT', 'manual_command', operation=operation, agent='one', executor='sh', command='id')
        pytest.fail('Tell here how a user calls %s().' % way)

    def ways(self):
        """The functions of core that ask the operation if a command can be added."""
        found = [re.findall(r'def (\w+)\(', text[:match.start()])[-1] for path in Path('app').rglob('*.py')
                 for text in [path.read_text()] for match in re.finditer(r'\.get_refusal\(link\)\n        if refusal', text)]
        assert len(found) >= 3
        return found

    async def test_only_an_unfinished_operation_takes_a_command(self, user, deploy):
        await deploy(seconds=NEVER)
        for way, state in itertools.product(self.ways(), [None, *FINISHED]):
            operation = await user.start()
            await user.clock.pass_time(5)
            [known] = await user.links(operation)
            if state:
                (await user.find(operation)).state = state
            added = await asyncio.wait_for(self.add(user, operation, way, known), 10)
            assert (added, len(await user.links(operation))) == ((True, 2) if not state else (False, 1)), (way, state)

    async def test_command_that_waits_for_a_paused_operation_is_refused_at_the_stop(self, user, deploy):
        await deploy()
        operation = await user.start(state='paused')
        await user.clock.pass_time(MINUTE)
        request = asyncio.ensure_future(self.add(user, operation, 'create_potential_link', None))
        await user.clock.pass_time(MINUTE)
        assert not request.done()
        await user.stop(operation)
        await user.clock.pass_time(MINUTE)
        assert await asyncio.wait_for(request, 10) is False
        assert await user.links(operation) == []


class TestDeletedAgent:
    """An agent that is not on the server any more gets no new steps, and it is awaited only as long as any silent agent."""

    @pytest.mark.parametrize('way', ['v2', 'legacy'])
    @pytest.mark.parametrize('planner', PLANNERS)
    async def test_operation_ends_without_the_agent_in_each_situation(self, user, deploy, planner, way):
        agent = await deploy(seconds=NEVER)
        operations = await make_each_situation(user, planner)
        await user.clock.pass_time(MINUTE)
        agent.on = False
        await delete_agent(user, 'one', way)
        before = [len(await user.links(operation)) for operation in operations]
        for operation in operations:  # A paused one goes on only when the user says so.
            await user.set_state(operation, 'running')
        await wait_until_all_ended(user, operations, HOUR)
        assert [len(await user.links(operation)) for operation in operations] == before

    @planners
    async def test_agent_is_deleted_while_it_is_awaited(self, user, deploy, planner):
        agent = await deploy(loses=['run 0'])
        operation = await user.start(planner)
        await user.clock.pass_time(2 * MINUTE)
        agent.on = False
        await user.ask('DELETE', 'agents/one')
        await user.wait_for_end(operation, 4 * HOUR)

    async def test_deleted_agent_is_not_awaited_after_a_restart(self, user, deploy):
        agent = await deploy(loses=['run 0'])
        operation = await user.start()
        await user.clock.pass_time(2 * MINUTE)
        agent.on = False
        await user.ask('DELETE', 'agents/one')
        await user.restart_the_server()
        await user.wait_for_end(operation, 4 * HOUR)

    @planners
    async def test_killed_agent_is_shown_as_dead_and_removed(self, user, deploy, planner):
        """The usual way to get rid of an agent: "Kill agent", then "Remove dead agents" once it is shown as dead."""
        agent = await deploy()
        operation = await user.start(planner)
        for _ in range(20):
            if agent.commands:
                break
            await user.clock.pass_time(2)
        await user.ask('POST', 'agents/kill/one')
        for _ in range(60):
            if (await user.ask('GET', 'agents/one'))['status'] == 'dead':
                break
            await user.clock.pass_time(2)
        agent.on = False
        shown = await user.ask('GET', 'agents/one')
        assert shown['status'] == 'dead' and shown['trusted']
        await user.ask('DELETE', 'agents/one')
        await user.wait_for_end(operation, 4 * HOUR)

    @planners
    async def test_deleted_agent_gets_no_new_steps(self, user, deploy, planner):
        """Every answer has arrived, so nothing is awaited when the agent is deleted."""
        agent = await deploy()
        operation = await user.start(planner)
        await user.clock.pass_time(10)
        await user.set_state(operation, 'paused')
        await user.clock.pass_time(5 * MINUTE)
        agent.on = False
        await user.ask('DELETE', 'agents/one')
        before = await user.links(operation)
        assert before and all(link['finish'] for link in before)
        await user.set_state(operation, 'running')
        await user.clock.pass_time(10 * MINUTE)
        assert len(await user.links(operation)) == len(before)
        await user.wait_for_end(operation, 4 * HOUR)

    @pytest.mark.parametrize('group', ['red', 'moved'])
    async def test_deleted_agent_that_still_runs_goes_on_with_its_steps(self, user, deploy, group):
        """It calls again under the same name, so it is on the server again and the operation gets all its answers, also if the
        user had moved the agent to the group of the operation, which the program does not know."""
        agent = await deploy(seconds=5 * MINUTE)
        await user.ask('PATCH', 'agents/one', json=dict(group=group))
        operation = await user.start(group=group)
        await user.clock.pass_time(2 * MINUTE)
        await user.ask('DELETE', 'agents/one')
        await user.wait_for_end(operation, 4 * HOUR)
        assert agent.commands == ['run %d' % i for i in range(STEPS)]

    @pytest.mark.parametrize('stop', [False, True])
    async def test_new_agent_joins_after_another_one_was_deleted(self, user, deploy, stop):
        """The operation then takes its list of agents anew, and the deleted one is not in it any more."""
        await deploy('first', seconds=5 * MINUTE)
        gone = await deploy('gone', loses=['run 0'])
        operation = await user.start()
        await user.clock.pass_time(2 * MINUTE)
        gone.on = False
        await user.ask('DELETE', 'agents/gone')
        await deploy('new')
        await user.clock.pass_time(10 * MINUTE)
        if stop:
            await user.stop(operation)
        await user.wait_for_end(operation, 4 * HOUR)

    async def test_program_of_the_other_team_with_the_same_name_is_not_the_deleted_agent(self, user, deploy):
        """It goes on calling, but the operation does not wait for it and gives it nothing."""
        agent = await deploy(loses=['run 0'])
        operation = await user.start()
        await user.clock.pass_time(2 * MINUTE)
        agent.on = False
        await user.ask('DELETE', 'agents/one')
        other = await deploy(group='blue')
        await user.wait_for_end(operation, HOUR)
        assert other.commands == [] and other.task and not other.task.done()

    async def test_agent_that_left_the_group_is_still_awaited(self, user, deploy):
        """Also when the operation takes its list of agents anew, because another one joins."""
        agent = await deploy(seconds=HOUR)
        operation = await user.start()
        await user.clock.pass_time(2 * MINUTE)
        await user.ask('PATCH', 'agents/one', json=dict(group='moved'))
        await deploy('new')
        await user.clock.pass_time(HOUR // 2)
        assert await user.look(operation) == ('running', False)
        await user.clock.pass_time(HOUR)
        assert agent.commands[0] == 'run 0' and (await user.links(operation))[0]['status'] == 0
        await user.wait_for_end(operation, 4 * HOUR)

    async def test_other_agents_go_on(self, user, deploy):
        """One of two agents is deleted; the other one still gets all its steps."""
        gone, other = await deploy('gone', loses=['run 0']), await deploy('other')
        operation = await user.start()
        await user.clock.pass_time(2 * MINUTE)
        gone.on = False
        await user.ask('DELETE', 'agents/gone')
        await user.clock.pass_time(4 * HOUR)
        assert other.commands == ['run %d' % i for i in range(STEPS)]
        assert [link['command'] for link in await user.links(operation) if link['paw'] == 'gone'] == ['run 0']


class TestLateAnswer:
    """The answer to a command is stored, whatever happened since the agent got the command."""

    @pytest.mark.parametrize('first_call', ['beacon', 'answer'])
    async def test_answer_of_a_deleted_agent_that_still_runs_is_stored(self, user, deploy, first_call):
        """Deleting does not end the program. It calls every 30 seconds, and its answer comes between two of these calls: the
        first thing that the server hears after the agent was deleted is one or the other."""
        agent = await deploy(seconds=5 * MINUTE)
        operation = await user.start()
        while not agent.commands:
            await user.clock.pass_time(1)
        await user.clock.pass_time(5 * MINUTE - (40 if first_call == 'beacon' else 5))
        assert not any(link['finish'] for link in await user.links(operation))
        await user.ask('DELETE', 'agents/one')
        await user.clock.pass_time(MINUTE)
        first = (await user.links(operation))[0]
        assert first['finish'] and first['status'] == 0 and first['output'] == 'True'

    @pytest.mark.parametrize('event', [*FINISHED, 'restart', 'silence', 'v2', 'legacy'])
    async def test_answer_after_each_event_is_stored(self, user, deploy, event):
        agent = await deploy(seconds=NEVER)
        operation = await user.start()
        await user.clock.pass_time(MINUTE)
        if event in FINISHED:
            await user.set_state(operation, event)
        elif event == 'restart':
            await user.restart_the_server()
        elif event != 'silence':
            await delete_agent(user, 'one', event)
        agent.on = False
        await user.clock.pass_time(HOUR)
        assert await user.has_ended(operation)
        link = (await user.links(operation))[0]
        assert link['collect'] and link['output'] == 'False'
        await agent.answer(SimpleNamespace(id=link['id']))
        link = (await user.links(operation))[0]
        assert link['finish'] and link['status'] == 0 and link['output'] == 'True'

    async def test_new_agent_answers_only_for_itself(self, user, deploy):
        """The answers in the first call of an agent count only for its own commands. Its own
        first commands wait for the next call, as those of any agent that sends answers."""
        await deploy(seconds=NEVER)
        operation = await user.start()
        await user.clock.pass_time(MINUTE)
        [link] = await user.links(operation)
        await AgentProgram('other').answer(SimpleNamespace(id=link['id']))
        [link] = await user.links(operation)
        assert not link['finish'] and link['output'] == 'False'
