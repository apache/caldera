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

"""Some jobs run as long as the server and serve everybody: they go through all schedules, agents, beacons or files again
and again. Whatever one item or a setting holds, the job goes on and every other item gets its turn, at each level of the
server's log.

The jobs are found in the code of the app, the fields of an item in the item and the settings while a job runs, so a new
one is tested without a change here. FEEDS holds what the code cannot tell: where a job gets its items. A new job needs an
entry there.
"""

import ast
import asyncio
import copy
import functools
import importlib
import itertools
import json
import logging
import os
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest
import yaml
from rich.logging import RichHandler
from rich.text import Text
from rich.traceback import Traceback

import app
import server
from app.contacts.utility.c_tcp_session import TCPSession
from app.objects.c_ability import Ability
from app.objects.c_agent import AgentFieldsSchema
from app.objects.c_obfuscator import Obfuscator
from app.objects.c_operation import Operation
from app.objects.c_schedule import Schedule, ScheduleSchema
from app.objects.secondclass.c_executor import Executor
from app.objects.secondclass.c_link import Link
from app.service.app_svc import AppService
from app.service.contact_svc import ContactService
from app.service.data_svc import DataService
from app.service.file_svc import FileSvc
from app.service.learning_svc import LearningService
from app.service.rest_svc import RestService
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld

ROOT = Path(app.__file__).resolve().parents[1]
LEVELS = ('INFO', 'DEBUG')
ROUNDS = 2  # that a job gets in a test
TURNS = 500  # of the event loop between two rounds, for what a job has started and does not wait for
TEXT = '[/x]'
NO_DAY = '0 0 30 2 *'  # right as a cron text, but there is no such day
ODD = (TEXT, NO_DAY, '', 5, None, [TEXT], {TEXT: 5})
ODD_SETTINGS = (TEXT, ' ', '5', 0, -1, 10 ** 400, None)  # not '': for a folder that is the root folder
MOST_PAUSES = 100  # of no time that a job makes one after another; the jobs of today make none


def _find_jobs():
    """The methods that go on until they are cancelled: {'file.method': (module, class, method)}."""
    jobs = {}
    for path in sorted((ROOT / 'app').rglob('*.py')):
        for cls in (node for node in ast.parse(path.read_text(encoding='utf-8')).body if isinstance(node, ast.ClassDef)):
            for method in (node for node in cls.body if isinstance(node, ast.AsyncFunctionDef)):
                loops = [node for node in ast.walk(method) if isinstance(node, ast.While) and ast.unparse(node.test) == 'True']
                if any(isinstance(node, ast.Call) and ast.unparse(node.func) == 'asyncio.sleep' for loop in loops for node in ast.walk(loop)):
                    jobs['%s.%s' % (path.stem, method.name)] = ('.'.join(path.relative_to(ROOT).with_suffix('').parts), cls.name, method.name)
    return jobs


def _with_odd_values(item):
    """A copy of the item for each of its fields and each odd value, with that value in that field."""
    return [{**copy.deepcopy(item), field: odd} for field in item for odd in ODD]


def _set(setting, value):
    """Changes a setting (its file and name) of the running server, or with the name None all that the file holds."""
    file_name, prop = setting
    if prop:
        BaseWorld._app_configuration[file_name][prop] = value
    else:
        BaseWorld.apply_config(file_name, value)


def _beacon(paw):
    """A beacon that has a value for each field of an agent that can be loaded."""
    values = {'String': 'example', 'Integer': 1, 'Boolean': True, 'Dict': {}, 'List': ['example']}
    given = ('sleep_min', 'sleep_max', 'watchdog')  # by the server
    beacon = {name: values[type(field).__name__] for name, field in AgentFieldsSchema().fields.items() if not field.dump_only and name not in given}
    return {**beacon, 'paw': paw, 'group': 'red', 'proxy_chain': [], 'upstream_dest': 'http://localhost:8888', 'contact': 'http'}


