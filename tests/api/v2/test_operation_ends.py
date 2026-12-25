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
"""An operation ends when a user stops it, it does not wait for an agent that is gone, and a late answer is stored. It cleans
up after a command only when the command is done.

The tests act as a user and an agent do: requests to the REST API, calls of an agent to the contact service, and the
server's own watch for silent agents, with the settings of conf/agents.yml. Only the clock is made to run faster.

What an operation can wait for is not listed here: the tests take the states of operations and links, the planners of core
and the routes that delete an agent from the code, and put an operation into each combination.
"""
import ast
import asyncio
import datetime as dt
import inspect
import itertools
import json
import pickle
import pkgutil
import re
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

import app.planners
from app.api.v2.schemas.config_schemas import AgentConfigUpdateSchema
from app.objects.c_ability import Ability
from app.objects.c_adversary import Adversary
from app.objects.c_obfuscator import Obfuscator
from app.objects.c_objective import Objective
from app.objects.c_operation import Operation, RESULT_DELAY
from app.objects.c_planner import Planner
from app.objects.c_source import Source
from app.objects.secondclass.c_executor import Executor
from app.objects.secondclass.c_fact import Fact
from app.objects.secondclass.c_goal import Goal
from app.objects.secondclass.c_link import Link
from app.objects.secondclass.c_parser import Parser as ParserEntry
from app.objects.secondclass.c_relationship import Relationship
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld

MINUTE, HOUR = 60, 3600
NEVER = 10000 * HOUR
STEPS = 3
PLANNERS = {module.name: ('app.planners.%s' % module.name, {}) for module in pkgutil.iter_modules(app.planners.__path__)}
PLANNERS['bucket'] = (__name__, {})
STUCK = {'stuck': (__name__, dict(stuck=True))}
BATCH = {'batch': (__name__, dict(batch=True))}
FINISHED = Operation.get_finished_states()
UNFINISHED = [state for state in Operation.get_states() if state not in FINISHED]
SITUATIONS = list(itertools.product(UNFINISHED, Link().states.values(), (False, True)))  # of an operation with an open link


class LogicalPlanner:
    """Runs the tactic with exhaust_bucket() of the planning service, as the planners of the stockpile plugin do. A stuck one
    waits for something of its own after that, and it never comes. With `batch` an agent gets all steps at once."""

    def __init__(self, operation, planning_svc, stuck=False, batch=False, stopping_conditions=()):
        self.operation, self.planning_svc, self.stopping_conditions = operation, planning_svc, stopping_conditions
        self.stopping_condition_met, self.next_bucket, self.stuck, self.batch = False, 'discovery', stuck, batch

    async def execute(self):
        if self.stuck:
            for link in await self.planning_svc.get_links(self.operation):
                await self.operation.apply(link)
            await asyncio.Event().wait()
        await self.planning_svc.execute_planner(self)

    async def discovery(self):
        await self.planning_svc.exhaust_bucket(self, 'discovery', self.operation, batch=self.batch)
        self.next_bucket = None


class Parser:
    """Finds one fact in each output."""

    def __init__(self, parser_info):
        pass

    def parse(self, blob):
        return [Relationship(source=Fact('host.answer', blob))]


class Clock:
    """The time of the event loop and of Caldera. It stands still while something runs, so a slow machine changes nothing: only when
    nothing is ready to run, it moves on to the next moment at which something is. While it is `fast`, that wait takes no time."""

    def __init__(self, loop, monkeypatch):
        self.loop, self.offset, self.fast, clock = loop, 0.0, False, self
        self.start, loop_start, select = dt.datetime.now(dt.timezone.utc), loop.time(), loop._selector.select

        def _select(timeout=None):
            events = select(min(timeout, 0.001) if self.fast and timeout else timeout)
            if timeout and not events:
                self.offset += timeout
            return events

        class Moment(dt.datetime):
            @classmethod
            def now(cls, tz=None):
                return clock.now().astimezone(tz).replace(tzinfo=tz)

        monkeypatch.setattr(loop._selector, 'select', _select)
        monkeypatch.setattr(loop, 'time', lambda: loop_start + self.offset)
        for name, module in list(sys.modules.items()):
            if name.startswith('app.') and getattr(module, 'datetime', None) is dt.datetime:
                monkeypatch.setattr(module, 'datetime', Moment)

    def now(self):
        return self.start + dt.timedelta(seconds=self.offset)

    async def pass_time(self, seconds):
        self.fast = True
        try:
            await asyncio.sleep(seconds)
        finally:
            self.fast = False


class AgentProgram:
    """Calls every 30 seconds, also while it runs a command, and sends each answer once, as sandcat does. Of several commands it
    starts one after the other, with the pause that the server asks for. It keeps its name when the server does not know it any more,
    and keeps the commands that it has to run when it is told to end (deadman)."""

    def __init__(self, paw):
        self.paw, self.commands, self.loses, self.seconds, self.on = paw, [], (), 1, True
        self.pause, self.waiting = 30, None  # a list in `waiting` keeps each answer for the next call, as some programs do
        self.group, self.done = 'red', []  # `done` has, for each command that is done, the commands that were started before that
        self.kept = []

    async def call(self, **kwargs):
        return await BaseService.get_service('contact_svc').handle_heartbeat(
            paw=self.paw, platform='linux', executors=['sh'], group=self.group, host='host-%s' % self.paw, username='user',
            privilege='User', contact='HTTP', server='http://127.0.0.1:8888', deadman_enabled=True, **kwargs)

    async def answer(self, instruction):
        await self.call(results=[dict(id=instruction.id, output=BaseWorld.encode_string('done'), stderr='', exit_code='0',
                                      pid=1, status=0)])

    async def work(self):
        while self.on:
            while self.waiting:
                await self.answer(self.waiting.pop())
            for instruction in (await self.call())[1]:
                command = BaseWorld.decode_bytes(instruction.command)
                if instruction.deadman:
                    self.kept.append(command)
                    continue
                self.commands.append(command)
                asyncio.ensure_future(self.run(command, instruction, self.seconds))
                await asyncio.sleep(instruction.sleep)
            await asyncio.sleep(self.pause)

    async def run(self, command, instruction, seconds):
        await asyncio.sleep(seconds)
        self.done.append((command, list(self.commands)))
        if command not in self.loses and self.on:
            if self.waiting is None:
                await self.answer(instruction)
            else:
                self.waiting.append(instruction)


