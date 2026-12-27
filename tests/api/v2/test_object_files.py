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

"""Changing or deleting one object leaves the files and the content of all others as they are, whatever the ids look like.

The kinds of objects that have files, and the ways to change and delete them, come from the app: the routes of the v2 API
with an id, and the persist and delete methods of the rest service. A new one is tested without a change here. There is
an object for each sign that a new id may not have, because files of an earlier version and files written by hand can
have such ids. The tables hold what the app cannot tell:

- FILES: the content of a file of each kind.
- TEXTS: the field that a request changes, if it is not the name.
- CHANGED_BY_NAME: what a request changes that names the object by its name.
- BODIES: what a request sends besides that field, if it is not the content of the file.
- MOVED_BY: the change with which the file of an object gets another folder.

A server that is killed while it saves an object, or a full disk, leaves the file of the object whole. Whichever step of a
change fails, all is as it was, also a second file with the same id: a plugin can bring one for what a user has in `data`.
"""

import builtins
import errno
import glob
import inspect
import itertools
import json
import os
import re
import resource
import shutil
import string
import sys
from http import HTTPStatus
from pathlib import Path
from unittest import mock
from urllib.parse import quote

import pytest
import yaml
from aiohttp import web
from yarl import URL

from app.api.v2 import make_app
from app.api.v2.handlers.base_object_api import BaseObjectApi
from app.api.v2.managers.base_api_manager import BaseApiManager
from app.objects.c_ability import Ability
from app.objects.c_adversary import Adversary
from app.objects.c_objective import Objective
from app.objects.c_planner import Planner
from app.objects.c_plugin import Plugin
from app.objects.c_source import Source
from app.service.app_svc import AppService
from app.service.contact_svc import ContactService
from app.service.data_svc import OWNER_STORE, DataService
from app.service.event_svc import EventService
from app.service.file_svc import FileSvc
from app.service.knowledge_svc import KnowledgeService
from app.service.learning_svc import LearningService
from app.service.planning_svc import PlanningService
from app.service.rest_svc import RestService
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld

Access = BaseWorld.Access
CONF = os.path.join(os.path.dirname(os.path.abspath(inspect.getfile(BaseWorld))), '..', '..', 'conf')

TECHNIQUE = dict(tactic='discovery', technique_id='T1033', technique_name='discovery')
FILES = {
    'abilities': (Ability, dict(TECHNIQUE, platforms=dict(linux=dict(sh=dict(command='whoami'))))),
    'adversaries': (Adversary, dict(description='', atomic_ordering=[], objective='one')),
    'objectives': (Objective, dict(description='', goals=[])),
    'planners': (Planner, dict(description='', module='app.none', params={}, stopping_conditions=[dict(trait='c', value='d')])),
    'sources': (Source, dict(facts=[])),
}
TEXTS = {'planners': 'description'}  # planners are told apart by their name
CHANGED_BY_NAME = {'update_planner': dict(stopping_conditions=[dict(trait='a', value='b')])}
BODIES = {
    'PUT /abilities/{ability_id}': dict(TECHNIQUE, executors=[dict(name='sh', platform='linux', command='whoami')]),
    'PATCH /abilities/{ability_id}': {},
    'PATCH /adversaries/{adversary_id}': {},
    'PATCH /objectives/{id}': {},
    'PATCH /planners/{planner_id}': {},
    'PATCH /sources/{id}': {},
}

MOVED_BY = {'abilities': dict(tactic='collection')}
STEPS = ('mkdir', 'remove', 'rename', 'replace', 'rmdir', 'unlink')  # what changes a folder; what writes a file is below


def _plural(name):
    return name[:-1] + 'ies' if name.endswith('y') else name + 's'


def _is_new_id(object_id):
    return BaseApiManager._sanitize_id(object_id) == object_id


ROUTES = {'%s %s' % (route.method, route.resource.canonical): route.handler
          for route in make_app(mock.MagicMock()).router.routes()}