class Feed:
    """Gives a job its items: fill() returns how many are not good. The good one comes last; served() tells how often it
    had its turn."""

    def __init__(self, services, job):
        self.services, self.job, self.turns, self.settings = services, job, [], set()  # settings: those that the job reads

    def served(self):
        return len(self.turns)

    async def run_operation(self, operation, services):
        pass

    async def beacon(self, **profile):
        """A beacon from any contact. An agent that sends a bad one gets no answer."""
        try:
            return (await self.services['contact_svc'].handle_heartbeat(**profile))[0]
        except Exception:
            return None

    async def agents(self):
        """The agent of each odd beacon and the good one. Each sent a good beacon first."""
        for number, beacon in enumerate([*_with_odd_values({k: v for k, v in _beacon('').items() if k != 'paw'}), {}]):
            paw = 'agent%d' % number if beacon else 'good'
            agent = await self.beacon(**_beacon(paw))
            await self.beacon(**{**beacon, 'paw': paw})
            yield agent


class Schedules(Feed):
    async def fill(self):
        item = vars(Schedule(id='example', schedule='* * * * *', task=Operation(name='example')))
        for values in [*_with_odd_values(item), {**item, 'id': 'good', 'task': Operation(name='good')}]:
            schedule = Schedule(schedule='', task=None)
            vars(schedule).update(values)
            if schedule.id == 'example':
                schedule.id = TEXT  # each schedule that cannot be used has an odd id too
            self.services['data_svc'].ram['schedules'].append(schedule)
        return len(item) * len(ODD)

    async def run_operation(self, operation, services):
        self.turns += [operation] if operation.name.startswith('good') else []
        for schedule in self.services['data_svc'].ram['schedules']:
            schedule.last_run = None  # all rounds are in the same minute, for which it runs once


class UnusableSchedule(Feed):
    async def fill(self):
        for id, when in ((TEXT, NO_DAY), ('good', '* * * * *')):
            schedule = ScheduleSchema().load(dict(id=id, schedule=when, task=dict(name=id, planner=dict(id='example'))))
            await self.services['data_svc'].store(schedule)
        return 1

    run_operation = Schedules.run_operation


class Agents(Feed):
    async def fill(self):
        count = 0
        async for agent in self.agents():
            agent.last_trusted_seen -= timedelta(days=1)
            if agent.paw != 'good':
                agent.paw += TEXT  # an agent that is made through the API may have any paw
            count += 1
        item = vars(Operation(name='example', agents=[agent]))  # the good agent, which comes last
        for values in [*({**item, field: odd} for field in item for odd in ODD), {**item, 'name': 'good', 'untrusted_agents': set()}]:
            operation = Operation(name='')
            vars(operation).update(values)
            self.services['data_svc'].ram['operations'].append(operation)
        return count - 1

    def served(self):
        """The good agent is not trusted any more, and the good operation knows it."""
        ram = self.services['data_svc'].ram
        return ROUNDS * ([agent.trusted for agent in ram['agents'] if agent.paw == 'good'] == [0] and
                         [operation.untrusted_agents for operation in ram['operations'] if operation.name == 'good'] == [{'good'}])


class Sessions(Feed):
    """The first agent does not answer its command until the good one had all its turns."""

    held_up = False

    def served(self):
        return 0 if self.held_up else len(self.turns)

    async def fill(self):
        self._add_session(await self.beacon(**_beacon('slow')), -100, b'')
        self.job.tcp_handler.sessions[0]._reader.read = self._read_nothing
        replies = _with_odd_values(dict(status=0, pwd='/', response='example', agent_reported_time='2026-01-01T00:00:00Z'))
        count = 0
        async for agent in self.agents():
            reply = replies[count % len(replies)] if agent.paw != 'good' else dict(status=0, response='example')
            self._add_session(agent, count, json.dumps(reply).encode())
            count += 1
        for number, odd in enumerate(ODD):
            self._add_session(await self.beacon(**_beacon('reply%d' % number)), -1 - number, json.dumps(odd).encode())
        self.job.tcp_handler.sessions.sort(key=lambda session: session.paw == 'good')
        give = self.services['contact_svc']._get_instructions

        async def give_one(agent):
            agent.links.append(Link(command='bHM=', paw=agent.paw, ability=Ability(ability_id='example'), executor=Executor('sh', 'linux')))
            return await give(agent)

        self.services['contact_svc']._get_instructions = give_one
        assert count > len(replies)
        return count - 1 + len(ODD)

    async def _read_nothing(self, size):
        for _ in range(100 * TURNS):
            if len(self.turns) >= ROUNDS:
                return b''
            await asyncio.sleep(0)
        self.held_up = True
        return b''

    def _add_session(self, agent, number, reply):
        writer = SimpleNamespace(write=lambda data: self.turns.append(data) if agent.paw == 'good' and data == b'ls\n' else None,
                                 is_closing=lambda: False, transport=mock.Mock())
        reader = SimpleNamespace(read=mock.AsyncMock(return_value=reply), at_eof=lambda: False)
        self.job.tcp_handler.sessions.append(TCPSession(number, agent.paw, reader, writer))


