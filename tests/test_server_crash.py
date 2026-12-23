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

"""An agent gets no command twice, whenever the server ends: stopped, or killed without the time to save anything.

run_tasks of server.py starts and stops here with the real services. Stand-ins take the place of what opens a port, of the
waiting and of the clock. One agent fetches commands and answers them, from two operations, a schedule that is due and a
command of its own. A kill leaves the files that are in data/ at that moment; each state of these files is found by looking
after every step of the agent, so a new file or another moment to save is tested without a change here.
"""

import asyncio
import pickle
import shutil
import signal
from collections import Counter
from datetime import datetime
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
from app.service.file_svc import FileSvc
from app.service.knowledge_svc import KnowledgeService
from app.service.learning_svc import LearningService
from app.service.planning_svc import PlanningService
from app.service.rest_svc import RestService
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld

ROOT = Path(server.__file__).resolve().parent
SETTINGS = dict(main='default', agents='agents', payloads='payloads')
PAW = 'agent'
STEPS = {'first': 3, 'second': 5, 'scheduled': 2}  # the operations, the last one from a schedule, and how many commands each has
COMMANDS = {'%s %d' % (name, number) for name, count in STEPS.items() for number in range(count)} | {'undo first 0', 'of the agent'}
MAX_TURNS = 400  # of the agent, far more than it needs


def _ability(name, cleanup=None):
    return Ability(ability_id=name, name=name, tactic='test', executors=[
        Executor(name='sh', platform='linux', command=name, cleanup=[cleanup] if cleanup else [])])


class Run:
    """What happened in one run of the server: the commands that the agent got, the moments of the run, and the services at its
    end. A moment is the commands until then, the operations that had ended and the files in data/."""

    def __init__(self):
        self.given, self.moments, self.services = [], [], {}

    def add_moment(self, files):
        ended = {name for name, op in self.operations().items() if op.finish}
        self.moments.append((list(self.given), ended, files))

    def operations(self):
        return {op.name.split(' ')[0]: op for op in self.services['data_svc'].ram['operations']}


class CrashingServer:
    def __init__(self, folder, monkeypatch):
        self.folder, self.monkeypatch = folder, monkeypatch
        monkeypatch.setattr(FileSvc, '_get_encryptor', mock.Mock(return_value=FileSvc().encryptor))  # each takes a second
        self.minute = datetime.now().replace(second=10, microsecond=0)
        self._start_services()
        loop = asyncio.new_event_loop()
        loop.run_until_complete(self._save_objects())
        loop.close()
        self.files = self.read_files()

    def _start_services(self):
        """New services, as in a new process."""
        BaseService._services.clear()
        BaseService._services['event_svc'] = mock.Mock(fire_event=mock.AsyncMock())
        AppService(web.Application())
        for service in (ContactService, DataService, FileSvc, KnowledgeService, LearningService, PlanningService, RestService):
            service()
        return BaseService.get_services()

    async def _save_objects(self):
        data_svc = BaseService.get_service('data_svc')
        agent = Agent(paw=PAW, group='red', platform='linux', executors=['sh'])
        agent.links.append(Link(command=BaseWorld.encode_string('of the agent'), paw=PAW, ability=_ability('of the agent'),
                                executor=Executor(name='sh', platform='linux', command='of the agent'), id='of the agent'))
        planner = Planner(planner_id='atomic', name='atomic', module='app.planners.atomic', params={})
        source = Source(id='basic', name='basic')
        objective = Objective(id='default', name='default', goals=[Goal()])
        operations = []
        for name, count in STEPS.items():
            abilities = [_ability('%s %d' % (name, number), 'undo first 0' if name == 'first' and number == 0 else None) for number in range(count)]
            adversary = Adversary(adversary_id=name, name=name, atomic_ordering=[ability.ability_id for ability in abilities])
            operations.append(Operation(id=name, name=name, adversary=adversary, planner=planner, source=source, group='red',
                                        agents=[agent], jitter='0/0'))
            for obj in (*abilities, adversary):
                await data_svc.store(obj)
        for operation in operations[:-1]:
            operation.set_start_details()
        for obj in (agent, planner, source, objective, *operations[:-1], Schedule('* * * * *', operations[-1], id='schedule')):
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

    def run(self, files, stop_after=None):
        """Starts the server with these files. It is stopped when the agent has got as many commands as stop_after says, or
        else when nothing goes on any more. -> The Run"""
        self.write_files(files)
        result, real_sleep = Run(), asyncio.sleep
        result.services = services = self._start_services()

        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return self.minute.astimezone(tz) if tz else self.minute

        async def be_the_agent():
            """It has no more to do when it got nothing in many turns: each wait of the server takes one turn or a few."""
            idle = 0
            for _ in range(MAX_TURNS):
                _, instructions = await services['contact_svc'].handle_heartbeat(paw=PAW)
                for instruction in instructions:
                    result.given.append(BaseWorld.decode_bytes(instruction.command))
                result.add_moment(self.read_files())
                if stop_after and len(result.given) >= stop_after:
                    break
                for instruction in instructions:
                    await services['contact_svc'].handle_heartbeat(paw=PAW, results=[
                        dict(id=instruction.id, output=BaseWorld.encode_string('done'), stderr='', exit_code='0', status='0', pid='1')])
                    result.add_moment(self.read_files())
                idle = 0 if instructions else idle + 1
                if idle == 60 or len(result.given) > 2 * len(COMMANDS):
                    break
                await real_sleep(0)
                result.add_moment(self.read_files())
            asyncio.get_running_loop().call_soon(signal.raise_signal, signal.SIGTERM)

        def start_the_agent():
            self.agent_task = asyncio.get_event_loop().create_task(be_the_agent())

        with self.monkeypatch.context() as patch:
            patch.setattr(AppService, 'register_contacts', mock.AsyncMock())
            patch.setattr(AppService, 'start_sniffer_untrusted_agents', mock.AsyncMock())
            patch.setattr(AppService, 'watch_ability_files', mock.AsyncMock())
            patch.setattr('app.service.app_svc.datetime', Clock)
            patch.setattr(asyncio, 'sleep', lambda seconds, *args: real_sleep(0))
            for name, value in dict(services, print_rich_banner=start_the_agent, start_server=mock.AsyncMock(),
                                    auth_svc=mock.Mock(set_login_handlers=mock.AsyncMock()),
                                    learning_svc=mock.Mock(build_model=mock.AsyncMock()),
                                    RestApi=mock.Mock(return_value=mock.Mock(enable=mock.AsyncMock())),
                                    args=SimpleNamespace(environment='default', plugins=[])).items():
                patch.setattr(server, name, value, raising=False)
            server.run_tasks(services)
        return result