ID_PROPERTIES = {handler.__self__.ram_key: handler.__self__.id_property for handler in ROUTES.values()
                 if isinstance(getattr(handler, '__self__', None), BaseObjectApi)}
KINDS = {name[len('_load_'):] for name, _ in inspect.getmembers(DataService, inspect.isfunction)
         if name.startswith('_load_')} & set(ID_PROPERTIES)
WAYS = {route: route.split('/')[1] for route in ROUTES if re.fullmatch(r'(PUT|PATCH|DELETE) /\w+/{\w+}', route)}
WAYS.update({name: _plural(name.split('_', 1)[1]) for name, _ in inspect.getmembers(RestService, inspect.isfunction)
             if name.startswith(('delete_', 'persist_'))})
WAYS = {way: kind for way, kind in WAYS.items() if kind in KINDS}
WAYS_BY_NAME = {name: _plural(name.split('_', 1)[1]) for name, _ in inspect.getmembers(RestService, inspect.isfunction)
                if name.startswith('update_') and _plural(name.split('_', 1)[1]) in KINDS}  # they get the name of the object, not its id
SAVES = {way: kind for way, kind in {**WAYS, **WAYS_BY_NAME}.items() if not way.lower().startswith('delete')}

OF_THE_OTHER_TEAM = 'one'
NEW_IDS = ('one-2', 'o_ne', 'o-ne', 'o')  # also what is left of an old id when its sign is replaced or cut at
NAME_OF_ITS_FILE = 'own.yml'  # an id with the ending of the file, which has no second one
OLD_IDS = (*('o%sne' % sign for sign in string.punctuation + ' \u00e9' if not _is_new_id('o%sne' % sign)), 'o.yml', NAME_OF_ITS_FILE)
NOT_IN_A_ROUTE = {'{', '}'}  # aiohttp finds no route for a path with such a sign