class Messages(Feed):
    """What a contact finds at the web service it shares with its agents."""

    async def fill(self):
        async def beacons():
            return copy.deepcopy([*ODD, *_with_odd_values(_beacon('example')), _beacon('good')])

        agent = await self.beacon(**_beacon('example'))
        link = Link(command='bHM=', paw=agent.paw, ability=Ability(ability_id='example'), executor=Executor('sh', 'linux'))
        agent.links.append(link)  # only the results of a known link are kept
        contact_svc = self.services['contact_svc']
        contact_svc._save = self.saved = mock.AsyncMock(side_effect=contact_svc._save)

        async def results():
            result = dict(id=link.id, output='', stderr='', exit_code='0', status='0', pid='1', agent_reported_time='2026-01-01T00:00:00Z')
            return [dict(paw='example', results=[values]) for values in _with_odd_values(result)] + [dict(paw='example', results=odd) for odd in ODD]

        async def uploads():
            name = BaseWorld.encode_string('file' + TEXT)
            parts = dict(kind='upload', upload_id='example', name=name, chunk='1', chunks='1')
            texts = [':'.join(map(str, values.values())) for values in _with_odd_values(parts)]
            return [(b'example', text, 'upload-example') for text in [*texts, 'upload']] + [(b'example', texts[0], 'upload'), (b'', 'upload:good:Z29vZA==:1:1', 'upload-good')]

        async def post(text, paw):
            self.turns += [paw] if paw == 'good' else []

        self.job.get_beacons, self.job.get_results, self.job.get_uploads = beacons, results, uploads
        self.job._post_instructions = post
        return len(await beacons()) + len(await results()) + len(await uploads()) - 2

    def served(self):
        saved = [name for _, _, names in os.walk('.') for name in names if name.startswith('good')]
        return len(self.turns) if saved and self.saved.await_count >= len(ODD) else 0  # odd results got as far as the files


class Files(Feed):
    async def fill(self):
        item = dict(id='example', name='example', description='example', tactic='example', technique_id='T1', technique_name='example',
                    executors=[dict(platform='linux', name='sh', command='ls')], requirements=[], privilege='', repeatable=False, singleton=False, buckets=['example'])
        contents = [yaml.safe_dump(content) for content in [*ODD, *([values] for values in _with_odd_values(item))]] + ['[', 'a: %s: b' % TEXT, '\0']
        first = Path('data/abilities')
        odd, last = first / TEXT[:2], first / TEXT[:2] / 'last'  # a folder is read before the folders in it
        last.mkdir(parents=True)
        for number, content in enumerate(contents):
            (first / ('%d.yml' % number)).write_text(content)
        for name in ('x].yml', 'x].txt'):
            (odd / name).write_text(TEXT)
        for folder in (first, odd):  # the last two cannot be looked at
            for name, target in (('gone.yml', 'nowhere'), ('itself.yml', 'itself.yml'), ('through.yml', (first / '0.yml').absolute() / 'x')):
                (folder / name).symlink_to(target)
        (last / 'good.yml').write_text(yaml.safe_dump([dict(item, id='good')]))
        load = self.services['data_svc'].load_ability_file

        async def watched(filename, access):
            await load(filename=filename, access=access)
            self.turns += [ability for ability in self.services['data_svc'].ram['abilities'] if ability.ability_id == 'good' == Path(filename).stem]

        self.services['data_svc'].load_ability_file = watched
        return len(contents) + 8


