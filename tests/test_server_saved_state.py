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

"""Whenever the server ends, its next start finds all that was saved. If it was stopped, the next start also finds what is new
since then, and a second signal only ends the waiting.

run_tasks of server.py starts and stops here with the real services that load and save. Stand-ins take the place of
what opens a port. The moments to end it at are the calls that the app makes meanwhile. They are found by watching it,
so a new step of the start or the stop is tested without a change here. A fresh start (--fresh) is watched the same way: at
any moment, each file is still there or in a complete backup.

The settings in conf/ are covered by tests/utility/test_config_files.py.
"""

import ast
import asyncio
import gc
import inspect
import json
import os
import pickle
import re
import shutil
import signal
import sys
import tarfile
import threading
import time
import weakref
from collections import Counter
from contextlib import contextmanager, suppress
from datetime import datetime
from itertools import cycle
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest
from aiohttp import web
from cryptography.fernet import Fernet

import server
from app.objects.c_ability import Ability
from app.objects.c_adversary import Adversary
from app.objects.c_agent import Agent
from app.objects.c_objective import Objective
from app.objects.c_operation import Operation
from app.objects.c_planner import Planner
from app.objects.c_plugin import Plugin
from app.objects.c_schedule import Schedule
from app.objects.c_source import Source
from app.objects.secondclass.c_fact import Fact
from app.objects.secondclass.c_relationship import Relationship
from app.objects.secondclass.c_rule import Rule
from app.service.app_svc import AppService
from app.service.contact_svc import ContactService
from app.service.data_svc import DataService, OWNER_STORE, SERVED_AGENTS
from app.service.file_svc import FileSvc
from app.service.knowledge_svc import KnowledgeService
from app.utility.base_knowledge_svc import BaseKnowledgeService
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld
from app.utility.rule_set import RuleAction
from tests.watched_swaps import watched_swaps

ROOT = Path(server.__file__).resolve().parent
SIGNALS = (signal.SIGINT, signal.SIGTERM)
SETTINGS = dict(main='default', agents='agents', payloads='payloads')
NAMES = ('one', 'two', 'three')
NEW = ('new', 'newest')  # the names of the objects that a running server gets
COMPREHENSION = re.compile(r'(\.<locals>)?\.<(list|dict|set)comp>')  # before Python 3.12 one has a name of its own
SWAP = re.compile(r'(?<!def )(?:os\.replace|put_in_place)\(')  # what puts a file in the place of another one
PATIENCE = 20  # seconds, after which a test goes on that would have to wait forever
MADE_AT_EACH_START = {'plugins', 'obfuscators', 'data_encoders'}  # kinds of objects that need not be saved


def _objects(name):
    """One object of each kind that a server saves."""
    fact = Fact(trait=name, value=name)
    operation = Operation(id=name, name=name, adversary=Adversary(name=name), planner=Planner(name=name))
    operation.objective = Objective(name=name)
    operation.set_start_details()
    operation.state = operation.States.PAUSED.value
    return [Agent(paw=name), operation, Ability(ability_id=name, name=name), Adversary(name=name, adversary_id=name),
            Objective(id=name, name=name), Planner(name=name, planner_id=name), Source(name=name, id=name),
            Schedule('0 0 1 1 *', operation, id=name),
            fact, Relationship(source=fact, edge=name), Rule(action=RuleAction.DENY, trait=name)]


class AtTheEnd:
    """Does its work when Python removes it."""

    def __init__(self, work):
        self.work = work

    def __del__(self):
        self.work()


def _in_a_clean_up(work):
    AtTheEnd(work)


def _in_a_weak_reference(work):
    target = AtTheEnd(lambda: None)
    reference = weakref.ref(target, lambda _: work())
    del target
    assert reference() is None


def _in_code_that_catches_all(work):
    with suppress(BaseException):
        work()


PLACES_THAT_LOSE_ERRORS = (_in_a_clean_up, _in_a_weak_reference, _in_code_that_catches_all)