class Stored:
    """The services, with an object of each kind for each id."""

    def __init__(self):
        self.app_svc = AppService(web.Application())
        self.data_svc = DataService()
        for service in (KnowledgeService, ContactService, FileSvc, LearningService, PlanningService):
            service()
        self.rest_svc = RestService()
        EventService().fire_event = mock.AsyncMock()
        self.access = (Access.RED, Access.APP)
        self.app_svc.add_service('auth_svc', mock.Mock(is_request_authenticated=mock.AsyncMock(return_value=True),
                                                       get_permissions=mock.AsyncMock(return_value=self.access)))
        self.app_svc.register_subapp('/api/v2', make_app(self.app_svc.get_services()))

    @staticmethod
    def text_field(kind):
        return TEXTS.get(kind, 'name')

    @staticmethod
    def path(kind, object_id):
        """An id with a slash cannot be the name of a file, so that file has another name."""
        folder = os.path.join('data', kind, FILES[kind][1].get('tactic', ''))
        return os.path.join(folder, object_id if object_id == NAME_OF_ITS_FILE else '%s.yml' % object_id.replace('/', ',,'))

    def text(self, kind, object_id):
        return next(getattr(obj, self.text_field(kind)) for obj in self.data_svc.ram[kind] if getattr(obj, ID_PROPERTIES[kind]) == object_id)

    async def seed(self, kinds, ids=(OF_THE_OTHER_TEAM, *NEW_IDS, *OLD_IDS)):
        for kind in kinds:
            for object_id in ids:
                path = self.path(kind, object_id)
                os.makedirs(os.path.dirname(path), exist_ok=True)
                content = dict(FILES[kind][1], id=object_id, name=object_id)
                content[self.text_field(kind)] = 'saved %s' % object_id
                with open(path, 'w') as f:
                    yaml.safe_dump([content] if kind == 'abilities' else content, f)
                await self.load(self.data_svc, kind, path, Access.BLUE if object_id == OF_THE_OTHER_TEAM else Access.RED)
        await self.data_svc.store(Objective(id='default', name='default'))

    @staticmethod
    async def load(data_svc, kind, path, access):
        if kind == 'abilities':
            await data_svc.load_ability_file(path, access)
        else:
            await data_svc.load_yaml_file(FILES[kind][0], path, access)

    def everything(self):
        """{(kind, id) or ('file', path): content} of all that is stored."""
        found = {}
        for path in glob.glob('data/**', recursive=True):
            if os.path.isfile(path):
                with open(path, 'rb') as f:
                    found['file', path] = f.read()
        for kind in KINDS:
            for obj in self.data_svc.ram[kind]:
                if obj.name != 'Everything Bagel':  # has the ids of all abilities
                    found[kind, getattr(obj, ID_PROPERTIES[kind])] = (str(obj.display), obj.access)
        return found

    def everything_in_order(self):
        """All files, with those that are hidden, and all objects as each start and each list has them. The list of teams can name a
        file that is not there: each start leaves it out."""
        files = {str(path): path.read_bytes() for path in Path().rglob('*') if path.is_file()}
        teams = {path: team for path, team in json.loads(files.pop(OWNER_STORE)).items() if os.path.exists(path)}
        return files, teams, {kind: [(str(obj.display), obj.access) for obj in self.data_svc.ram[kind]] for kind in sorted(KINDS)}

    @staticmethod
    async def texts_after_restart(kind):
        """(id, text) of the objects of this kind that a new start loads."""
        data_svc = DataService()
        for path in glob.glob('data/%s/**/*.yml' % kind, recursive=True):
            await Stored.load(data_svc, kind, path, Access.RED)
        found = sorted((getattr(obj, ID_PROPERTIES[kind]), getattr(obj, Stored.text_field(kind))) for obj in data_svc.ram[kind])
        return [entry for entry in found if entry[1] != 'Everything Bagel']

    async def request(self, client, way, kind, object_id, **more):
        """Change or delete one object, return whether that was accepted."""
        if way in WAYS_BY_NAME:
            await getattr(self.rest_svc, way)(dict(CHANGED_BY_NAME[way], name=object_id))
            return True
        body = dict(BODIES.get(way, FILES[kind][1]), **more)
        body[self.text_field(kind)] = 'changed %s' % object_id
        if ' ' not in way:
            data = {ID_PROPERTIES[kind]: object_id} if way.startswith('delete_') else dict(body, id=object_id)
            arguments = dict(access=self.access)
            try:
                await getattr(self.rest_svc, way)(*((data, arguments) if way.startswith('delete_') else (arguments, data)))
            except web.HTTPBadRequest:
                return False
            return True
        method, route = way.split()
        url = URL('/api/v2' + re.sub(r'{\w+}', lambda _: quote(object_id, safe=''), route), encoded=True)
        answer = await client.request(method, url, json=None if method == 'DELETE' else body)
        self.answer = await answer.text()
        refused = HTTPStatus.NOT_FOUND if set(object_id) & NOT_IN_A_ROUTE else HTTPStatus.BAD_REQUEST
        assert answer.status in (HTTPStatus.OK, HTTPStatus.NO_CONTENT, refused), (object_id, answer.status)
        return answer.status != refused


@pytest.fixture
async def stored(tmp_path, monkeypatch):
    services, config = dict(BaseService._services), dict(BaseWorld._app_configuration)
    for name, file_name in dict(main='default.yml', agents='agents.yml', payloads='payloads.yml').items():
        BaseWorld.apply_config(name, BaseWorld.strip_yml(os.path.join(CONF, file_name))[0])
    monkeypatch.chdir(tmp_path)
    yield Stored()
    BaseWorld._app_configuration = config
    BaseService._services.clear()
    BaseService._services.update(services)