JOBS = _find_jobs()
FEEDS = {
    'app_svc.run_scheduler': Schedules,
    'app_svc.start_sniffer_untrusted_agents': Agents,
    'app_svc.watch_ability_files': Files,
    'contact_gist.gist_operation_loop': Messages,
    'contact_slack.slack_operation_loop': Messages,
    'contact_tcp.operation_loop': Sessions,
}


@contextmanager
def _log_of_the_server(level):
    """Sets up the log as the server does, for loggers that are made after that, and undoes it."""
    with mock.patch.multiple(logging.root, handlers=[], level=logging.root.level), \
            mock.patch.object(logging.root.manager, 'loggerDict', {}), mock.patch.dict(os.environ, COLUMNS='500'):
        os.environ.pop('NO_COLOR', None)
        server.setup_logger(getattr(logging, level))
        assert [type(handler) for handler in logging.root.handlers] == [RichHandler]
        try:
            yield
        finally:
            logging.captureWarnings(False)


@pytest.fixture
def job_services(tmp_path, monkeypatch):
    """The services that the jobs use, in an empty folder and with the shipped settings. Events go nowhere."""
    async def fire_event(exchange=None, queue=None, **values):
        json.dumps(values)

    def _job_services():
        AppService(None)
        DataService()
        ContactService()
        FileSvc()
        LearningService()
        RestService()
        BaseService.get_service('data_svc').ram['obfuscators'].append(
            Obfuscator(name='plain-text', description='', module='app.obfuscators.plain_text'))
        return {**BaseService.get_services(), 'event_svc': SimpleNamespace(fire_event=fire_event)}

    services = {}
    monkeypatch.setattr(BaseService, '_services', services)
    encryptor = functools.cache(functools.partial(FileSvc._get_encryptor, BaseWorld))  # to make the key takes long
    monkeypatch.setattr(FileSvc, '_get_encryptor', lambda file_svc: encryptor())
    folders = (tmp_path / str(number) for number in itertools.count())

    def make():
        folder = next(folders)
        folder.mkdir()
        monkeypatch.chdir(folder)
        config = {name: BaseWorld.strip_yml(ROOT / 'conf' / file_name)[0]
                  for name, file_name in dict(main='default.yml', agents='agents.yml', payloads='payloads.yml').items()}
        config['main'].update(exfil_dir=str(folder / 'exfil'))
        monkeypatch.setattr(BaseWorld, '_app_configuration', config)
        services.update(_job_services())
        return services

    return make


@pytest.fixture
def run_job(job_services):
    """Runs a job for some rounds without waiting between them -> (items that are not good, their feed, how it ended). A setting
    with an odd value gets its own value back after these rounds, and as many follow."""
    def _run_job(name, level, feed_class, setting=None, odd=None):
        async def sleep(seconds, *args):
            nonlocal rounds, pauses
            if asyncio.current_task() is task:
                rounds, pauses = rounds + bool(seconds), 0 if seconds else pauses + 1
                assert pauses < MOST_PAUSES, 'The job does not wait between its rounds'
                for _ in range(TURNS if seconds else 0):
                    await real_sleep(0)
                if setting and rounds == ROUNDS:
                    _set(setting, right)
                elif rounds > (2 * ROUNDS if setting else ROUNDS):
                    raise asyncio.CancelledError
            await real_sleep(0)

        def get_config(prop=None, name=None):
            if in_job.get() and prop:
                feed.settings.add((name or 'main', prop))
            return real_config(prop, name)

        async def do_job(work):
            in_job.set(True)  # here and in each task that the job starts, for example one for the commands of an agent
            await work

        async def run():
            nonlocal task, feed, right
            services = job_services()
            module, class_name, method = JOBS[name]
            cls = getattr(importlib.import_module(module), class_name)
            job = services['app_svc'] if cls is AppService else cls(services)
            feed = feed_class(services, job)
            count = await feed.fill()
            if setting:
                right = real_config(setting[1], setting[0])
                _set(setting, odd)
            with mock.patch('asyncio.sleep', sleep), mock.patch('time.sleep'), mock.patch.object(BaseWorld, 'get_config', staticmethod(get_config)), \
                    mock.patch.object(Operation, 'run', lambda operation, services: feed.run_operation(operation, services)), \
                    mock.patch.object(Traceback, 'from_exception', return_value=Text()):  # to draw them takes long
                task = asyncio.get_running_loop().create_task(do_job(getattr(job, method)()))
                await asyncio.wait([task])
                await asyncio.gather(*(asyncio.all_tasks() - {asyncio.current_task()}), return_exceptions=True)
            return count, feed, None if task.cancelled() else task.exception() or 'it returned'

        in_job = ContextVar('in_job', default=False)
        rounds, pauses, task, feed, right, real_sleep, real_config = 0, 0, None, None, None, asyncio.sleep, BaseWorld.get_config
        loop = asyncio.new_event_loop()
        try:
            with _log_of_the_server(level):
                return loop.run_until_complete(run())
        finally:
            loop.close()

    return _run_job