class SavedServer:
    """A server with a saved state in this folder, which is the current one."""

    def __init__(self, folder, monkeypatch):
        self.folder, self.monkeypatch = folder, monkeypatch
        monkeypatch.setattr(FileSvc, '_get_encryptor', mock.Mock(return_value=FileSvc().encryptor))  # each takes a second
        self._do(self._save_objects)
        self.files = self.read_files()
        self.expected = self.found()
        self.new = Counter()  # what the server got in the last run
        self.exit_code = 0  # of the last run

    @staticmethod
    def _do(work, *args):
        loop = asyncio.new_event_loop()
        try:
            return loop.run_until_complete(work(*args))
        finally:
            loop.close()

    def _services(self):
        """New services, as in a new process."""
        BaseService._services.clear()
        BaseService._services['event_svc'] = mock.Mock(fire_event=mock.AsyncMock())
        services = DataService(), KnowledgeService()
        FileSvc()
        return services

    @staticmethod
    async def _add_objects(name):
        data_svc, knowledge_svc = BaseService.get_service('data_svc'), BaseService.get_service('knowledge_svc')
        add = {Fact: knowledge_svc.add_fact, Relationship: knowledge_svc.add_relationship, Rule: knowledge_svc.add_rule}
        for obj in _objects(name):
            await add.get(type(obj), data_svc.store)(obj)

    async def _save_objects(self):
        data_svc, knowledge_svc = self._services()
        for name in NAMES:
            await self._add_objects(name)
        await data_svc.save_state()
        await knowledge_svc.save_state()

    async def _load(self):
        data_svc, knowledge_svc = self._services()
        await data_svc.restore_state()
        await knowledge_svc.restore_state()
        return await self._in_memory()

    @staticmethod
    async def _in_memory():
        data_svc, knowledge_svc = BaseService.get_service('data_svc'), BaseService.get_service('knowledge_svc')
        found = Counter((kind, obj.unique) for kind, objects in data_svc.ram.items() for obj in objects)
        found.update(('facts', fact.unique) for fact in await knowledge_svc.get_facts({}))
        found.update(('relationships', relationship.edge) for relationship in await knowledge_svc.get_relationships({}))
        found.update(('rules', rule.trait) for rule in await knowledge_svc.get_rules({}))
        return found

    def read_files(self):
        return {path: path.read_bytes() for path in self.folder.rglob('*') if path.is_file()}

    def write_files(self, files):
        for path in self.folder.iterdir():
            shutil.rmtree(path)
        for path, content in files.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)

    def found(self):
        """What a start of the server finds."""
        return self._do(self._load)

    def lost(self, new=None):
        """What a start of the server no longer finds of what was saved before the last run, and of what is new since then."""
        try:
            return sorted(self.expected + (new or Counter()) - self.found())
        except (Exception, SystemExit) as error:
            return ['it does not start: %r' % error]

    async def _use(self, in_request):
        """New objects come to the running server. Then a request that has waited for something saves the state, while other
        tasks wait for it, as in the web server. More objects come, and the server is stopped."""
        async def request():
            await asyncio.sleep(0)
            in_request()
            await BaseService.get_service('app_svc').save_state()

        async def wait_for(work):
            await asyncio.get_running_loop().create_task(work)

        for name in NEW:
            before = await self._in_memory()
            await self._add_objects(name)
            self.new += await self._in_memory() - before
            if name != NEW[-1]:
                await wait_for(wait_for(wait_for(request())))
        asyncio.get_running_loop().call_soon(signal.raise_signal, signal.SIGTERM)

    def run(self, watch=None, files=None, everywhere=False, in_request=lambda: None, first_call=None):
        """Starts the server with the saved state, uses it and stops it. watch is told each call of the app, with everywhere also
        the calls of the libraries. first_call is what comes in as soon as the contacts listen, in_request is called in a request.
        -> Whether the server ended by itself, not by a signal that nobody handled"""
        def use():
            self.was_ready = True
            tasks.append(asyncio.get_event_loop().create_task(self._use(in_request)))

        self.was_ready = False
        self.write_files(self.files if files is None else files)
        self.new, self.exit_code, tasks = Counter(), 0, []
        data_svc, knowledge_svc = self._services()
        app_svc = AppService(web.Application())
        ContactService()
        self.monkeypatch.setattr(AppService, 'register_contacts', mock.AsyncMock(side_effect=first_call))
        for name, value in dict(data_svc=data_svc, knowledge_svc=knowledge_svc, app_svc=app_svc, print_rich_banner=use,
                                auth_svc=mock.Mock(set_login_handlers=mock.AsyncMock()), start_server=mock.AsyncMock(),
                                event_svc=BaseService.get_service('event_svc'), learning_svc=mock.Mock(build_model=mock.AsyncMock()),
                                RestApi=mock.Mock(return_value=mock.Mock(enable=mock.AsyncMock())),
                                args=SimpleNamespace(environment='default', plugins=[])).items():
            self.monkeypatch.setattr(server, name, value, raising=False)
        try:
            with self._watched(watch, everywhere):
                server.run_tasks(app_svc.get_services())
            return True
        except SystemExit as error:
            self.exit_code = error.code
            return True
        except KeyboardInterrupt:  # before the server is prepared for it, or once more after it has stopped
            return False

    def start_afresh(self, watch=None):
        """What server.py does for --fresh before it starts the server."""
        data_svc, knowledge_svc = self._services()
        with self._watched(watch):
            self._do(data_svc.destroy)
            self._do(knowledge_svc.destroy)

    @staticmethod
    @contextmanager
    def _watched(watch, everywhere=False):
        """Meanwhile, watch is told each call of the app, with everywhere also the calls of the libraries."""
        def tell(frame, event, called):
            if event != 'return' and frame.f_code.co_filename != __file__ and (everywhere or frame.f_code.co_filename.startswith(str(ROOT))):
                name = COMPREHENSION.sub('', frame.f_code.co_qualname)
                watch('%s %s' % (name, getattr(called, '__qualname__', '')))

        sys.setprofile(watch and tell)
        try:
            yield
        finally:
            sys.setprofile(None)

    def backups(self):
        """The files in each complete backup."""
        found = {}
        for path in (self.folder / 'data' / 'backup').glob('*'):
            try:
                with tarfile.open(path) as tarball:
                    found[path.name] = {self.folder / member.name: tarball.extractfile(member).read()
                                        for member in tarball if member.isfile()}
            except (tarfile.TarError, EOFError):  # not complete
                pass
        return found