@pytest.fixture(scope='module')
def crashing_server(tmp_path_factory):
    """A CrashingServer in a new folder. Everything it changes in this process is put back."""
    config = {name: BaseWorld.strip_yml(ROOT / 'conf' / (file + '.yml'))[0] for name, file in SETTINGS.items()}
    config['main'].update(exfil_dir='exfil', reports_dir='reports', requirements={}, plugins=[])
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


def _waits(run):
    """What waits for a user at the end of the run: paused operations, or commands to approve."""
    return any(op.state == 'paused' or any(link.status == link.states['PAUSE'] for link in op.chain) for op in run.operations().values())


class TestNoCommandTwice:
    def test_a_run_without_an_end_in_between(self, whole_run):
        """The agent gets every command once, and all operations end."""
        assert Counter(whole_run.given) == Counter(COMMANDS)
        assert {name: op.state for name, op in whole_run.operations().items()} == dict.fromkeys(STEPS, 'finished')

    def test_stopped_after_any_command(self, crashing_server):
        """The server goes on where it was."""
        problems = {}
        for number in range(1, len(COMMANDS)):
            first = crashing_server.run(crashing_server.files, stop_after=number)
            second = crashing_server.run(crashing_server.read_files())
            if Counter(first.given + second.given) != Counter(COMMANDS):
                problems[number] = first.given, second.given
        assert problems == {}

    def test_killed_at_any_moment(self, crashing_server, whole_run):
        """The files are those of the moment. For each state of them, the last moment that has it is the hardest. What had
        ended stays so."""
        states = {pickle.dumps(sorted(files.items())): (given, ended, files) for given, ended, files in whole_run.moments}
        assert len(states) >= 10
        problems, waiting = [], 0
        for given, ended, files in states.values():
            again = crashing_server.run(files)
            twice = [command for command, count in Counter(given + again.given).items() if count > 1]
            missing = COMMANDS - {*given, *again.given}
            not_ended = {name for name in ended if not again.operations()[name].finish}
            if twice or not_ended or (missing and not _waits(again)):
                problems.append(dict(before=given, after=again.given, twice=twice, missing=missing, not_ended=not_ended))
            waiting += _waits(again)
        assert problems == []
        assert waiting, 'No state has an operation that waits for a user.'
