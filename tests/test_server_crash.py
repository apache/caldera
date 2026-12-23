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

"""An agent gets no command twice, whenever the server ends: stopped, or killed without the time to save anything. The start
after it logs no error, and tells the user all that is needed for the operations to go on.

run_tasks of server.py starts and stops here with the real services. Stand-ins take the place of what opens a port, of the
waiting and of the clock. Two agents that the server knows and two new ones fetch commands and answer them, from two
operations, a schedule that is due, and commands without an operation. A kill leaves the files that are in data/ at that
moment; each state of these files is found by looking after every step of the agents, so a new file or another moment to save
is tested without a change here.
"""

import ast
import asyncio
import gc
import inspect
import itertools
import logging
import pickle
import re
import shutil
import signal
import tarfile
import textwrap
from collections import Counter
from contextlib import asynccontextmanager
from datetime import datetime
from fnmatch import fnmatch
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest
from aiohttp import web

import server
from app.objects.c_ability import Ability
from app.objects.c_adversary import Adversary
from app.objects.c_agent import Agent
from app.objects.c_objective import Objective
from app.objects.c_operation import Operation
from app.objects.c_planner import Planner
from app.objects.c_schedule import Schedule
from app.objects.c_source import Source
from app.objects.secondclass.c_executor import Executor
from app.objects.secondclass.c_goal import Goal
from app.objects.secondclass.c_link import Link
from app.service.app_svc import AppService
from app.service.contact_svc import ContactService
from app.service.data_svc import DataService
from app.service.event_svc import EventService
from app.service.file_svc import FileSvc
from app.service.knowledge_svc import KnowledgeService
from app.service.learning_svc import LearningService
from app.service.planning_svc import PlanningService
from app.service.rest_svc import RestService
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld

ROOT = Path(server.__file__).resolve().parent
SETTINGS = dict(main='default', agents='agents', payloads='payloads')
KNOWN, NEW = ('agent', 'other'), ('new-1', 'new-2')  # the agents, the second ones are not in the saved state
STEPS = {'first': 3, 'second': 5, 'scheduled': 2}  # the operations, the last one from a schedule, and how many commands each has
MEMBERS = {'first': KNOWN, 'second': KNOWN[:1], 'scheduled': KNOWN}
FIRST_COMMANDS = {'bootstrap_abilities': 'at the start', 'deadman_abilities': 'at the end'}  # by the setting that gives them to a new agent
OF_OPERATIONS = {(paw, '%s %d' % (name, number)) for name, count in STEPS.items() for number in range(count) for paw in MEMBERS[name]} | \
    {(paw, 'undo first 0') for paw in MEMBERS['first']}
COMMANDS = OF_OPERATIONS | {('agent', 'of the agent')} | {(paw, command) for paw in NEW for command in FIRST_COMMANDS.values()}
MAX_TURNS = 2000  # of the agents, far more than they need
IDLE_TURNS = 30  # that many turns without a command: nothing goes on any more


def _ability(name, cleanup=None):
    return Ability(ability_id=name, name=name, tactic='test', executors=[
        Executor(name='sh', platform='linux', command=name, cleanup=[cleanup] if cleanup else [])])


class Run:
    """What happened in one run of the server: the commands that each agent got, the moments of the run, what was logged, and
    the services at its end. A moment is the commands until then, the operations that had ended and the files in data/.
    given_alone and paused_alone are the commands and the paused operations at the time when nothing went on by itself any more.
    late are the agents that came while the server stopped, and got commands."""

    def __init__(self):
        self.given, self.moments, self.log, self.services = [], [], [], {}
        self.given_alone, self.paused_alone, self.late = None, None, set()

    def nothing_goes_on(self):
        if self.given_alone is None:
            self.given_alone = list(self.given)
            self.paused_alone = {op.id for op in self.operations().values() if op.state == 'paused'}

    def add_moment(self, server):
        ended = {name for name, op in self.operations().items() if op.finish}
        self.moments.append((list(self.given), ended, server.read_files()))

    def operations(self):
        return {op.name.split(' ')[0]: op for op in self.services['data_svc'].ram['operations']}

    def messages(self, level, text=''):
        return [message for message_level, message in self.log if message_level == level and text in message]

    def warning(self, op):
        return ' '.join(self.messages('WARNING', '(%s)' % op.id))

    def do_what_the_log_says(self):
        """What a user does who knows no more than the warnings. -> True if there was something to do"""
        done = False
        for op in self.operations().values():
            warning = self.warning(op)
            if 'let it go on' in warning and op.state == 'paused':
                op.state, done = 'running', True
            for link in op.chain:
                if 'approv' in warning and link.status == link.states['PAUSE']:
                    link.status, done = link.states['EXECUTE'], True
        return done