class TestObjectFiles:
    def test_tables_match_the_app(self):
        assert KINDS == set(FILES) and len(KINDS) >= 5
        assert len(WAYS) >= 18 and len(OLD_IDS) >= 34
        assert set(BODIES) <= set(WAYS)
        assert set(CHANGED_BY_NAME) == set(WAYS_BY_NAME)

    @pytest.mark.parametrize('way', WAYS)
    async def test_only_the_named_object(self, stored, aiohttp_client, way):
        kind = WAYS[way]
        await stored.seed({kind, 'objectives'})
        client = await aiohttp_client(stored.app_svc.application)
        deletes = way.lower().startswith('delete')
        expected = {object_id: 'saved %s' % object_id for object_id in (OF_THE_OTHER_TEAM, *NEW_IDS, *OLD_IDS)}
        for object_id in (*NEW_IDS, *OLD_IDS):
            own = {(kind, object_id), ('file', stored.path(kind, object_id))}
            before = stored.everything()
            assert own <= set(before)
            accepted = await stored.request(client, way, kind, object_id)
            after = stored.everything()
            touched = {key for key in {*before, *after} if before.get(key) != after.get(key)}
            if '/' in object_id:  # a file of another name is not found: it stays, and the object cannot be saved
                assert touched == ({(kind, object_id)} if deletes else set()), object_id
                continue
            assert accepted == (not (' ' in way and set(object_id) & NOT_IN_A_ROUTE)), object_id
            assert touched == (own if accepted else set()), object_id
            if accepted:
                assert (own & set(after) == set()) == deletes, object_id
                expected.pop(object_id) if deletes else expected.update({object_id: 'changed %s' % object_id})
        assert await stored.texts_after_restart(kind) == sorted(expected.items())

    async def test_stopping_conditions_go_to_the_file_of_the_planner(self, stored):
        """The legacy request names the planner by its name, not by its id."""
        await stored.seed({'planners'})
        for object_id in (*NEW_IDS, *OLD_IDS):
            if '/' not in object_id:
                before = stored.everything()
                await stored.rest_svc.update_planner(dict(name=object_id, stopping_conditions=[]))
                after = stored.everything()
                assert {key for key in {*before, *after} if before.get(key) != after.get(key)} == {
                    ('planners', object_id), ('file', stored.path('planners', object_id))}

    @pytest.mark.parametrize('way', {**WAYS, **WAYS_BY_NAME})
    async def test_not_an_object_of_another_kind_with_the_same_id(self, stored, aiohttp_client, way):
        kind, object_id = {**WAYS, **WAYS_BY_NAME}[way], NEW_IDS[0]
        await stored.seed(KINDS, [object_id])
        client = await aiohttp_client(stored.app_svc.application)
        before = stored.everything()
        assert await stored.request(client, way, kind, object_id)
        after = stored.everything()
        assert {key for key in {*before, *after} if before.get(key) != after.get(key)} == {
            (kind, object_id), ('file', stored.path(kind, object_id))}