class TestSharedJobs:
    def test_each_job_has_a_feed(self):
        """The count is that of today or higher."""
        assert set(JOBS) == set(FEEDS) and len(JOBS) >= 6

    @pytest.mark.parametrize('name, level', itertools.product(JOBS, LEVELS))
    def test_a_job_serves_the_others_whatever_one_item_holds(self, run_job, name, level):
        count, feed, end = run_job(name, level, FEEDS[name])
        assert count >= 35
        assert end is None, 'The job ended: %r' % end
        assert feed.served() >= ROUNDS

    def test_a_job_goes_on_whatever_a_setting_holds(self, run_job, monkeypatch):
        """Also when a settings file holds nothing. The count is that of today or higher."""
        monkeypatch.setitem(globals(), 'ODD', ODD[:1])  # the items are odd enough in the test above
        settings = [(name, setting) for name in JOBS for setting in sorted(run_job(name, 'CRITICAL', FEEDS[name])[1].settings)]
        assert len(settings) >= 17
        files = {(name, (file_name, None)) for name, (file_name, _) in settings if file_name != 'main'}  # no server starts with an empty one
        assert len(files) >= 4, files
        ended = {}
        for (name, setting), odd in [*itertools.product(settings, ODD_SETTINGS), *itertools.product(files, (None, {}))]:
            _, feed, end = run_job(name, 'CRITICAL', FEEDS[name], setting, odd)
            if end or feed.served() < ROUNDS:
                ended['%s, %s = %.20r' % (name, setting, odd)] = end or 'it serves nobody any more'
        assert ended == {}

    @pytest.mark.parametrize('level', LEVELS)
    def test_a_schedule_that_cannot_be_used_is_skipped_and_logged(self, run_job, capsys, level):
        _, feed, end = run_job('app_svc.run_scheduler', level, UnusableSchedule)
        assert end is None and feed.served() >= ROUNDS
        assert 'The schedule %s could not be run and was skipped' % TEXT in capsys.readouterr().out


class TestServerLog:
    def test_a_line_is_printed_as_it_is(self, capsys):
        text = '%s [red] :warning: [@click=x]y \\[b]' % TEXT
        with _log_of_the_server('INFO'):
            logging.getLogger('example').warning('Read %s', text)
        assert 'Read %s' % text in capsys.readouterr().out

    def test_the_lines_with_colors_of_their_own_are_printed_in_color(self):
        """The count is that of today or higher."""
        calls = [node for node in ast.walk(ast.parse((ROOT / 'server.py').read_text(encoding='utf-8')))
                 if isinstance(node, ast.Call) and ast.unparse(node.func).startswith('logging.') and '[/' in ast.unparse(node)]
        assert len(calls) >= 6
        assert [ast.unparse(call) for call in calls if 'extra=COLORED' not in ast.unparse(call)] == []
        assert server.COLORED == dict(markup=True)