@pytest.fixture(scope='module')
def saved_server(tmp_path_factory):
    """A SavedServer in a new folder. Everything it changes in this process is put back."""
    def interrupt(*args):
        raise KeyboardInterrupt

    config = {name: BaseWorld.strip_yml(ROOT / 'conf' / (file + '.yml'))[0] for name, file in SETTINGS.items()}
    config['main'].update(exfil_dir='exfil', reports_dir='reports', requirements={})
    policy, handlers = asyncio.get_event_loop_policy(), {signum: signal.getsignal(signum) for signum in SIGNALS}
    folder = tmp_path_factory.mktemp('server')
    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.chdir(folder)
        monkeypatch.setattr(BaseService, '_services', {})
        monkeypatch.setattr(BaseWorld, '_app_configuration', config)
        for name in ('conf', 'data'):
            (folder / name).mkdir()
        for file in SETTINGS.values():
            (folder / 'conf' / (file + '.yml')).write_text('saved settings')
        asyncio.set_event_loop_policy(type(policy)())
        for signum in SIGNALS:
            signal.signal(signum, interrupt)
        try:
            yield SavedServer(folder, monkeypatch)
        finally:
            for signum, handler in handlers.items():
                signal.signal(signum, handler)
            asyncio.set_event_loop_policy(policy)
    gc.collect()  # a task that a signal ended is logged when it is collected: not in the tests of another file


@pytest.fixture(scope='module')
def moments(saved_server):
    """The different calls that the app makes in a start and a stop, and how often it makes each."""
    calls = []
    saved_server.run(calls.append)
    return Counter(calls)


def _signal_at(moment, number, signum, sent, place=lambda work: work()):
    """Sends the signal, from the given place, when the app makes this call for that time, and adds the call to sent."""
    def watch(call):
        nonlocal number
        if call == moment:
            number -= 1
            if number == 0:
                sent.append(call)
                place(lambda: signal.raise_signal(signum))
    return watch