class TestTheFileStaysWhole:
    """The file of an object that is saved again holds all of the old content or all of the new one."""

    def test_the_ways_to_save_are_found(self):
        assert len(SAVES) >= 14 and set(SAVES.values()) == KINDS

    @staticmethod
    async def _contents(path, save):
        """What the file holds at each call while something is saved, also in a library: this is what a kill at that moment leaves."""
        def watch(frame, event, called):
            if event != 'return':
                seen.add(path.read_bytes() if path.exists() else None)

        seen = set()
        sys.setprofile(watch)
        try:
            await save
        finally:
            sys.setprofile(None)
        return seen

    @pytest.fixture
    async def saved(self, request, stored, aiohttp_client):
        """The path of an object, and what saves it in this way."""
        way = request.param
        await stored.seed({SAVES[way], 'objectives'}, NEW_IDS[:1])
        client = await aiohttp_client(stored.app_svc.application)
        return Path(stored.path(SAVES[way], NEW_IDS[0])), lambda: stored.request(client, way, SAVES[way], NEW_IDS[0])

    @pytest.mark.parametrize('saved', SAVES, indirect=True)
    async def test_killed_at_any_moment(self, saved):
        path, save = saved
        before = path.read_bytes()
        seen = await self._contents(path, save())
        assert path.read_bytes() != before
        assert seen == {before, path.read_bytes()}

    @pytest.mark.parametrize('size', [0, 20])
    @pytest.mark.parametrize('saved', SAVES, indirect=True)
    async def test_a_full_disk(self, saved, size):
        """No file can grow beyond this size."""
        path, save = saved
        before, limits = path.read_bytes(), resource.getrlimit(resource.RLIMIT_FSIZE)
        resource.setrlimit(resource.RLIMIT_FSIZE, (size, limits[1]))
        try:
            with pytest.raises((OSError, AssertionError)):  # the v2 API answers with an error
                await save()
        finally:
            resource.setrlimit(resource.RLIMIT_FSIZE, limits)
        assert path.read_bytes() == before
        assert list(Path('data').rglob('.new_*')) == []

    @pytest.mark.skipif(os.geteuid() == 0, reason='root may change every folder')
    @pytest.mark.parametrize('way, more', [(way, more) for way in SAVES if way in WAYS for more in ({}, MOVED_BY.get(SAVES[way])) if more is not None], ids=str)
    async def test_a_folder_that_takes_no_change(self, stored, aiohttp_client, way, more):
        """The file can be written there, but not removed. Each try does all or nothing, and the object has one file."""
        kind, object_id = SAVES[way], NEW_IDS[0]
        await stored.seed({kind, 'objectives'}, [object_id])
        client = await aiohttp_client(stored.app_svc.application)
        path = Path(stored.path(kind, object_id))
        before = [(object_id, getattr(stored.data_svc.ram[kind][0], stored.text_field(kind)))]
        changed = [(object_id, 'changed %s' % object_id)]
        path.parent.chmod(0o555)
        try:
            for _ in range(3):
                try:
                    await stored.request(client, way, kind, object_id, **more)
                    expected = changed
                except (OSError, AssertionError):  # the v2 API answers with an error
                    expected = before
                self._assert_stored(stored, kind, expected)
                assert await stored.texts_after_restart(kind) == expected
        finally:
            path.parent.chmod(0o755)
        await stored.request(client, way, kind, object_id, **more)
        self._assert_stored(stored, kind, changed)

    @staticmethod
    def _assert_stored(stored, kind, expected):
        objects = [obj for obj in stored.data_svc.ram[kind] if obj.name not in ('Everything Bagel', 'default')]
        assert [(getattr(obj, ID_PROPERTIES[kind]), getattr(obj, stored.text_field(kind))) for obj in objects] == expected
        assert len(list(Path('data', kind).rglob('*.yml'))) == 1

    @pytest.mark.skipif(os.geteuid() == 0, reason='root may change every folder')
    @pytest.mark.parametrize('way', [way for way in WAYS if way.startswith('DELETE ')])
    async def test_the_answer_says_why_a_delete_fails(self, stored, aiohttp_client, caplog, way):
        kind, object_id = WAYS[way], NEW_IDS[0]
        await stored.seed({kind, 'objectives'}, [object_id])
        client, path = await aiohttp_client(stored.app_svc.application), Path(stored.path(kind, object_id))
        path.parent.chmod(0o555)
        try:
            with pytest.raises(AssertionError):
                await stored.request(client, way, kind, object_id)
        finally:
            path.parent.chmod(0o755)
        assert json.loads(stored.answer)['error'] == 'The server cannot change the file %s: Permission denied' % path
        assert 'Cannot change %s' % path in caplog.text
        assert await stored.request(client, way, kind, object_id)

    async def test_an_ability_that_is_put_back(self, stored, aiohttp_client):
        """The new file cannot be loaded, so the old content comes back."""
        await stored.seed({'abilities', 'objectives'}, NEW_IDS[:1])
        client = await aiohttp_client(stored.app_svc.application)
        path = Path(stored.path('abilities', NEW_IDS[0]))
        before = path.read_bytes()
        with mock.patch.object(stored.data_svc, 'load_ability_file', mock.AsyncMock()):
            seen = await self._contents(path, stored.request(client, 'PUT /abilities/{ability_id}', 'abilities', NEW_IDS[0]))
        assert path.read_bytes() == before
        assert len(seen) == 2 and all(yaml.safe_load(content) for content in seen)