class _KeepLog(logging.Handler):
    def __init__(self, log):
        super().__init__()
        self.kept = log

    def emit(self, record):
        self.kept.append((record.levelname, record.getMessage()))


class CrashingServer:
    def __init__(self, folder, monkeypatch):
        self.folder, self.monkeypatch = folder, monkeypatch
        monkeypatch.setattr(FileSvc, '_get_encryptor', mock.Mock(return_value=FileSvc().encryptor))  # each takes a second
        monkeypatch.setattr('app.service.event_svc.websockets.connect', self._connect)
        self.port_is_open = False
        self.minute = datetime.now().replace(second=10, microsecond=0)
        self._start_services()
        loop = asyncio.new_event_loop()
        loop.run_until_complete(self._save_objects())
        loop.close()
        self.files = self.read_files()

    @asynccontextmanager
    async def _connect(self, uri, **kwargs):
        if not self.port_is_open:
            raise ConnectionRefusedError('No port for %s' % uri)
        yield mock.AsyncMock()

    async def _open_port(self):
        self.port_is_open = True

    def _start_services(self):
        """New services, as in a new process. The ones of the last run stay as they are."""
        self.monkeypatch.setattr(BaseService, '_services', {})
        AppService(web.Application())
        for service in (ContactService, DataService, EventService, FileSvc, KnowledgeService, LearningService, PlanningService, RestService):
            service()
        return BaseService.get_services()

    async def _save_objects(self):
        data_svc = BaseService.get_service('data_svc')
        agents = {paw: Agent(paw=paw, group='red', platform='linux', executors=['sh']) for paw in KNOWN}
        agents['agent'].links.append(Link(command=BaseWorld.encode_string('of the agent'), paw='agent', ability=_ability('of the agent'),
                                          executor=Executor(name='sh', platform='linux', command='of the agent'), id='of the agent'))
        planner = Planner(planner_id='atomic', name='atomic', module='app.planners.atomic', params={})
        source = Source(id='basic', name='basic')
        objective = Objective(id='default', name='default', goals=[Goal()])
        operations = []
        for name, count in STEPS.items():
            abilities = [_ability('%s %d' % (name, number), 'undo first 0' if name == 'first' and number == 0 else None) for number in range(count)]
            adversary = Adversary(adversary_id=name, name=name, atomic_ordering=[ability.ability_id for ability in abilities])
            operations.append(Operation(id=name, name=name, adversary=adversary, planner=planner, source=source,
                                        group='red' if MEMBERS[name] == KNOWN else 'one', agents=[agents[paw] for paw in MEMBERS[name]], jitter='0/0'))
            for obj in (*abilities, adversary):
                await data_svc.store(obj)
        for operation in operations[:-1]:
            operation.set_start_details()
        for obj in (*agents.values(), *map(_ability, FIRST_COMMANDS.values()), planner, source, objective, *operations[:-1],
                    Schedule('* * * * *', operations[-1], id='schedule')):
            await data_svc.store(obj)
        await data_svc.save_state()
        await BaseService.get_service('knowledge_svc').save_state()

    def read_files(self):
        return {path: path.read_bytes() for path in (self.folder / 'data').rglob('*') if path.is_file()}

    def write_files(self, files):
        shutil.rmtree(self.folder / 'data')
        for path, content in files.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)

    def run(self, files, stop_after=None, user=False, saves=True, busy=False, end_after=None, agents=KNOWN + NEW, all_moments=False):
        """Starts the server with these files. It is stopped when the agents have got as many commands as stop_after says, or
        else when nothing goes on any more. With user, somebody then does what the log says, until everything has ended. With
        saves=False, no save works, as on a full disk. With busy, each command that an agent got is followed by a save, as when
        users change something all the time. When the agents have got as many commands as end_after says, a user ends the
        operation 'first', which saves the state. Only these agents come. all_moments keeps the moments
        also with stop_after or user, where it takes most of the time. -> The Run"""
        self.write_files(files)
        self.port_is_open = False
        result, late, real_sleep, real_save, real_append = Run(), [], asyncio.sleep, FileSvc.save_file, FileSvc.append_record
        result.services = services = self._start_services()
        add_moment = mock.Mock() if (user or stop_after) and not all_moments else result.add_moment

        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return self.minute.astimezone(tz) if tz else self.minute

        async def register_contacts(app_svc):
            await services['contact_svc'].register_contact(SimpleNamespace(name='websocket', start=self._open_port))

        async def save_file(file_svc, filename, *args, **kwargs):
            if filename.startswith('new_') and not saves:
                raise OSError('mock error')
            await real_save(file_svc, filename, *args, **kwargs)
            path = self.folder / args[1] / filename
            if path in self.read_files() and not filename.startswith('new_'):  # the server may end when half of a file in data/ is written
                content = path.read_bytes()
                path.write_bytes(content[:len(content) // 2])
                add_moment(self)
                path.write_bytes(content)

        def append_record(file_svc, *args):
            if not saves:
                raise OSError('mock error')
            real_append(file_svc, *args)

        async def beacon(paw):
            """-> True if the server is to be stopped now, and whether the agent got a command"""
            _, instructions = await services['contact_svc'].handle_heartbeat(paw=paw, group='new', platform='linux', executors=['sh'], deadman_enabled=True)
            result.given.extend((paw, BaseWorld.decode_bytes(instruction.command)) for instruction in instructions)
            add_moment(self)
            if stop_after and len(result.given) >= stop_after:
                return True, True
            first = result.operations().get('first')
            if end_after and len(result.given) >= end_after and not await first.is_finished():
                first.state = first.states['CLEANUP']
                await services['app_svc'].save_state()
                add_moment(self)
            if instructions and busy:
                await services['app_svc'].save_state()
                add_moment(self)
            for instruction in instructions:
                await services['contact_svc'].handle_heartbeat(paw=paw, results=[
                    dict(id=instruction.id, output=BaseWorld.encode_string('done'), stderr='', exit_code='0', status='0', pid='1')])
                add_moment(self)
            return False, bool(instructions)

        async def be_the_agents():
            """They have no more to do when they got nothing in many turns: each wait of the server takes one turn or a few."""
            idle, stop = 0, False
            for paw in itertools.chain.from_iterable([agents] * MAX_TURNS):
                stop, got_commands = await beacon(paw)
                idle = 0 if got_commands else idle + 1
                if idle == IDLE_TURNS * len(agents):
                    result.nothing_goes_on()
                    idle, stop = 0, not (user and result.do_what_the_log_says())
                if stop or len(result.given) > 3 * len(COMMANDS):
                    break
                await real_sleep(0)
                add_moment(self)

        def start_the_agents():
            self.agents_task = asyncio.get_event_loop().create_task(be_the_agents())
            self.agents_task.add_done_callback(lambda _: asyncio.get_running_loop().call_soon(signal.raise_signal, signal.SIGTERM))
            if stop_after:
                late.append(asyncio.get_event_loop().create_task(end_late()))
                self.agents_task.add_done_callback(lambda _: come(itertools.count()))

        async def end_late():
            """Something that takes its time to end, so the server still runs for a while when its state is saved."""
            try:
                await asyncio.Event().wait()
            finally:
                for _ in range(50):
                    await real_sleep(0)

        def come(numbers):
            """New agents come while the server stops, until its end."""
            late.append(asyncio.get_running_loop().create_task(late_beacon('late-%d' % next(numbers))))
            asyncio.get_running_loop().call_soon(come, numbers)

        async def late_beacon(paw):
            if (await services['contact_svc'].handle_heartbeat(paw=paw, group='new', platform='linux', executors=['sh']))[1]:
                result.late.add(paw)

        log = _KeepLog(result.log)
        logging.getLogger().addHandler(log)
        with self.monkeypatch.context() as patch:
            patch.setattr(AppService, 'register_contacts', register_contacts)
            patch.setattr(AppService, 'start_sniffer_untrusted_agents', mock.AsyncMock())
            patch.setattr(AppService, 'watch_ability_files', mock.AsyncMock())
            patch.setattr(FileSvc, 'save_file', save_file)
            patch.setattr(FileSvc, 'append_record', append_record)
            patch.setattr('app.service.app_svc.datetime', Clock)
            patch.setattr(asyncio, 'sleep', lambda seconds, *args: real_sleep(0))
            for name, value in dict(services, print_rich_banner=start_the_agents, start_server=mock.AsyncMock(),
                                    auth_svc=mock.Mock(set_login_handlers=mock.AsyncMock()),
                                    learning_svc=mock.Mock(build_model=mock.AsyncMock()),
                                    RestApi=mock.Mock(return_value=mock.Mock(enable=mock.AsyncMock())),
                                    args=SimpleNamespace(environment='default', plugins=[])).items():
                patch.setattr(server, name, value, raising=False)
            exit_code = 0
            try:
                try:
                    server.run_tasks(services)
                except SystemExit as error:
                    exit_code = error.code
                assert exit_code == (0 if saves else 1)
                self.agents_task.result()  # raises what went wrong in a request of an agent
                late.clear()
                gc.collect()  # a task that failed without anybody looking at it is logged when it goes
            finally:
                logging.getLogger().removeHandler(log)
        return result


@pytest.fixture(scope='module')
def crashing_server(tmp_path_factory):
    """A CrashingServer in a new folder. Everything it changes in this process is put back."""
    gc.collect()  # Python logs the unfinished tasks of earlier test files now, and not as an error of this server.
    config = {name: BaseWorld.strip_yml(ROOT / 'conf' / (file + '.yml'))[0] for name, file in SETTINGS.items()}
    config['main'].update(exfil_dir='exfil', reports_dir='reports', requirements={}, plugins=[])
    config['agents'].update({setting: [ability_id] for setting, ability_id in FIRST_COMMANDS.items()})
    policy, handlers = asyncio.get_event_loop_policy(), {signum: signal.getsignal(signum) for signum in (signal.SIGINT, signal.SIGTERM)}
    folder = tmp_path_factory.mktemp('server')
    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.chdir(folder)
        monkeypatch.setattr(BaseService, '_services', {})
        monkeypatch.setattr(BaseWorld, '_app_configuration', config)
        (folder / 'conf').mkdir()
        for name in ('results', 'sources'):
            (folder / 'data' / name).mkdir(parents=True)
            (folder / 'data' / name / '.gitkeep').write_text('')
        asyncio.set_event_loop_policy(type(policy)())
        try:
            yield CrashingServer(folder, monkeypatch)
        finally:
            for signum, handler in handlers.items():
                signal.signal(signum, handler)
            asyncio.set_event_loop_policy(policy)


@pytest.fixture(scope='module')
def whole_run(crashing_server):
    return crashing_server.run(crashing_server.files)


@pytest.fixture(scope='module')
def killed_runs(crashing_server, whole_run):
    """For each state that the files had in the whole run and in one with many saves: the last moment that has it, which is
    the hardest, and the run of a server that starts with these files and has a user."""
    moments = whole_run.moments + crashing_server.run(crashing_server.files, busy=True).moments
    states = {pickle.dumps(sorted(files.items())): (given, ended, files) for given, ended, files in moments}
    return [(given, ended, crashing_server.run(files, user=True)) for given, ended, files in states.values()]


@pytest.fixture(scope='module')
def unreadable_operation(crashing_server, whole_run):
    """The server was killed when each operation had given a command. This is the run after it, which cannot read all values of the
    operation 'first'."""
    async def hold(operation):
        if operation.id != 'first':
            return await real_hold(operation)
        with mock.patch.object(Operation, 'is_finished', side_effect=ValueError('mock error')):
            return await real_hold(operation)

    real_hold = Operation.hold
    files = next(files for given, ended, files in whole_run.moments if not ended and {command.split(' ')[0] for _, command in given} >= set(STEPS))
    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setattr(Operation, 'hold', hold)
        return crashing_server.run(files)


class TestNoCommandTwice:
    def test_a_run_without_an_end_in_between(self, whole_run):
        """Each agent gets every command once, and all operations end."""
        assert Counter(whole_run.given) == Counter(COMMANDS)
        assert {name: op.state for name, op in whole_run.operations().items()} == dict.fromkeys(STEPS, 'finished')
        assert whole_run.messages('ERROR') == []

    def test_the_settings_for_first_commands_are_found(self, monkeypatch, crashing_server):
        """FIRST_COMMANDS has each setting that gives a new agent commands."""
        asked, configured_abilities = set(), Agent._get_configured_abilities

        def ask(agent, data_svc, setting):
            asked.add(setting)
            return configured_abilities(agent, data_svc, setting)

        with monkeypatch.context() as patch:
            patch.setattr(Agent, '_get_configured_abilities', ask)
            crashing_server.run(crashing_server.files)
        assert asked == set(FIRST_COMMANDS)

    def test_stopped_after_any_command(self, crashing_server):
        """The server goes on where it was, and all operations end. It knows each agent that got a command, also while it stopped."""
        problems, late = {}, set()
        for number in range(1, len(COMMANDS)):
            first = crashing_server.run(crashing_server.files, stop_after=number)
            second = crashing_server.run(crashing_server.read_files())
            not_ended = {name for name, op in second.operations().items() if not op.finish}
            late |= first.late
            unknown = first.late - {agent.paw for agent in second.services['data_svc'].ram['agents']}
            wrong = second.messages('ERROR') + second.messages('WARNING', 'without saving') + sorted(unknown)
            if Counter(first.given + second.given) != Counter(COMMANDS) or not_ended or wrong:
                problems[number] = first.given, second.given, not_ended, wrong
        assert late, "No agent got a command while the server stopped."
        assert problems == {}

    def test_killed_at_any_moment(self, killed_runs):
        """Until a user does something, no command is given twice, and what had ended stays so."""
        assert len(killed_runs) >= 76
        problems = []
        for given, ended, again in killed_runs:
            twice = [command for command, count in Counter(given + again.given_alone).items() if count > 1]
            not_ended = {name for name in ended if not again.operations()[name].finish}
            if twice or not_ended:
                problems.append(dict(before=given, after=again.given, twice=twice, not_ended=not_ended))
        assert problems == []

    def test_killed_after_a_user_has_ended_an_operation(self, crashing_server):
        """It ends with its cleanup, and even a user who does what the log says gives none of its other commands again."""
        states, problems, with_cleanup, with_discarded = {}, [], 0, 0
        for number in range(1, len(COMMANDS), 5):
            moments = crashing_server.run(crashing_server.files, end_after=number).moments
            states.update((pickle.dumps(sorted(files.items())), (given, files)) for given, _, files in moments if len(given) >= number)
        for given, files in states.values():
            again = crashing_server.run(files, user=True)
            operation, other = again.operations()['first'], again.operations()['second']
            ended = 'Only its cleanup is left' in again.warning(operation)
            again_given = Counter((paw, command) for paw, command in given + again.given if command.startswith('first '))
            refused = {(link.paw, link.ability.name) for link in operation.chain if link.refused}  # what no agent got before the end
            to_undo = {link.paw for link in operation.chain if link.ability.name == 'first 0' and not link.refused}
            cleaned_up = {link.paw for link in operation.chain if link.cleanup and link.finish}
            discarded = sum(link.status == link.states['DISCARD'] and not link.refused for link in operation.chain)
            told = ('other open commands (%d) are discarded' % discarded in again.warning(operation)) == bool(discarded)
            all_ended = operation.state == other.state == 'finished' and cleaned_up == to_undo
            if not all_ended or not told or refused.intersection(given + again.given) or ended and max(again_given.values(), default=0) > 1:
                problems.append(dict(before=given, after=again.given, states=(operation.state, other.state), cleaned_up=cleaned_up,
                                     discarded=discarded, log=again.warning(operation)))
            with_cleanup += ended and bool(cleaned_up)
            with_discarded += bool(discarded)
        assert problems == []
        assert with_cleanup and with_discarded

    def test_no_save_works(self, crashing_server):
        """Everything goes on, and the log says that the state is not saved."""
        run = crashing_server.run(crashing_server.files, saves=False)
        assert Counter(run.given) == Counter(COMMANDS)
        assert {name: op.state for name, op in run.operations().items()} == dict.fromkeys(STEPS, 'finished')
        assert run.messages('ERROR', 'Failed to save the state')
        assert [message for message in run.messages('ERROR') if 'mock error' not in message] == []


class TestSeveralEnds:
    """Commands that belong to no operation are given once, however often the server ends."""
    OWN = Counter(COMMANDS - OF_OPERATIONS)

    @staticmethod
    def _own(*runs):
        return Counter(command for given in runs for command in given if command not in OF_OPERATIONS)

    def test_killed_once_more(self, crashing_server, whole_run):
        """The first kill comes when all agents have their commands, the second one at any moment of the next run."""
        before = next((given, files) for given, _, files in whole_run.moments if self._own(given) == self.OWN)
        again = crashing_server.run(before[1], user=True, all_moments=True)
        states = {pickle.dumps(sorted(files.items())): (given, files) for given, _, files in again.moments}
        assert len(states) >= 5
        problems = []
        for given, files in states.values():
            third = crashing_server.run(files)
            if self._own(before[0], given, third.given) != self.OWN:
                problems.append((given, third.given))
        assert problems == []

    def test_agents_that_stay_away(self, crashing_server, whole_run):
        """The new agents get their commands, then the server is killed. They come back after a run without them that is stopped."""
        given, files = next((given, files) for given, _, files in whole_run.moments if self._own(given) == self.OWN)
        away = crashing_server.run(files, agents=KNOWN)
        back = crashing_server.run(crashing_server.read_files())
        assert self._own(given, away.given, back.given) == self.OWN
        assert len(back.messages('WARNING', 'may have run its first commands')) == len(NEW)
        assert [len(run.messages('WARNING', '%d agents that had their first commands' % len(NEW))) for run in (away, back)] == [1, 1]
        assert away.messages('WARNING', 'The server ended without') and not back.messages('WARNING', 'The server ended without')
        last = crashing_server.run(crashing_server.read_files())
        assert self._own(last.given) == {} and not last.messages('WARNING', 'may have run')


class TestFilesInData:
    def test_a_fresh_start_and_the_images_leave_them_out(self, crashing_server, whole_run):
        """--fresh moves each file that a server writes in data/ to the backup. Neither git nor Docker takes one."""
        moment = {path: content for _, _, files in whole_run.moments for path, content in files.items() if path.name != '.gitkeep'}
        names = {path.relative_to(crashing_server.folder).as_posix() for path in moment}
        assert {'data/object_store', 'data/fact_store', 'data/commands_given_store', 'data/served_agents_store'} <= names
        for ignore_file in ('.gitignore', '.dockerignore'):
            patterns = [line for line in (ROOT / ignore_file).read_text().splitlines() if line.startswith('data/')]
            assert [name for name in names if not any(fnmatch(name, pattern) for pattern in patterns)] == [], ignore_file

        crashing_server.write_files(moment)
        in_backup = set()
        for service in (DataService, KnowledgeService()):
            asyncio.run(service.destroy())
            for path in (crashing_server.folder / 'data' / 'backup').iterdir():
                with tarfile.open(path) as backup:
                    in_backup.update(backup.getnames())
                path.unlink()
        assert crashing_server.read_files() == {}
        assert names <= in_backup


class TestStartAfterAKill:
    def test_logs_no_error(self, killed_runs):
        """This includes tasks that failed without anybody looking at them, for example an event that cannot be sent. No file
        is incomplete."""
        assert [message for _, _, again in killed_runs for message in again.messages('ERROR') + again.messages('WARNING', 'not complete')] == []

    def test_the_log_names_each_command_that_is_dropped(self, killed_runs):
        """An agent got it without an operation, and may have run it."""
        problems, count = [], 0
        for given, _, again in killed_runs:
            dropped = {(agent.paw, link.id) for agent in again.services['data_svc'].ram['agents'] for link in agent.links if link.can_ignore()}
            named = again.messages('WARNING', 'may have run the command')
            if len(named) != len(dropped) or not all(any(paw in text and link_id in text for text in named) for paw, link_id in dropped):
                problems.append(dict(before=given, dropped=dropped, named=named))
            count += len(dropped)
        assert problems == []
        assert count

    def test_an_operation_that_cannot_be_read(self, unreadable_operation):
        """It waits like the others, and gives no command."""
        operations = unreadable_operation.operations()
        assert unreadable_operation.messages('ERROR', 'The operation %s is paused' % operations['first'].id)
        assert {op.state for op in operations.values()} == {'paused'} and all('waits' in unreadable_operation.warning(op) for op in operations.values())
        assert not {command for _, command in unreadable_operation.given} & {command for _, command in OF_OPERATIONS}

    def test_everything_that_the_log_can_say(self, crashing_server, whole_run, killed_runs, unreadable_operation):
        """Each line that AppService can log about the commands that agents got comes in one of the runs."""
        kept = 'COMMANDS_GIVEN', 'SERVED_AGENTS', '_served'
        code = [textwrap.dedent(inspect.getsource(method)) for method in vars(AppService).values() if inspect.isfunction(method)]
        calls = [node for text in code if any(name in text for name in kept) for node in ast.walk(ast.parse(text))
                 if isinstance(node, ast.Call) and ast.unparse(node.func).startswith('self.log.')]
        lines = [next(node.value for node in ast.walk(call) if isinstance(node, ast.Constant)) for call in calls]
        assert len(lines) >= 9, lines

        files = next(files for given, _, files in whole_run.moments if TestSeveralEnds._own(given) == TestSeveralEnds.OWN)
        folder = {path / 'folder' if path.name == 'served_agents_store' else path: content for path, content in files.items()}
        runs = [unreadable_operation, crashing_server.run(folder), crashing_server.run(crashing_server.files, saves=False), *(again for _, _, again in killed_runs)]
        said = [message for run in runs for _, message in run.log]
        patterns = {line: re.compile(re.sub('%[sdr]', '.*', re.escape(line))) for line in lines}
        assert [line for line, pattern in patterns.items() if not any(map(pattern.match, said))] == []

    def test_a_user_who_does_what_the_log_says_gets_everything_done(self, killed_runs):
        """All operations end, and each command was given. The log asks to let an operation go on only if it is paused."""
        problems, waited = [], 0
        for given, _, again in killed_runs:
            missing = COMMANDS - {*given, *again.given}
            states = {name: op.state for name, op in again.operations().items()}
            told = {op.id for op in again.operations().values() if 'let it go on' in again.warning(op)}
            if missing or set(states.values()) != {'finished'} or told != again.paused_alone:
                problems.append(dict(before=given, after=again.given, told=told, paused=again.paused_alone, missing=missing, states=states, log=again.messages('WARNING')))
            waited += len(again.given) > len(again.given_alone)
        assert problems == []
        assert waited, 'No state has an operation that waits for a user.'