class TestStopWhileLoading:
    @pytest.mark.parametrize('signum', SIGNALS, ids=lambda signum: signum.name)
    @pytest.mark.parametrize('service, name', [(DataService, 'store'), (BaseKnowledgeService, '_add_fact')], ids=['objects', 'facts'])
    def test_the_files_stay_as_they_are(self, monkeypatch, saved_server, service, name, signum):
        """The server is stopped when it has loaded one of the objects or facts."""
        loaded, method = [], getattr(service, name)

        async def load(self, *args, **kwargs):
            if loaded:
                signal.raise_signal(signum)
            loaded.append(await method(self, *args, **kwargs))

        with monkeypatch.context() as patch:
            patch.setattr(service, name, load)
            saved_server.run()
        assert len(loaded) == 1
        assert saved_server.read_files() == saved_server.files

    @pytest.mark.parametrize('signum', SIGNALS, ids=lambda signum: signum.name)
    def test_a_first_start_leaves_no_state(self, saved_server, signum):
        """There is nothing to load yet. The next start is a first start again."""
        settings = {path: content for path, content in saved_server.files.items() if path.parent.name == 'conf'}
        files, sent = {**settings, saved_server.folder / 'data' / '.gitkeep': b''}, []
        saved_server.run(_signal_at('DataService.restore_state ', 1, signum, sent), files)
        assert sent
        assert saved_server.read_files() == files

    def test_a_state_that_cannot_be_loaded_stays(self, saved_server):
        """The server ends with the error."""
        broken = {path: b'broken' if path.name == 'fact_store' else content for path, content in saved_server.files.items()}
        with pytest.raises(Exception, match='pickle|load key|unpickling'):
            saved_server.run(files=broken)
        assert saved_server.read_files() == broken

    def test_the_facts_that_an_older_version_saved_are_loaded(self, saved_server):
        """Version 5.3.0 restores each part of the facts as a list and saves it like that when it ends, the constraints too."""
        path, file_svc = saved_server.folder / 'data' / 'fact_store', FileSvc()
        saved_server.write_files(saved_server.files)
        parts = pickle.loads(file_svc._read(path))
        file_svc._save(path, pickle.dumps({name: list(content) for name, content in parts.items()}))
        assert not parts['constraints'] and len(parts) >= 4
        assert saved_server.run(files=saved_server.read_files())
        assert saved_server.exit_code == 0
        assert saved_server.lost(saved_server.new) == []

    @pytest.mark.parametrize('name', ['object_store', 'fact_store'])
    def test_a_state_with_another_encryption_key_stays(self, caplog, saved_server, name):
        """The server ends and says what to do."""
        other_key = b'%encrypted%' + Fernet(Fernet.generate_key()).encrypt(b'saved')
        files = {path: other_key if path.name == name else content for path, content in saved_server.files.items()}
        saved_server.run(files=files)
        assert saved_server.exit_code == 1
        assert '--fresh' in caplog.text
        assert saved_server.read_files() == files


class TestIgnoredSignal:
    def test_ctrl_c_does_not_stop_a_server_in_the_background_of_a_script(self, saved_server):
        handler = signal.signal(signal.SIGINT, signal.SIG_IGN)
        try:
            saved_server.run()
            assert signal.getsignal(signal.SIGINT) == signal.SIG_IGN
        finally:
            signal.signal(signal.SIGINT, handler)


class TestOneSignal:
    @pytest.mark.parametrize('moment', [None, 'DataService.restore_state '], ids=['while it runs', 'while it loads'])
    def test_the_server_is_interrupted_once(self, monkeypatch, saved_server, moment):
        """The stop itself goes on without an interruption, as long as no other signal comes."""
        def run_forever(loop):
            try:
                real_run(loop)
            except KeyboardInterrupt:
                interrupted.append(True)
                raise

        real_run, interrupted, sent = asyncio.BaseEventLoop.run_forever, [], []
        with monkeypatch.context() as patch:
            patch.setattr(asyncio.BaseEventLoop, 'run_forever', run_forever)
            assert saved_server.run(moment and _signal_at(moment, 1, signal.SIGTERM, sent))
        assert bool(sent) == bool(moment)
        assert len(interrupted) == 1