CHANGES = [(way, more) for way in SAVES if way in WAYS for more in ({}, MOVED_BY.get(SAVES[way])) if more is not None]
OTHER_FOLDERS = {kind: MOVED_BY[kind]['tactic'] if kind in MOVED_BY else 'second' for kind in KINDS}
SECOND_FILES = {'one file': None, 'two in data': 'data', 'that of a plugin too': 'plugins/one/data'}


class TestWhicheverStepFails:
    """A request that ends with an error has changed nothing, whichever of its steps fails. An object can have a second file: 5.3.0
    has moved a changed ability of a plugin to `data`, and an update brings that of the plugin back."""

    @staticmethod
    async def _seed(stored, kind, folder):
        """An object, and before it another version of it from a second file in this folder."""
        for old in ('data', 'plugins'):
            shutil.rmtree(old, ignore_errors=True)
        for objects in stored.data_svc.ram.values():
            objects.clear()
        stored.data_svc._owners = None
        await stored.data_svc.store(Plugin(name='one', data_dir=SECOND_FILES['that of a plugin too'], enabled=True))
        if folder:
            path = Path(folder, kind, OTHER_FOLDERS[kind], os.path.basename(stored.path(kind, NEW_IDS[0])))
            path.parent.mkdir(parents=True)
            content = {**FILES[kind][1], **MOVED_BY.get(kind, {}), 'id': NEW_IDS[0], 'name': NEW_IDS[0], stored.text_field(kind): 'second'}
            path.write_text(yaml.safe_dump([content] if kind == 'abilities' else content))
            await stored.load(stored.data_svc, kind, str(path), Access.RED)
        await stored.seed({kind, 'objectives'}, NEW_IDS[:2])

    @staticmethod
    def _fail_at(monkeypatch, number, error):
        """Let that step of all that change a file or a folder fail. Returns the list of the steps that are done."""
        steps = []

        def step(name, works):
            def tries(*args, **kwargs):
                if name != 'open' or set(str(args[1:2] or kwargs.get('mode', 'r'))) & set('wxa+'):
                    steps.append((name, str(args[0])))
                    if len(steps) == number:
                        raise OSError(error, os.strerror(error))
                return works(*args, **kwargs)
            return tries
        for owner, name in [(builtins, 'open'), *((os, name) for name in STEPS)]:
            monkeypatch.setattr(owner, name, step(name, getattr(owner, name)))
        return steps

    @pytest.mark.parametrize('error', [errno.EIO, errno.EACCES], ids=errno.errorcode.get)
    @pytest.mark.parametrize('folder', SECOND_FILES.values(), ids=SECOND_FILES)
    @pytest.mark.parametrize('way, more', CHANGES, ids=str)
    async def test_all_or_nothing(self, stored, aiohttp_client, monkeypatch, way, more, folder, error):
        kind, failed, wrong = SAVES[way], [], []
        client = await aiohttp_client(stored.app_svc.application)
        for number in itertools.count(1):
            await self._seed(stored, kind, folder)
            before = stored.everything_in_order()
            with monkeypatch.context() as patch:
                steps = self._fail_at(patch, number, error)
                try:
                    done = await stored.request(client, way, kind, NEW_IDS[0], **more)
                except (OSError, AssertionError):  # the v2 API answers with an error
                    done = False
            if len(steps) < number:  # none has failed
                break
            if done:  # without the list of teams, or the file was written in place
                assert stored.text(kind, NEW_IDS[0]) == 'changed %s' % NEW_IDS[0]
            else:
                failed.append(steps[-1])
                wrong += [] if stored.everything_in_order() == before else [steps[number - 1:]]
                if ' ' in way:
                    assert re.fullmatch('The server cannot change the file (data|plugins)/.+: %s' % os.strerror(error), json.loads(stored.answer)['error'])
        assert done and wrong == []
        assert failed or error == errno.EACCES  # with that one, a file is written in place