def running_operations():
    return [task for task in asyncio.all_tasks() if getattr(task.get_coro(), '__qualname__', '') == 'Operation.run']


def running_planners():
    return [task for task in asyncio.all_tasks() if getattr(task.get_coro(), '__qualname__', '') == 'LogicalPlanner.execute']


def methods_that_wait():
    """The methods of an operation that wait in a loop, taken from its code."""
    return {method.name for method in ast.walk(ast.parse(inspect.getsource(Operation))) if isinstance(method, ast.AsyncFunctionDef)
            for loop in ast.walk(method) if isinstance(loop, ast.While) and any(isinstance(part, ast.Await) for part in ast.walk(loop))}


def places_of(operation):
    """Where each task is that is at work for the operation: the innermost method of the operation or of its planner."""
    places = []
    for task in asyncio.all_tasks():
        part, place = task.get_coro(), None
        while part is not None:
            frame = getattr(part, 'cr_frame', None)
            owner = frame.f_locals.get('self') if frame else None
            if operation in (owner, getattr(owner, 'operation', None)):
                place = frame.f_code.co_name
            part = getattr(part, 'cr_await', None)
        if place:
            places.append(place)
    return places


class User:
    """A signed-in user with a browser."""

    def __init__(self, client, cookies, clock):
        self.client, self.cookies, self.clock, self.watch = client, cookies, clock, None
        client.session.headers['Connection'] = 'close'  # the client does not see that hours pass, and would use one that the server ends

    def start_the_watch(self):
        """The server's own watch for silent agents, which begins anew with each start of the server."""
        if self.watch:
            self.watch.cancel()
        self.watch = self.clock.loop.create_task(BaseService.get_service('app_svc').start_sniffer_untrusted_agents())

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
        """It has an end time, and nothing of it runs any more, its planner neither."""
        running = [task.get_coro().cr_frame.f_locals['self'] for task in running_operations()]
        running += [task.get_coro().cr_frame.f_locals['self'].operation for task in running_planners()]
        return bool((await self.find(operation)).finish) and operation not in [found.id for found in running]

    async def look(self, operation):
        """The state that the user sees, and if the operation had an end time just before."""
        has_end = bool((await self.find(operation)).finish)
        return (await self.ask('GET', 'operations/' + operation))['state'], has_end

    async def links(self, operation):
        return await self.ask('GET', 'operations/%s/links' % operation)

    async def restart_the_server(self, off=0):
        """What a stop and a start of the server do to the operations: the objects are saved, read again, and go on. There is no
        server for `off` seconds."""
        for task in running_operations():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self.clock.offset += off
        self.start_the_watch()
        data_svc = BaseService.get_service('data_svc')
        for kind, objects in pickle.loads(pickle.dumps(dict(data_svc.ram))).items():
            data_svc.ram[kind][:] = objects
        resume = asyncio.ensure_future(BaseService.get_service('app_svc').resume_operations())
        await self.clock.pass_time(MINUTE)
        await resume

    async def wait_until(self, condition, limit=HOUR):
        """Goes on within a second after it is true."""
        for _ in range(limit):
            if condition():
                return
            await self.clock.pass_time(1)
        pytest.fail('It did not come true within %d minutes.' % (limit // MINUTE))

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
        for name, (module, params) in {**PLANNERS, **STUCK, **BATCH}.items():
            await data_svc.store(Planner(planner_id=name, name=name, module=module, params=params, description=name))

    event_loop.run_until_complete(_prepare())
    known = set(asyncio.all_tasks(event_loop))
    user = User(api_v2_client, api_cookies, clock)
    user.start_the_watch()
    yield user

    async def _end():
        tasks = [task for task in asyncio.all_tasks() if task not in known and task is not asyncio.current_task()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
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


@pytest.fixture
def events(user):
    """All events of operations that the server sends, as pairs of the kind and the id of the operation."""
    def _listen(topic, op=None, **_):
        if topic.startswith(Operation.EVENT_EXCHANGE + '/'):
            sent.append((topic.split('/')[1], op))

    sent, listeners = [], BaseService.get_service('event_svc').global_listeners
    listeners.append(_listen)
    yield sent
    listeners.remove(_listen)


async def change_steps(**kwargs):
    """Give the command of each step these values; a text gets the number of the step."""
    for ability in await BaseService.get_service('data_svc').locate('abilities'):
        for executor in ability.executors:
            for name, value in kwargs.items():
                setattr(executor, name, [text % ability.ability_id for text in value] if name == 'cleanup' else value)


planners = pytest.mark.parametrize('planner', PLANNERS)


async def make_each_situation(user, planner):
    """Start one operation for each state of an operation and of its open link, with an agent that never answers, and one that
    was started paused. Returns their ids."""
    operations = [await user.start(planner) for _ in SITUATIONS]
    await user.clock.pass_time(10)
    for operation, (state, status, collected) in zip(operations, SITUATIONS):
        stored = await user.find(operation)
        link = stored.chain[0]
        link.status, link.collect = status, user.clock.now() if collected else None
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

    async def test_the_clock_stands_still_while_something_runs(self, clock):
        """Neither the event loop nor Caldera sees how long the work of the machine takes. What is waited for counts whole."""
        def read():
            return clock.loop.time(), sys.modules[Operation.__module__].datetime.now(dt.timezone.utc)

        before = read()
        time.sleep(0.05)
        assert read() == before
        await clock.pass_time(HOUR)
        passed = [(after - start) for after, start in zip(read(), before)]
        assert abs(passed[0] - HOUR) < 1  # rounded: the time of the loop counts from the start of the machine
        assert passed[1] == dt.timedelta(seconds=clock.offset)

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
        stored, data_svc = await user.find(operation), BaseService.get_service('data_svc')
        [run] = [run for step in (await stored.steps_report(data_svc))['steps'] for run in step['runs']]
        assert (run['result']['state'], run['result']['reason']) == ('skipped', 'stopped_early')
        for skipped in (await stored.get_skipped_abilities_by_agent(data_svc), await stored.get_skipped_steps_by_agent(data_svc)):
            [entry] = [entry for entry in skipped[0]['one'] if entry['ability_id'] == 'a0']
            assert entry['reason_id'] == stored.Reason.LINK_IGNORED.value and 'stopped' in entry['reason']


class TestRunningCommand:
    """An operation that ends gives a command that is still running the time to end: only then it cleans up after it, and what it
    saves at the end has the answer. This does not depend on what ends the operation."""

    LONGEST = 3 * MINUTE  # what a command may take
    LATEST = 45  # seconds after its timeout and the longest pause of the agent at which an answer still counts
    PAUSED = 4 * MINUTE  # longer than the wait for a command with the usual timeout, shorter than a request may take
    WAYS = [*itertools.product(('set_state', 'stop_legacy'), FINISHED), ('time_is_up', None)]

    async def end(self, user, operation, way, state):
        if way == 'time_is_up':
            (await user.find(operation)).objective.limits = dict(max_minutes=1)
        else:
            await getattr(user, way)(operation, state)

    async def add(self, user, operation, command='added', jitter=0, **kwargs):
        return await user.ask('POST', 'operations/%s/potential-links' % operation, json=dict(
            paw='one', jitter=jitter, executor=dict(name='sh', platform='linux', command=command, cleanup=['undo ' + command], **kwargs)))

    async def wait_for_the_last_step(self, user, agent):
        """It runs for 5 more seconds after this, and the next call of the agent comes 10 seconds later."""
        while len(agent.commands) < STEPS:
            await user.clock.pass_time(1)
        await user.clock.pass_time(14)

    def saved_log(self, operation, folder):
        [path] = folder.rglob('operation_%s.json' % operation)
        return {BaseWorld.decode_bytes(BaseWorld.encode_string(entry['command'])): entry for entry in json.loads(path.read_text())}

    @pytest.mark.parametrize('way, state', WAYS)
    @pytest.mark.parametrize('planner', [*PLANNERS, *STUCK, *BATCH])
    async def test_clean_up_waits_for_the_command(self, user, deploy, planner, way, state):
        await change_steps(cleanup=['undo %s'], timeout=self.LONGEST)
        agents = [await deploy('one', seconds=2 * MINUTE), await deploy('two', seconds=self.LONGEST)]
        operation = await user.start(planner)
        await user.clock.pass_time(MINUTE)
        assert any(agent.commands for agent in agents) and not any(agent.done for agent in agents)
        await self.end(user, operation, way, state)
        await user.clock.pass_time(15 * MINUTE)
        assert await user.has_ended(operation)
        for agent in agents:
            steps = [command for command in agent.commands if command.startswith('run')]
            before = dict(agent.done)
            assert not [command for step in steps for command in before[step] if command.startswith('undo')]
            if (way, state) != ('stop_legacy', 'finished'):  # it sets the end time at once, and then nothing is handed out
                assert sorted(agent.commands[len(steps):]) == ['undo a%s' % step[-1] for step in sorted(steps)]

    @pytest.mark.parametrize('way, state', WAYS)
    @planners
    async def test_what_is_saved_at_the_end_has_the_answer(self, user, deploy, planner, way, state, tmp_path):
        await change_steps(timeout=self.LONGEST, parsers=[ParserEntry(module=__name__, parserconfigs=[])])
        await deploy(seconds=2 * MINUTE)
        operation = await user.start(planner)
        await user.clock.pass_time(MINUTE)
        await self.end(user, operation, way, state)
        await user.clock.pass_time(15 * MINUTE)
        assert await user.has_ended(operation)
        entry = self.saved_log(operation, tmp_path)['run 0']
        assert entry['status'] == 0 and entry['finished_timestamp']
        [source] = await BaseService.get_service('data_svc').locate('sources', dict(id=(await user.find(operation)).saved_source_id))
        assert [fact.trait for fact in source.facts] == ['host.answer']

    @pytest.mark.parametrize('restarted', [False, True])
    @planners
    async def test_lost_answer_does_not_keep_the_clean_up_waiting(self, user, deploy, planner, restarted):
        """The agent goes on calling. It gets the clean-up when the command can not run any more."""
        await change_steps(cleanup=['undo %s'], timeout=self.LONGEST)
        agent = await deploy(loses=['run 0'])
        operation = await user.start(planner)
        await user.clock.pass_time(MINUTE)
        await user.stop(operation)
        if restarted:
            await user.restart_the_server()
        await user.clock.pass_time(self.LONGEST - 2 * MINUTE)
        assert agent.commands == ['run 0']
        await user.wait_for_end(operation, 10 * MINUTE)
        assert agent.commands == ['run 0', 'undo a0']

    @pytest.mark.parametrize('way, state', [way for way in WAYS if way != ('stop_legacy', 'finished')])  # this one hands nothing out
    @planners
    async def test_lost_answer_is_awaited_only_once(self, user, deploy, planner, way, state):
        """The operation gives the command up, cleans up, and ends when the clean-up is answered."""
        await change_steps(cleanup=['undo %s'])
        agent = await deploy(loses=['run 0'])
        operation = await user.start(planner)
        await user.wait_until(lambda: agent.commands)
        await self.end(user, operation, way, state)
        await user.wait_until(lambda: 'undo a0' in agent.commands)
        await user.wait_for_end(operation, 2 * MINUTE)
        assert (await user.look(operation))[0] == 'finished'
        [run] = [run for step in (await user.ask('GET', 'operations/%s/steps' % operation))['steps'] for run in step['runs']]
        assert run['result']['state'] == 'no_answer'

    async def test_lost_answer_of_long_ago_is_not_awaited_at_the_stop(self, user, deploy):
        await deploy(loses=['run 0'])
        operation = await user.start()
        await user.clock.pass_time(10 * MINUTE)
        await user.stop(operation)
        assert await user.wait_for_end(operation, 4 * HOUR) <= MINUTE

    async def test_pauses_between_the_commands_count(self, user, deploy, tmp_path):
        """An agent that gets several commands at once starts the last one long after it got it."""
        await change_steps(timeout=45)
        agent = await deploy(seconds=40)
        operation = await user.start('batch', jitter='100/101')
        await user.clock.pass_time(MINUTE)
        await user.stop(operation)
        await user.clock.pass_time(20 * MINUTE)
        steps = ['run %d' % i for i in range(STEPS)]
        assert agent.commands == steps
        assert [self.saved_log(operation, tmp_path)[step]['status'] for step in steps] == [0] * STEPS

    async def test_time_between_two_calls_counts(self, user, deploy, tmp_path):
        """The agent calls rarely, and it sends an answer only with its next call."""
        await deploy(pause=5 * MINUTE - 10, waiting=[])
        await user.ask('PATCH', 'agents/one', json=dict(sleep_min=4 * MINUTE, sleep_max=5 * MINUTE))
        operation = await user.start()
        while not (await user.links(operation) and (await user.links(operation))[0]['collect']):
            await user.clock.pass_time(10)
        await user.stop(operation)
        await user.wait_for_end(operation, 10 * MINUTE)
        assert self.saved_log(operation, tmp_path)['run 0']['status'] == 0

    @pytest.mark.parametrize('timeout', [MINUTE, 3 * HOUR])
    async def test_answer_that_comes_just_after_the_timeout_counts(self, user, deploy, tmp_path, timeout):
        """The command takes its whole timeout, and the answer comes after the longest time between two calls."""
        await change_steps(timeout=timeout)
        agent = await deploy(seconds=NEVER)
        operation = await user.start()
        await user.wait_until(lambda: agent.commands)
        [link] = (await user.find(operation)).chain
        [known] = await BaseService.get_service('data_svc').locate('agents', dict(paw='one'))
        await user.stop(operation)
        await user.clock.pass_time(timeout + known.sleep_max + self.LATEST)
        await agent.answer(SimpleNamespace(id=link.id))
        await user.wait_for_end(operation, 10 * MINUTE)
        assert self.saved_log(operation, tmp_path)['run 0']['status'] == 0

    @planners
    async def test_agent_that_falls_silent_after_the_stop_is_not_awaited(self, user, deploy, planner):
        await change_steps(cleanup=['undo %s'], timeout=2 * HOUR)
        agent = await deploy(seconds=NEVER)
        operation = await user.start(planner)
        await user.clock.pass_time(MINUTE)
        await user.stop(operation)
        await user.clock.pass_time(MINUTE)
        agent.on = False
        await user.wait_for_end(operation, 10 * MINUTE)

    @pytest.mark.parametrize('api', ['v2', 'legacy'])
    @planners
    async def test_running_command_that_is_discarded_is_not_awaited(self, user, deploy, planner, api):
        """This is how a user ends the wait for a command with a long timeout. The agent gets its clean-up then."""
        await change_steps(cleanup=['undo %s'], timeout=2 * HOUR)
        agent = await deploy(seconds=NEVER)
        operation = await user.start(planner)
        await user.clock.pass_time(MINUTE)
        await user.stop(operation)
        await user.clock.pass_time(10 * MINUTE)
        [link] = await user.links(operation)
        assert await user.look(operation) == ('cleanup', False) and agent.commands == ['run 0']
        agent.seconds, discard = 1, Link().states['DISCARD']
        if api == 'v2':
            await user.ask('PATCH', 'operations/%s/links/%s' % (operation, link['id']), json=dict(status=discard))
        else:
            assert await user.ask_legacy('PUT', 'chain', link_id=link['id'], status=discard)
        assert await user.wait_for_end(operation, 10 * MINUTE) <= MINUTE
        assert (await user.look(operation))[0] == 'finished' and agent.commands == ['run 0', 'undo a0']

    @pytest.mark.parametrize('timeout', [MINUTE // 2, 2 * HOUR])
    async def test_clean_up_without_an_answer_is_not_awaited_twice(self, user, deploy, timeout):
        """The server stops and starts while the agent cleans up. The clean-up has its own time limit, and a command with a shorter
        one keeps that."""
        await change_steps(cleanup=['undo %s'], timeout=timeout)
        agent = await deploy(loses=['undo a0'])
        operation = await user.start()
        await user.wait_until(lambda: agent.done)
        await user.stop(operation)
        await user.wait_until(lambda: 'undo a0' in agent.commands)
        began = user.clock.loop.time()
        await user.restart_the_server()
        stored = await user.find(operation)
        longest = min(timeout + RESULT_DELAY, stored.base_timeout + stored.link_timeout)
        await user.wait_until(lambda: stored.finish)
        assert longest <= user.clock.loop.time() - began <= longest + MINUTE

    async def test_command_that_a_stop_discards_is_not_awaited(self, user, deploy):
        """The operation ended by itself and waits for an added command, but the agent calls rarely. Then the user stops it."""
        agent = await deploy(seconds=20)
        await user.ask('PATCH', 'agents/one', json=dict(sleep_min=HOUR // 2, sleep_max=HOUR // 2))
        operation = await user.start()
        await user.wait_until(lambda: len(agent.commands) == STEPS - 1)
        agent.pause = HOUR // 2
        await self.wait_for_the_last_step(user, agent)
        await self.add(user, operation)
        await user.clock.pass_time(2 * MINUTE)
        assert await user.look(operation) == ('running', False)
        await user.stop(operation)
        assert await user.wait_for_end(operation, HOUR) <= MINUTE
        assert 'added' not in agent.commands

    @pytest.mark.parametrize('way', ['added', 'approved', 'added while paused'])
    async def test_command_given_during_the_wait_gets_its_whole_time(self, user, deploy, way):
        """The operation ended by itself and waits for a long command. Just before that one ends, the user adds another command,
        approves one that was added long before, or lets a paused operation go on that did not take the command until then. The
        agent gets it, and its clean-up only after its end."""
        await change_steps(cleanup=['undo %s'])
        agent = await deploy(seconds=20)
        operation = await user.start()
        await self.wait_for_the_last_step(user, agent)
        agent.seconds = HOUR + 20
        await self.add(user, operation, 'long', timeout=2 * HOUR)
        await user.wait_until(lambda: 'long' in agent.commands)
        agent.seconds, stored = 20, await user.find(operation)
        if way == 'approved':
            stored.autonomous = 0
            added = await self.add(user, operation)
            stored.autonomous = 1
        if way == 'added while paused':
            await user.clock.pass_time(HOUR - self.PAUSED - 5)
            await user.set_state(operation, 'paused')
            request = asyncio.ensure_future(self.add(user, operation))
            await user.clock.pass_time(self.PAUSED + 10)
            assert len(stored.chain) == STEPS + 1 and not request.done()
            await user.set_state(operation, 'running')
            await user.wait_until(request.done)
        else:
            await user.clock.pass_time(HOUR + 15)
        assert 'long' not in dict(agent.done) and not stored.finish
        if way == 'approved':
            assert added['status'] == Link().states['PAUSE']
            await user.ask('PATCH', 'operations/%s/links/%s' % (operation, added['id']), json=dict(status=Link().states['EXECUTE']))
        elif way == 'added':
            await self.add(user, operation)
        assert 'added' not in agent.commands
        await user.wait_for_end(operation, 10 * MINUTE)
        done = dict(agent.done)
        assert not [command for command in done['added'] if command.startswith('undo')]
        assert 'undo added' in done and 'undo long' in done

    async def test_time_without_a_server_does_not_count_for_a_command_that_nobody_fetched(self, user, deploy):
        """The goal is reached and the operation waits for an added command, but the server stops before the agent gets it."""
        await change_steps(cleanup=['undo %s'], parsers=[ParserEntry(module=__name__, parserconfigs=[])])
        [objective] = await BaseService.get_service('data_svc').locate('objectives')
        objective.goals = [Goal(target='host.answer', value='done', count=1)]
        agent = await deploy(seconds=20)
        operation = await user.start()
        await user.wait_until(lambda: agent.commands)
        await user.clock.pass_time(17)
        await self.add(user, operation)
        await user.clock.pass_time(5)
        agent.on = False

        async def _call_again_once_the_operation_goes_on():
            for goes_on in (False, True):
                while bool(running_operations()) != goes_on:
                    await asyncio.sleep(1)
            await asyncio.sleep(10)
            assert 'added' not in agent.commands
            agent.on = True
            await agent.work()

        agent.task = asyncio.ensure_future(_call_again_once_the_operation_goes_on())
        await user.restart_the_server(off=2 * HOUR)
        await user.wait_for_end(operation, 10 * MINUTE)
        assert 'undo added' not in dict(agent.done)['added'] and 'undo added' in agent.commands

    @pytest.mark.parametrize('number', [10 ** 12, 10 ** 400], ids=lambda number: '%d digits' % len(str(number)))
    async def test_any_number_of_seconds_can_be_awaited(self, user, deploy, number):
        """Each number that the server accepts as a timeout or as a pause. The answer arrives, so the operation ends."""
        await change_steps(timeout=number)
        agent = await deploy(seconds=2 * MINUTE)
        operation = await user.start()
        await user.wait_until(lambda: agent.commands)
        await self.add(user, operation, jitter=number)
        await user.wait_until(lambda: 'added' in agent.commands)
        assert not agent.done
        await user.stop(operation)
        await user.wait_for_end(operation, 10 * MINUTE)

    @pytest.mark.parametrize('stop', [False, True])
    @planners
    async def test_command_added_just_before_the_end(self, user, deploy, planner, stop):
        """The operation ends by itself. The agent has not got the added command yet: it gets it, and its clean-up after that, unless
        the user stops the operation before."""
        await change_steps(cleanup=['undo %s'], timeout=self.LONGEST)
        agent = await deploy(seconds=20)
        operation = await user.start(planner)
        await self.wait_for_the_last_step(user, agent)
        await self.add(user, operation)
        await user.clock.pass_time(11)
        assert len(agent.done) == STEPS and 'added' not in agent.commands and await user.look(operation) == ('running', False)
        if stop:
            await user.stop(operation)
        await user.wait_for_end(operation, 10 * MINUTE)
        assert agent.commands.count('added') == (not stop)
        assert stop or 'undo added' not in dict(agent.done)['added']
        assert sorted(agent.commands[STEPS + (not stop):]) == ['undo a%d' % i for i in range(STEPS)] + ['undo added'] * (not stop)

    async def test_added_command_that_is_approved_during_the_clean_up_is_handed_out(self, user, deploy):
        """The operation ended by itself, nobody stopped it."""
        await change_steps(cleanup=['undo %s'])
        agent = await deploy(seconds=20)
        operation = await user.start()
        await self.wait_for_the_last_step(user, agent)
        (await user.find(operation)).autonomous = 0
        added = await self.add(user, operation)
        while (await user.look(operation))[0] != 'cleanup':
            await user.clock.pass_time(1)
        assert added['status'] == -1 and not (await user.find(operation)).finish
        await user.ask('PATCH', 'operations/%s/links/%s' % (operation, added['id']), json=dict(status=-3))
        await user.clock.pass_time(MINUTE)
        assert 'added' in agent.commands


class TestEndState:
    """The state in which an operation ends tells if its clean-up ended, whatever became of its other commands."""

    @pytest.mark.parametrize('lost, expected', [((), 'finished'), (('undo a0',), 'out_of_time')])
    async def test_end_state_is_about_the_clean_up(self, user, deploy, lost, expected):
        """The command of the step gets no answer. When the clean-up begins it has any status that a command can have, and an
        agent got it or not."""
        await change_steps(cleanup=['undo %s'])
        agent = await deploy(loses=['run 0', *lost])
        situations = list(itertools.product(Link().states, (False, True)))
        operations = {situation: await user.find(await user.start()) for situation in situations}
        await user.wait_until(lambda: len(agent.commands) == len(situations) >= 16)
        for operation in operations.values():
            await user.stop(operation.id)

        def _all_clean_up():
            for (status, collected), operation in operations.items():
                if operation.id not in begun and any(link.cleanup for link in operation.chain):
                    begun.add(operation.id)
                    operation.chain[0].status = Link().states[status]
                    operation.chain[0].collect = user.clock.now() if collected else None
            return len(begun) == len(situations)

        begun = set()
        await user.wait_until(_all_clean_up)
        await user.wait_until(lambda: all(operation.finish for operation in operations.values()))
        assert {situation: operation.state for situation, operation in operations.items()} == dict.fromkeys(situations, expected)


class TestDeletedOperation:
    """What a user deletes is gone: an operation that still waits for something when it is deleted waits no longer and saves nothing
    later. This does not depend on how it was ended or deleted, nor on what it waits for."""

    WAITS = ['command', 'clean-up']

    def routes(self, client):
        """The ways to delete an operation: each route of the API for it, and the older API."""
        paths = [route.resource.canonical for resource in client.app.router.resources() for route in resource
                 if route.method == 'DELETE' and re.fullmatch(r'.*/operations/{\w+}', route.resource.canonical)]
        assert paths
        return [*paths, 'legacy']

    async def delete(self, user, operation, route):
        if route == 'legacy':
            assert await user.ask_legacy('DELETE', 'operations', id=operation)
        else:
            await user.ask('DELETE', re.sub(r'{\w+}', operation, route).replace('/api/v2/', '', 1))
        assert not await BaseService.get_service('data_svc').locate('operations', dict(id=operation))

    def kept(self, folder):
        """Everything that is stored, in memory and on disk."""
        ram = {kind: {found.unique for found in objects} for kind, objects in BaseService.get_service('data_svc').ram.items()}
        return ram, {path for place in (folder, Path('data/sources')) for path in place.rglob('*') if path.is_file()}

    @pytest.mark.parametrize('waits_for', WAITS)
    @pytest.mark.parametrize('way, state', [*TestRunningCommand.WAYS, ('silence', None)])
    async def test_deleted_operation_saves_nothing(self, user, deploy, way, state, waits_for, tmp_path, events):
        """It does not say either that it is completed."""
        await change_steps(cleanup=['undo %s'], parsers=[ParserEntry(module=__name__, parserconfigs=[])])
        for route in self.routes(user.client):
            agent = await deploy(seconds=20 if waits_for == 'clean-up' else NEVER)
            operation = await user.start()
            stored = await user.find(operation)
            await user.wait_until(lambda agent=agent: agent.commands)
            if waits_for == 'clean-up':
                agent.loses = ['undo a%d' % i for i in range(STEPS)]
            if way != 'silence':
                await TestRunningCommand().end(user, operation, way, state)
            if waits_for == 'clean-up':
                await user.wait_until(lambda stored=stored: any(link.cleanup for link in stored.chain))
            agent.on = way != 'silence'
            await user.clock.pass_time(10)
            assert running_operations()
            await self.delete(user, operation, route)
            before = self.kept(tmp_path)
            await user.clock.pass_time(MINUTE)
            assert not running_operations(), route  # it waits for nothing any more
            await user.clock.pass_time(HOUR)
            assert self.kept(tmp_path) == before and (Operation.EVENT_QUEUE_COMPLETED, operation) not in events, route
            agent.on = False
            await user.ask('DELETE', 'agents/one')

    @pytest.mark.parametrize('restarted', [False, True])
    @pytest.mark.parametrize('planner', [*PLANNERS, *STUCK])
    async def test_nothing_runs_for_a_deleted_operation_in_each_situation(self, user, deploy, planner, restarted):
        """Nobody stopped it, and its agent goes on calling."""
        await deploy(seconds=NEVER)
        operations = await make_each_situation(user, planner)
        await (user.restart_the_server() if restarted else user.clock.pass_time(10 * MINUTE))
        assert len(running_operations()) == len(operations)
        for operation, route in zip(operations, itertools.cycle(self.routes(user.client))):
            await self.delete(user, operation, route)
        await user.clock.pass_time(MINUTE)
        assert not running_operations() and not running_planners()

    async def test_deleted_operation_waits_in_no_method(self, user, deploy):
        """The methods of an operation that wait in a loop are found in its code. If this test does not know how an operation gets
        into one of them, add it here. A request that waits for a paused operation is answered too. The same holds for operations
        that go on after a start of the server."""
        await change_steps(cleanup=['undo %s'], timeout=2 * HOUR)
        for paw, loses in dict(silent=['run 0'], good=(), cleans=['undo a%d' % i for i in range(STEPS)]).items():
            await deploy(paw, group=paw, loses=loses)
        for route, restarted in itertools.product(self.routes(user.client), (False, True)):
            resumed = await user.start(group='silent')
            await user.clock.pass_time(MINUTE)
            await user.restart_the_server()
            operations = [await user.find(operation) for operation in (
                resumed, await user.start(group='silent'), await user.start(group='silent'), await user.start(group='cleans'),
                await user.start(group='good', auto_close=False), await user.start(group='good', state='paused'))]
            _, _, stopped, cleans, _, paused = operations
            await user.wait_until(lambda stopped=stopped, cleans=cleans: any(link.collect for link in stopped.chain) and
                                  any(link.finish for link in cleans.chain))
            for operation in (stopped, cleans):
                await user.stop(operation.id)
            request = asyncio.ensure_future(user.client.post(
                '/api/v2/operations/%s/potential-links' % paused.id, cookies=user.cookies,
                json=dict(paw='good', executor=dict(name='sh', platform='linux', command='added'))))
            places = []
            while len(places) < 4 * MINUTE and not methods_that_wait() <= set(itertools.chain(*places[-1:])):
                await user.clock.pass_time(1)
                places.append([place for operation in operations for place in places_of(operation)])
            assert len(methods_that_wait()) >= 7 and methods_that_wait() <= set(places[-1])
            assert not request.done()
            if restarted:
                request.cancel()
                await user.restart_the_server()
                operations = [await user.find(operation.id) for operation in operations]
            assert all(map(places_of, operations))
            given = [len(operation.chain) for operation in operations]
            for operation in operations:
                await self.delete(user, operation.id, route)
            await user.clock.pass_time(MINUTE)
            assert [places_of(operation) for operation in operations] == [[]] * len(operations), (route, restarted)
            assert [len(operation.chain) for operation in operations] == given  # no clean-up is planned any more
            if not restarted:
                assert request.result().status == 403 and 'deleted' in (await request.result().json())['error'], route

    async def test_operation_that_is_not_deleted_saves_its_source_and_its_log(self, user, deploy, tmp_path, events):
        """What the test above looks for is there otherwise."""
        await deploy()
        operation, before = await user.start(), self.kept(tmp_path)
        await user.wait_for_end(operation, HOUR)
        after = self.kept(tmp_path)
        assert events.count((Operation.EVENT_QUEUE_COMPLETED, operation)) == 1
        assert len(after[0]['sources'] - before[0]['sources']) == 1
        assert {path.parent.name for path in after[1] - before[1]} >= {'sources', 'event_logs'}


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

    def ways(self, question=r'\.get_refusal\(link\)\n        if refusal', at_least=3):
        """The functions of core that ask the operation if a command can be added."""
        found = [re.findall(r'def (\w+)\(', text[:match.start()])[-1] for path in Path('app').rglob('*.py')
                 for text in [path.read_text()] for match in re.finditer(question, text)]
        assert len(found) >= at_least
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

    async def test_refusal_names_the_agent_that_was_deleted(self, user, deploy):
        """In every way that waits for a paused operation. Another agent keeps the operation open."""
        requests = dict(
            create_potential_link=lambda operation, _: ('POST', '/api/v2/operations/%s/potential-links' % operation, dict(
                paw='one', executor=dict(name='sh', platform='linux', command='whoami'))),
            apply_potential_link=lambda _, known: ('PUT', '/api/rest', dict(known, index='link')))
        await deploy('two', seconds=NEVER)
        for way in self.ways(r'await operation\.apply\(link\)', at_least=2):
            agent = await deploy(seconds=NEVER)
            operation = await user.start()
            await user.clock.pass_time(5)
            before = await user.links(operation)
            [known] = [link for link in before if link['paw'] == 'one']
            await user.set_state(operation, 'paused')
            method, path, body = requests[way](operation, known)
            request = asyncio.ensure_future(user.client.request(method, path, cookies=user.cookies, json=body))
            await user.clock.pass_time(MINUTE)
            assert not request.done(), way
            agent.on = False
            await user.ask('DELETE', 'agents/one')
            await user.set_state(operation, 'running')
            await user.clock.pass_time(MINUTE)
            response = await asyncio.wait_for(request, 10)
            assert response.status in (400, 403) and 'agent one was deleted' in (await response.text()).lower(), way
            assert len(await user.links(operation)) == len(before), way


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


class TestCleanupOfADeletedAgent:
    """Only an operation cleans up, and only with its agents. An agent that was deleted cleans up nothing that it did before, whenever
    it calls again. The commands of the settings for new agents do not depend on an operation: it gets them like any new agent."""

    @staticmethod
    async def set_abilities_of_new_agents():
        """Give each list of abilities in the settings of agents one ability. -> The commands"""
        names = [name for name in AgentConfigUpdateSchema().fields if name.endswith('_abilities')]
        assert {'bootstrap_abilities', 'deadman_abilities'} <= set(names)
        for name in names:
            await BaseService.get_service('data_svc').store(Ability(
                ability_id=name, name=name, tactic='other', description='', executors=[Executor(name='sh', platform='linux', command=name)]))
            BaseWorld.set_config('agents', name, [name])
        return names

    @pytest.mark.parametrize('way', ['v2', 'legacy'])
    @pytest.mark.parametrize('back', ['at once', 'in another group', 'after a restart', 'after the end', 'never'])
    @pytest.mark.parametrize('moment', ['before its first command', 'while a command runs', 'after its answers', 'with its cleanup planned'])
    async def test_deleted_agent_cleans_up_only_what_it_did_after_that(self, user, deploy, moment, back, way):
        await change_steps(cleanup=['undo %s'])
        of_new_agents = await self.set_abilities_of_new_agents()
        agent = await deploy(seconds=10)
        operation = await user.start(auto_close=False)
        links = (await user.find(operation)).chain
        first_step_left = {'before its first command': 0, 'while a command runs': 1}.get(moment, STEPS)
        if first_step_left == 0:
            await user.wait_until(lambda: links)
            assert not links[0].collect
        else:
            await user.wait_until(lambda: 'run 0' in agent.commands)
        if first_step_left == STEPS:
            await user.wait_until(lambda: sum(bool(link.finish) for link in links) == STEPS)
        if moment == 'with its cleanup planned':
            await user.stop(operation)
            await user.wait_until(lambda: any(link.cleanup for link in links))
            assert not any(link.collect for link in links if link.cleanup)
        await delete_agent(user, 'one', way)
        agent.commands, agent.kept = [], []
        if back in ('after the end', 'never'):
            agent.on = False
        elif back == 'in another group':
            agent.group = 'another group'
        elif back == 'after a restart':
            await user.restart_the_server()
        if moment != 'with its cleanup planned':
            await user.clock.pass_time(10 * MINUTE)
            await user.stop(operation)
        await user.wait_for_end(operation, 2 * MINUTE)
        if back == 'after the end':
            agent.on = True
            asyncio.ensure_future(agent.work())
        await user.clock.pass_time(5 * MINUTE)
        steps = {'run %d' % i for i in range(first_step_left, STEPS)} if agent.on and back != 'after the end' else set()
        assert set(agent.commands) - set(of_new_agents) == steps | {step.replace('run ', 'undo a') for step in steps}
        assert [command for command in agent.commands if command in of_new_agents] + agent.kept == (of_new_agents if agent.on else [])

    @pytest.mark.parametrize('way', ['v2', 'legacy'])
    async def test_cleanup_that_was_given_is_answered_and_other_agents_clean_up(self, user, deploy, way):
        await change_steps(cleanup=['undo %s'])
        agent, other = await deploy(), await deploy('two')
        operation = await user.start(auto_close=False)
        links = (await user.find(operation)).chain
        await user.wait_until(lambda: sum(bool(link.finish) for link in links) == 2 * STEPS)
        agent.seconds = MINUTE  # so that the other agent has cleaned up before
        other.task.cancel()
        await user.stop(operation)
        await user.wait_until(lambda: any(link.cleanup and link.collect for link in links))
        assert {link.paw for link in links if link.cleanup and link.collect} == {'one'} and not any(link.finish for link in links if link.cleanup)
        await delete_agent(user, 'one', way)
        asyncio.ensure_future(other.work())
        stored = await user.find(operation)
        await user.wait_until(lambda: stored.finish)
        cleanup = [link for link in links if link.cleanup]
        assert len(cleanup) == 2 * STEPS and all(link.finish and link.status == 0 for link in cleanup)

    @pytest.mark.parametrize('way', ['v2', 'legacy'])
    async def test_operation_that_has_ended_stays_as_it_is(self, user, deploy, way):
        await change_steps(cleanup=['undo %s'])
        agent = await deploy()
        operation = await user.start(auto_close=False)
        await user.wait_until(lambda: len(agent.done) == STEPS)
        agent.on = False
        await user.stop(operation)
        await user.wait_for_end(operation, HOUR)
        before = await user.links(operation)
        assert any(link['cleanup'] and not link['collect'] for link in before)
        await delete_agent(user, 'one', way)
        assert await user.links(operation) == before

    async def test_agent_that_is_told_to_stop_still_cleans_up(self, user, deploy):
        """It is still there, so the operation gives it its cleanup, together with the word to stop, and has its answer."""
        await change_steps(cleanup=['undo %s'])
        agent = await deploy()
        operation = await user.start(auto_close=False)
        await user.wait_until(lambda: len(agent.done) == STEPS)
        await user.ask('POST', 'agents/kill/one')
        await user.stop(operation)
        await user.wait_for_end(operation, 5 * MINUTE)
        assert sorted(agent.commands[STEPS:]) == ['undo a%d' % i for i in range(STEPS)]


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