class TestStopWhileSaving:
    def test_a_file_that_is_not_finished_replaces_nothing(self, monkeypatch, saved_server):
        """Every write ends halfway, as on a full disk."""
        def write_half(self, filename, content, encrypt=True):
            Path(filename).write_bytes(content[:len(content) // 2])
            raise OSError('mock error')

        with monkeypatch.context() as patch:
            patch.setattr(FileSvc, '_save', write_half)
            saved_server.run()
        assert saved_server.lost() == []
        assert saved_server.exit_code == 1  # what is new since the last save is lost

    def test_the_exit_code_tells_if_a_file_is_not_saved(self, monkeypatch, saved_server):
        """Each file that a stop writes ends halfway in turn. The server ends with an error, unless it is only a report."""
        def write(self, filename, content, encrypt=True):
            written.add(filename)
            if filename == broken:
                Path(filename).write_bytes(content[:len(content) // 2])
                raise OSError('mock error')
            real_save(self, filename, content, encrypt)

        real_save, broken, written, exit_codes = FileSvc._save, None, set(), {}
        with monkeypatch.context() as patch:
            patch.setattr(FileSvc, '_save', write)
            saved_server.run()
            assert saved_server.exit_code == 0
            for broken in sorted(written):
                saved_server.run()
                exit_codes[broken] = saved_server.exit_code
        assert exit_codes == {filename: int(filename.startswith('data/')) for filename in written}
        assert sorted(exit_codes.values(), reverse=True)[:3] == [1, 1, 0], exit_codes

    def test_a_saved_file_keeps_its_permissions(self, saved_server):
        saved_server.write_files(saved_server.files)
        stores = [path for path in saved_server.files if path.parent.name == 'data']
        with mock.patch.object(saved_server, 'write_files', lambda files: [path.chmod(0o600) for path in stores]):
            saved_server.run()
        assert stores and [path.stat().st_mode & 0o777 for path in stores] == [0o600] * len(stores)


class TestSaveWhileStarting:
    def test_a_save_at_any_moment_loses_nothing(self, saved_server, moments):
        """At each different call that the app makes in a start, something else asks to save the state and notes that an agent
        got a command. Until the saved state is loaded, the files stay as they are."""
        def watch(call):
            if call in asked or 'AppService.teardown ' in asked:
                return
            asked.append(call)
            if call == 'AppService.keep_state ':
                loaded.append(saved_server.read_files())
            app_svc = BaseService.get_service('app_svc')
            app_svc.note_commands_given(SimpleNamespace(unique='agent'), [SimpleNamespace(id='command')])
            with pytest.raises(StopIteration):  # it never waits for anything, so it needs no event loop
                app_svc.save_state().send(None)
            states.append((call, saved_server.read_files()))

        asked, loaded, states, problems = [], [], [], {}
        saved_server.run(watch)
        assert len(asked) >= 150, asked
        assert loaded == [saved_server.files]
        for moment, files in {frozenset(files.items()): (call, files) for call, files in states}.values():
            saved_server.write_files(files)
            lost = saved_server.lost()
            if lost:
                problems[moment] = lost
        assert problems == {}


class TestEndAtAnyMoment:
    """Nothing that was saved is lost, at whichever call of the app the server ends."""
    TWO_SIGNALS = 100

    def test_the_moments_are_found(self, saved_server, moments):
        """Each kind of object is saved, the watching sees about as many calls as today, and a normal start and stop loses
        nothing."""
        kinds = {kind for kind, _ in saved_server.expected}
        assert {*DataService().schema, *BaseKnowledgeService().schema} - kinds == {*MADE_AT_EACH_START, 'constraints'}
        assert len(saved_server.expected) == len(kinds) * len(NAMES)
        assert len(moments) >= 150, sorted(moments)
        for step in ('restore_state', 'save_state'):
            assert {'DataService.%s ' % step, 'KnowledgeService.%s ' % step} <= set(moments)
        saved_server.run()
        assert saved_server.lost() == []

    def test_the_facts_are_loaded_before_the_objects(self, moments):
        """Loading the objects records on the facts which team they belong to."""
        steps = list(moments)  # in the order of their first call
        assert steps.index('KnowledgeService.restore_state ') < steps.index('DataService.restore_state ')

    @pytest.mark.filterwarnings('ignore::pytest.PytestUnraisableExceptionWarning')  # Python drops one in a generator that ends
    def test_a_stop_at_any_moment_loses_nothing(self, saved_server, moments):
        """The signal comes when the app makes the call for the first or for the last time: in the start, in a request, or in the
        stop, where it is a second signal."""
        problems, sent, signals, not_ended = {}, [], cycle(SIGNALS), set()
        for moment, times in moments.items():
            for number in {1, times}:
                ended = saved_server.run(_signal_at(moment, number, next(signals), sent))
                lost = saved_server.lost(saved_server.new)
                if lost or saved_server.exit_code != 0:
                    problems[moment, number] = lost, saved_server.exit_code
                if not ended:
                    not_ended.add(moment)
        assert problems == {}
        assert set(sent) == set(moments)
        assert not_ended == {'BaseService.get_services ', 'run_tasks '}  # before run_tasks handles the signals

    def test_two_signals_lose_nothing(self, saved_server):
        """The first signal comes in a request, the second one at a call that is made after it, also by a library. The test takes
        TWO_SIGNALS of these calls, spread over all of them, and the last ones."""
        def two_signals(number):
            """-> Whether the server ended by itself, and how many calls it has made after the first signal. Its last calls come after it
            has stopped and no longer handles the signals: then one ends the process, and only what is saved counts."""
            def interrupt():
                calls.append('the first signal')
                signal.raise_signal(SIGNALS[number % 2])

            def watch(call):
                if calls:
                    calls.append(call)
                    if len(calls) == number:
                        has_stopped.append(signal.getsignal(signal.SIGINT) == before)
                        signal.raise_signal(SIGNALS[number % 2 - 1])

            calls, has_stopped, before = [], [], signal.getsignal(signal.SIGINT)
            return saved_server.run(watch, everywhere=True, in_request=interrupt) or any(has_stopped), len(calls)

        two_signals(0)  # the first time it makes more calls
        ended, count = two_signals(0)
        assert ended and count >= 500
        problems = {}
        for number in (*range(2, count, max(1, count // self.TWO_SIGNALS)), *range(count - 9, count)):
            ended, _ = two_signals(number)
            lost = saved_server.lost(saved_server.new)
            if lost or not ended or saved_server.exit_code != 0:
                problems[number] = ended, lost, saved_server.exit_code
        assert problems == {}

    def test_a_kill_at_any_moment_loses_nothing(self, saved_server):
        """The files that are there at each call are those that a kill at this moment would leave. An operation that is new since then is
        there only together with its facts and relationships: it does not store those of its fact source again."""
        def watch(call):
            files = {path: content for path, content in saved_server.read_files().items() if path.parent.name == 'data'}
            if not states or files != states[-1][1]:
                states.append((call, files))

        states, problems, with_new = [], {}, set()
        saved_server.run(watch)
        assert len(states) >= 5
        for moment, files in states:
            saved_server.write_files(files)
            lost, found = saved_server.lost(), saved_server.found()
            for name in NEW:
                missing = {('facts', Fact(name, name).unique), ('relationships', name)} - set(found)
                if ('operations', Operation(name, id=name).unique) in found:
                    with_new.add(name)
                    lost += missing
            if lost:
                problems[moment] = lost
        assert with_new == set(NEW)
        assert problems == {}

    @pytest.mark.filterwarnings('ignore::pytest.PytestUnraisableExceptionWarning')
    def test_a_stop_is_never_missed(self, monkeypatch, saved_server, moments):
        """The signal comes where Python or other code drops all errors. The server still stops, and does not get ready first."""
        monkeypatch.setattr(sys, 'unraisablehook', lambda _: None)
        problems, before_ready, signals, places = {}, [], cycle(SIGNALS), cycle(PLACES_THAT_LOSE_ERRORS)
        prepared = list(moments)[list(moments).index('run_tasks ') + 1:]
        for moment in prepared:
            sent, was_ready, place = [], [], next(places)

            def drop(work, was_ready=was_ready, place=place):
                was_ready.append(saved_server.was_ready)
                place(work)

            saved_server.run(_signal_at(moment, 1, next(signals), sent, drop))
            lost = saved_server.lost()
            if lost or not was_ready[0] and saved_server.was_ready:
                problems[moment, place.__name__] = lost or 'missed'
            before_ready += [moment for ready in was_ready if not ready]
        assert problems == {}
        assert len(before_ready) >= 80, before_ready


class TestFreshStart:
    @pytest.fixture(scope='class')
    def used(self, saved_server):
        """The files of a server that ended while it saved its state or the team of a file, with one more in each folder that data/
        has, and what took the place of another file until then."""
        def give_a_command():
            BaseService.get_service('app_svc').note_commands_given(SimpleNamespace(unique='agent'), [SimpleNamespace(id='command')])

        def note_and_replace(source, target):
            files.update(saved_server.read_files())
            replace_file(source, target)

        replace_file, folder, name = os.replace, saved_server.folder, 'data/sources/one.yml'  # of an object that was saved without a team
        files = {**saved_server.files, folder / name: b'{id: one, name: one}', folder / OWNER_STORE: json.dumps({name: 'RED'}).encode()}
        with mock.patch.object(os, 'replace', side_effect=note_and_replace) as replace, watched_swaps() as swaps:
            for in_request in (give_a_command, lambda: None):  # the second start finds what a kill has left of the first one
                saved_server.run(lambda call: files.update(saved_server.read_files()), dict(files), in_request=in_request)
        written_first = {folder / call.args[0] for call in replace.mock_calls}  # each of them then takes the place of another file
        assert written_first <= files.keys()
        assert len(written_first) >= sum(len(SWAP.findall(path.read_text(encoding='utf-8'))) for path in (ROOT / 'app').rglob('*.py')) >= 7
        folders = [path for path in (ROOT / 'data').iterdir() if path.is_dir() and path.name != 'backup']
        assert len(folders) >= 7
        files.update({folder / 'data' / path.name / 'of a user.txt': path.name.encode() for path in folders})
        return {path: content for path, content in files.items() if path.is_relative_to(folder / 'data')}, swaps

    @pytest.fixture(scope='class')
    def all_contents(self, used):
        return used[0]

    @pytest.fixture
    def all_files(self, saved_server, all_contents):
        saved_server.write_files(all_contents)
        return dict(all_contents)

    def test_the_disk_has_a_new_state_before_the_old_one_goes(self, used):
        """This holds for every file that is replaced, among them all that the server saves its state in."""
        assert {'data/object_store', 'data/fact_store', OWNER_STORE, SERVED_AGENTS} <= {path for path, _ in used[1]}
        assert {path for path, on_disk in used[1] if not on_disk} == set()

    def test_one_backup_holds_all_that_is_deleted(self, saved_server, all_files):
        saved_server.start_afresh()
        (backup,) = saved_server.backups().values()
        left = {path: content for path, content in saved_server.read_files().items() if path.parent.name != 'backup'}
        assert {**left, **backup} == all_files
        assert not left.keys() & backup.keys()
        assert {path.parent.name for path in left} == {'planners'}  # these stay, as they always did

    def test_each_backup_has_a_name_of_its_own(self, saved_server, all_files):
        """All are made in the same second."""
        with mock.patch('app.service.data_svc.datetime') as clock:
            clock.datetime.utcnow.return_value = datetime(2026, 1, 1)
            for number in range(1, 4):
                saved_server.start_afresh()
                assert len(saved_server.backups()) == number
                for path, content in all_files.items():
                    path.write_bytes(content)
        assert all(backup == saved_server.backups()['backup-20260101000000.tar.gz'] for backup in saved_server.backups().values())

    def test_a_failed_backup_deletes_nothing(self, saved_server, all_files):
        """It fails at each of the files in turn."""
        def add_or_fail(tarball, name):
            added.append(name)
            if len(added) == limit:
                raise OSError('mock error')
            add(tarball, name)

        add, to_back_up = tarfile.TarFile.add, [path for path in all_files if path.parent.name != 'planners']
        for number in range(1, len(to_back_up) + 1):
            added, limit = [], number
            with mock.patch.object(tarfile.TarFile, 'add', add_or_fail), pytest.raises(OSError, match='mock error'):
                saved_server.start_afresh()
            assert saved_server.read_files() == all_files

    def test_an_end_at_any_moment_loses_nothing(self, saved_server, all_files):
        """The files that are there at each call are those that a kill at this moment would leave."""
        def watch(call):
            files = {path: content for path, content in saved_server.read_files().items() if path.parent.name != 'backup'}
            gone = all_files.items() - files.items()
            if gone:
                gone_at.append(len(gone))
                kept = {item for backup in saved_server.backups().values() for item in backup.items()}
                if gone - kept:
                    problems[call] = sorted(path.name for path, _ in gone - kept)

        gone_at, problems = [], {}
        saved_server.start_afresh(watch)
        assert problems == {}
        assert len(set(gone_at)) >= 9  # it was watched while the files went one by one


class TestJobs:
    def test_the_jobs_find_what_the_start_makes(self, saved_server):
        """A job can work before the server is ready, for example on a schedule that is due at once."""
        [start] = [node for node in ast.walk(ast.parse(inspect.getsource(server.run_tasks))) if isinstance(node, ast.Try) and node.finalbody]
        started = {node.args[0].func.attr for step in start.body for node in ast.walk(step)
                   if isinstance(node, ast.Call) and ast.unparse(node.func) == 'run_in_background'}
        found, jobs = {}, started - {'validate_requirements'}  # that one only checks the installed programs

        def watch(call):
            name = call.split()[0].split('.')[-1]
            if name in jobs | {'teardown'}:
                found.setdefault(name, {(kind, obj.unique) for kind, objects in BaseService.get_service('data_svc').ram.items()
                                        for obj in objects})
        saved_server.run(watch)
        ready = found.pop('teardown') - set(saved_server.new)  # without what came to the running server
        assert jobs - found.keys() == {'build_model'}  # a stand-in here; it reads the abilities
        assert any(kind == 'obfuscators' for kind, _ in ready)
        assert {name: ready - objects for name, objects in found.items() if ready - objects} == {}

    def test_a_new_agent_is_served_while_the_server_starts(self, saved_server):
        """The contacts listen before the plugins are loaded. An agent gets its first abilities only when it is new."""
        async def call():
            agent = Agent(paw='new', platform='linux', executors=['sh'])
            await agent.bootstrap(BaseService.get_service('data_svc'))
            served.append(agent)

        served = []
        saved_server.run(first_call=call)
        assert len(served) == 1


class TestStopThatWaits:
    """The stop waits for the plugins, for the contacts, and in the end for the tasks that are left. None of them can keep the server
    from saving its state and from ending."""

    @staticmethod
    def _add(what, stop):
        """Adds two plugins, or a contact, to the running server. The plugins are stopped one after the other, all contacts at once."""
        if what == 'contact':
            BaseService.get_service('contact_svc').contacts.append(SimpleNamespace(name='slow', stop=stop))
        else:
            plugins = [Plugin(name=name, enabled=True) for name in ('slow', 'other')]
            for plugin in plugins:
                plugin._load_module = lambda: SimpleNamespace(destroy=stop)
            BaseService.get_service('data_svc').ram['plugins'].extend(plugins)

    @pytest.mark.parametrize('signum', SIGNALS, ids=lambda signum: signum.name)
    @pytest.mark.parametrize('blocks', [False, True], ids=['waits', 'blocks'])
    @pytest.mark.parametrize('what', ['plugin', 'contact'])
    def test_another_signal_ends_the_wait(self, monkeypatch, caplog, saved_server, what, blocks, signum):
        """Something never stops, and a user sends a signal each time. The log says what was not stopped."""
        async def stop(*args):
            threading.Timer(0.05, signal.pthread_kill, (threading.main_thread().ident, signum)).start()
            end = time.monotonic() + PATIENCE
            while time.monotonic() < end:
                if blocks:
                    time.sleep(0.01)
                else:
                    await asyncio.sleep(0.01)
            waited.append(what)

        waited = []
        monkeypatch.setattr('app.service.app_svc.PLUGIN_STOP_TIMEOUT', PATIENCE * 2)
        monkeypatch.setattr('app.service.contact_svc.STOP_TIMEOUT', PATIENCE * 2)
        assert saved_server.run(in_request=lambda: self._add(what, stop))
        assert waited == []
        assert saved_server.lost(saved_server.new) == []
        assert any('Failed to stop the' in record.getMessage() and what in record.getMessage() for record in caplog.records)

    @pytest.mark.parametrize('error', [SystemExit, KeyboardInterrupt, asyncio.CancelledError, OSError], ids=lambda error: error.__name__)
    @pytest.mark.parametrize('what', ['plugin', 'contact', 'task'])
    def test_an_error_while_it_stops(self, monkeypatch, caplog, saved_server, what, error):
        """The first plugin, contact or task ends with an error, or calls exit(). The next one takes longer to stop than the tasks get
        that are left when the state is saved."""
        async def stop(*args):
            stops.append(True)
            if len(stops) == 1:
                raise error('mock error')
            await asyncio.sleep(0.5)

        async def stop_at_the_end():
            try:
                await asyncio.Event().wait()
            finally:
                await stop()

        def add():
            if what == 'task':
                tasks.extend(asyncio.get_running_loop().create_task(stop_at_the_end()) for _ in range(2))
            else:
                for _ in range(1 if what == 'plugin' else 2):  # plugins come in twos
                    self._add(what, stop)

        stops, tasks = [], []
        monkeypatch.setattr(server, 'TASKS_STOP_TIMEOUT', 0.1)
        assert saved_server.run(in_request=add)
        assert len(stops) == 2
        assert saved_server.lost(saved_server.new) == []
        assert saved_server.exit_code == 0
        assert what == 'task' or any('Failed to stop' in record.getMessage() and 'slow' in record.getMessage() for record in caplog.records)

    def test_a_task_that_does_not_end(self, monkeypatch, saved_server):
        """The server ends without it, and without another signal."""
        async def stay():
            end = time.monotonic() + PATIENCE
            while time.monotonic() < end:
                try:
                    await asyncio.sleep(0.01)
                except asyncio.CancelledError:
                    cancelled.append(True)
            waited.append(True)

        waited, cancelled, tasks = [], [], []
        monkeypatch.setattr(server, 'TASKS_STOP_TIMEOUT', 0.1)
        assert saved_server.run(in_request=lambda: tasks.append(asyncio.get_running_loop().create_task(stay())))
        assert cancelled and not waited
        assert saved_server.lost(saved_server.new) == []

    @pytest.mark.parametrize('ignored', [False, True], ids=['handled', 'ignored'])
    def test_an_ignored_ctrl_c_stays_ignored(self, saved_server, ignored):
        """A shell script starts a program in the background with Ctrl+C ignored. It is not meant for the server then."""
        before = signal.signal(signal.SIGINT, signal.SIG_IGN) if ignored else signal.getsignal(signal.SIGINT)
        try:
            seen = []
            assert saved_server.run(in_request=lambda: seen.append(signal.getsignal(signal.SIGINT)))
            assert (seen == [signal.SIG_IGN]) == ignored
        finally:
            signal.signal(signal.SIGINT, before)
