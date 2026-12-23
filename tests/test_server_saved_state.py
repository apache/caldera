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

"""Whenever the server ends, its next start finds all that was saved.

run_tasks of server.py starts and stops here with the real services that load and save. Stand-ins take the place of
what opens a port. The moments to end it at are the calls that the app makes meanwhile. They are found by watching it,
so a new step of the start or the stop is tested without a change here. A fresh start (--fresh) is watched the same way: at
any moment, each file is still there or in a complete backup.

The settings in conf/ are covered by tests/utility/test_config_files.py.
"""

import ast
import asyncio
import inspect
import shutil
import signal
import sys
import tarfile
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
from app.objects.c_schedule import Schedule
from app.objects.c_source import Source
from app.objects.secondclass.c_fact import Fact
from app.objects.secondclass.c_relationship import Relationship
from app.objects.secondclass.c_rule import Rule
from app.service.app_svc import AppService
from app.service.contact_svc import ContactService
from app.service.data_svc import DataService
from app.service.file_svc import FileSvc
from app.service.knowledge_svc import KnowledgeService
from app.utility.base_knowledge_svc import BaseKnowledgeService
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld
from app.utility.rule_set import RuleAction

ROOT = Path(server.__file__).resolve().parent
SIGNALS = (signal.SIGINT, signal.SIGTERM)
SETTINGS = dict(main='default', agents='agents', payloads='payloads')
NAMES = ('one', 'two', 'three')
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

    async def _save_objects(self):
        data_svc, knowledge_svc = self._services()
        add = {Fact: knowledge_svc.add_fact, Relationship: knowledge_svc.add_relationship, Rule: knowledge_svc.add_rule}
        for name in NAMES:
            for obj in _objects(name):
                await add.get(type(obj), data_svc.store)(obj)
        await data_svc.save_state()
        await knowledge_svc.save_state()

    async def _load(self):
        data_svc, knowledge_svc = self._services()
        await data_svc.restore_state()
        await knowledge_svc.restore_state()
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

    def lost(self):
        """What a start of the server no longer finds."""
        try:
            return sorted(self.expected - self.found())
        except (Exception, SystemExit) as error:
            return ['it does not start: %r' % error]

    def run(self, watch=None, files=None, first_call=None):
        """Starts the server with the saved state and stops it when it is ready. watch is told each call of the app. first_call
        is what comes in as soon as the contacts listen."""
        def stop_when_ready():
            self.was_ready = True
            asyncio.get_event_loop().call_soon(signal.raise_signal, signal.SIGTERM)

        self.was_ready = False
        self.write_files(self.files if files is None else files)
        data_svc, knowledge_svc = self._services()
        app_svc = AppService(web.Application())
        ContactService()
        self.monkeypatch.setattr(AppService, 'register_contacts', mock.AsyncMock(side_effect=first_call))
        for name, value in dict(data_svc=data_svc, knowledge_svc=knowledge_svc, app_svc=app_svc, print_rich_banner=stop_when_ready,
                                auth_svc=mock.Mock(set_login_handlers=mock.AsyncMock()), start_server=mock.AsyncMock(),
                                event_svc=BaseService.get_service('event_svc'), learning_svc=mock.Mock(build_model=mock.AsyncMock()),
                                RestApi=mock.Mock(return_value=mock.Mock(enable=mock.AsyncMock())),
                                args=SimpleNamespace(environment='default', plugins=[])).items():
            self.monkeypatch.setattr(server, name, value, raising=False)
        try:
            with self._watched(watch):
                server.run_tasks(app_svc.get_services())
        except KeyboardInterrupt:  # before the server is prepared for it, or once more after it has stopped
            pass

    def start_afresh(self, watch=None):
        """What server.py does for --fresh before it starts the server."""
        data_svc, knowledge_svc = self._services()
        with self._watched(watch):
            self._do(data_svc.destroy)
            self._do(knowledge_svc.destroy)

    @staticmethod
    @contextmanager
    def _watched(watch):
        """Meanwhile, watch is told each call of the app."""
        def tell(frame, event, called):
            if event != 'return' and frame.f_code.co_filename.startswith(str(ROOT)) and frame.f_code.co_filename != __file__:
                watch('%s %s' % (frame.f_code.co_qualname, getattr(called, '__qualname__', '')))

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

    @pytest.mark.parametrize('name', ['object_store', 'fact_store'])
    def test_a_state_with_another_encryption_key_stays(self, caplog, saved_server, name):
        """The server ends and says what to do."""
        other_key = b'%encrypted%' + Fernet(Fernet.generate_key()).encrypt(b'saved')
        files = {path: other_key if path.name == name else content for path, content in saved_server.files.items()}
        with pytest.raises(SystemExit) as end:
            saved_server.run(files=files)
        assert end.value.code == 1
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
            app_svc.note_commands_given()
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
        """The signal comes when the app makes the call for the first or for the last time. During the normal stop at
        the end it is a second signal."""
        problems, sent, signals = {}, [], cycle(SIGNALS)
        for moment, times in moments.items():
            for number in {1, times}:
                saved_server.run(_signal_at(moment, number, next(signals), sent))
                lost = saved_server.lost()
                if lost:
                    problems[moment, number] = lost
        assert problems == {}
        assert set(sent) == set(moments)

    def test_a_kill_at_any_moment_loses_nothing(self, saved_server):
        """The files that are there at each call are those that a kill at this moment would leave."""
        def watch(call):
            files = {path: content for path, content in saved_server.read_files().items() if path.parent.name == 'data'}
            if not states or files != states[-1][1]:
                states.append((call, files))

        states, problems = [], {}
        saved_server.run(watch)
        assert len(states) >= 5
        for moment, files in states:
            saved_server.write_files(files)
            lost = saved_server.lost()
            if lost:
                problems[moment] = lost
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
    @pytest.fixture
    def all_files(self, saved_server):
        """The files of a server that ended while it saved its state, with one more in each folder that data/ has."""
        files = {}
        saved_server.run(lambda call: files.update(saved_server.read_files()))
        assert len(files) > len(saved_server.files)  # among them those that are there only while it saves
        folders = [path for path in (ROOT / 'data').iterdir() if path.is_dir() and path.name != 'backup']
        assert len(folders) >= 7
        files.update({saved_server.folder / 'data' / path.name / 'of a user.txt': path.name.encode() for path in folders})
        files = {path: content for path, content in files.items() if path.parts[len(saved_server.folder.parts)] == 'data'}
        saved_server.write_files(files)
        return files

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
        started = {node.args[0].func.attr for node in ast.walk(ast.parse(inspect.getsource(server.run_tasks)))
                   if isinstance(node, ast.Call) and ast.unparse(node.func) == 'loop.create_task'}
        found, jobs = {}, started - {'validate_requirements'}  # that one only checks the installed programs

        def watch(call):
            name = call.split()[0].split('.')[-1]
            if name in jobs | {'teardown'}:
                found.setdefault(name, {(kind, obj.unique) for kind, objects in BaseService.get_service('data_svc').ram.items()
                                        for obj in objects})
        saved_server.run(watch)
        ready = found.pop('teardown')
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
