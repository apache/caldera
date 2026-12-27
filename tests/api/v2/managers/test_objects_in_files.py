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

"""Objects that are kept in files: what a user saves of them is there again after the next start of the server, also when
the server ended without saving its state.

The kinds of objects are those that have a route in the v2 API and a folder in data/.
"""

import collections
import copy
import inspect
import os
import pickle
import shutil
from pathlib import Path
from types import MappingProxyType
from unittest import mock

import marshmallow as ma
import pytest

from app.api.v2 import make_app
from app.api.v2.errors import DataValidationError
from app.api.v2.handlers.base_object_api import BaseObjectApi
from app.api.v2.responses import JsonHttpInternalServerError
from app.objects.c_adversary import DEFAULT_OBJECTIVE_ID
from app.service.app_svc import AppService
from app.service.data_svc import DataService, OWNER_STORE
from app.service.file_svc import FileSvc
from app.service.knowledge_svc import KnowledgeService
from app.service.rest_svc import RestService
from app.utility.base_object import ChangeClock
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld

ROOT = Path(__file__).parents[4]
# An object of each kind, as its file has it. A kind without an entry here fails.
EXAMPLES = {
    'abilities': dict(name='new', description='new', tactic='discovery', technique_name='new', technique_id='T1',
                      executors=[dict(name='sh', platform='linux', command='id')], requirements=[]),
    'adversaries': dict(name='new', description='new', atomic_ordering=['one', 'two'], objective=DEFAULT_OBJECTIVE_ID, tags=['four']),
    'objectives': dict(name='new', description='new', goals=[dict(target='one', value='two', count=3, operator='==')]),
    'planners': dict(name='new', description='new', module='one', params=dict(two='three'),
                     ignore_enforcement_modules=['four'], allow_repeatable_abilities=True),
    'sources': dict(name='new', facts=[dict(trait='one', value='two')], rules=[dict(action='DENY', trait='three')],
                    relationships=[dict(source=dict(trait='one', value='two'), edge='four')]),
}
# The same for the methods of the legacy API that save an object, if they expect another form.
LEGACY = {
    'persist_ability': dict(name='new', tactic='discovery', technique_name='new', technique_id='T1',
                            platforms=dict(linux=dict(sh=dict(command='id')))),
    'persist_adversary': dict(name='new', description='new', atomic_ordering=[dict(id='one')]),
    'persist_objective': dict(name='new', goals=[]),
    'persist_source': dict(name='new', facts=[]),
}
TEAMS = [BaseWorld.Access.RED, BaseWorld.Access.BLUE, BaseWorld.Access.HIDDEN]


def _apis(services):
    """The handler of each kind of object that is kept in files."""
    apis = {}
    for route in make_app(services).router.routes():
        api = getattr(route.handler, '__self__', None)
        if isinstance(api, BaseObjectApi) and (ROOT / 'data' / api.ram_key).is_dir():
            apis[api.ram_key] = api
    return apis


KINDS = sorted(_apis(mock.MagicMock()))


class Server:
    """The services that keep objects in files, in a folder of their own."""

    async def start(self):
        """Start with the files and the saved state, if there is one."""
        BaseService._services.clear()
        BaseService._services['event_svc'] = mock.Mock(fire_event=mock.AsyncMock())
        self.data_svc = DataService()
        for service in (lambda: AppService(None), FileSvc, KnowledgeService, RestService):
            service()
        await self.data_svc.restore_state()
        await self.data_svc.reload_data()
        self.apis = _apis(collections.defaultdict(mock.MagicMock, BaseService.get_services()))

    def objects(self):
        """All objects that are kept in files, by kind and id."""
        return {(kind, getattr(obj, api.id_property)): obj for kind, api in self.apis.items() for obj in self.data_svc.ram[kind]}

    async def create(self, kind, access):
        """Create the example of this kind as POST does."""
        api = self.apis[kind]
        return await api._api_manager.create_on_disk_object({api.id_property: 'new', **copy.deepcopy(EXAMPLES[kind])}, dict(access=[access]),
                                                            kind, api.id_property, api.obj_class)

    async def change(self, kind, obj, data):
        """Change an object as PATCH does."""
        api = self.apis[kind]
        return await api._api_manager.find_and_update_on_disk_object(
            data, {api.id_property: getattr(obj, api.id_property)}, kind, api.id_property, api.obj_class)


@pytest.fixture
async def stored(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(BaseService, '_services', {})
    monkeypatch.setattr(BaseWorld, '_app_configuration', dict(main=dict(encryption_key='key', crypt_salt='salt'), agents={}, payloads={}))
    monkeypatch.setattr(FileSvc, '_get_encryptor', lambda self: None)  # making one takes a second
    for kind in KINDS:
        (tmp_path / 'data' / kind).mkdir(parents=True)
    server = Server()
    await server.start()
    return server


def _dump(obj):
    """What the file of an object can hold, without what the server sets itself: the plugin whose folder has the file, and
    the time and the origin of facts."""
    def strip(value):
        if isinstance(value, dict):
            return {k: strip(v) for k, v in value.items()
                    if k not in ('plugin', 'created', 'unique', 'origin_type') and (k != 'source' or isinstance(v, dict))}
        return [strip(v) for v in value] if isinstance(value, list) else value
    return strip((obj.load_schema or obj.schema).dump(obj))


def _missing(saved, shown):
    """What was saved and is not shown, as a path of names."""
    if isinstance(saved, dict) and isinstance(shown, dict):
        return [(name, *path) for name, value in saved.items() for path in _missing(value, shown.get(name))]
    if isinstance(saved, list) and isinstance(shown, list) and len(saved) == len(shown):
        return [path for pair in zip(saved, shown) for path in _missing(*pair)]
    return [] if saved == shown else [()]


class TestObjectWithoutAFile:
    """The server makes some objects itself. They get a file when a user changes them."""

    def test_each_kind_has_an_example(self):
        assert KINDS == sorted(EXAMPLES)

    async def test_a_changed_profile_of_all_abilities_stays_as_it_was_saved(self, stored):
        for name in ('one', 'two'):
            await stored.data_svc.store(stored.apis['abilities'].obj_class(ability_id=name, name=name))
        await stored.data_svc.create_or_update_everything_adversary()
        profile = stored.data_svc.ram['adversaries'][0]
        assert (profile.name, profile.atomic_ordering) == ('Everything Bagel', ['one', 'two'])
        await stored.change('adversaries', profile, dict(description='mine'))
        await stored.data_svc.store(stored.apis['abilities'].obj_class(ability_id='three', name='three'))
        await stored.data_svc.create_or_update_everything_adversary()
        assert (profile.description, profile.atomic_ordering) == ('mine', ['one', 'two'])
        shutil.rmtree('data/adversaries')  # without its file it holds all abilities again
        await stored.data_svc.create_or_update_everything_adversary()
        assert profile.atomic_ordering == ['one', 'two', 'three']

    async def test_what_the_server_makes_can_be_changed(self, stored):
        """A change of one text keeps the rest."""
        made = dict(stored.objects())
        assert {kind for kind, _ in made} >= {'adversaries', 'objectives'}
        await self._change_each(stored, made)

    @pytest.mark.parametrize('kind', KINDS)
    async def test_any_object_can_be_changed(self, stored, kind):
        obj = await stored.create(kind, BaseWorld.Access.RED)
        assert _missing(EXAMPLES[kind], _dump(obj)) == []
        files = list(Path('data', kind).rglob('*.yml'))
        assert len(files) == 1
        files[0].unlink()
        await self._change_each(stored, {(kind, 'new'): obj})

    async def _change_each(self, stored, objects):
        expected = {}
        for (kind, name), obj in objects.items():
            field = 'description' if hasattr(obj, 'description') else 'name'
            expected[kind, name] = {**_dump(obj), field: 'changed'}
            await stored.change(kind, obj, {field: 'changed'})
        assert expected
        assert {key: _dump(stored.objects()[key]) for key in expected} == expected
        await stored.start()
        assert {key: _dump(stored.objects()[key]) for key in expected} == expected


class TestChangeThatFails:
    """A change that is refused, or that the disk does not take, leaves all of the stored objects as it was, also what is not shown."""

    @pytest.fixture(autouse=True)
    def no_notes_of_changes(self, monkeypatch):
        """A value that is set and put back is noted as a change, and is the same value."""
        monkeypatch.setattr(ChangeClock, 'next_moment', lambda: 0)

    @staticmethod
    def _state(stored):
        return {key: pickle.dumps(obj) for key, obj in stored.objects().items()}

    @staticmethod
    def _another(example):
        """The same with another name, and with each entry of its lists twice."""
        return {**{name: value * 2 if isinstance(value, list) else value for name, value in copy.deepcopy(example).items()}, 'name': 'changed'}

    def _ways(self, stored, kind, wrong=MappingProxyType({})):
        """Each way that the server has to change the object of this kind. `wrong` takes the place of what the user sends, if given."""
        api, rest_svc = stored.apis[kind], BaseService.get_service('rest_svc')
        new, access = {**self._another(EXAMPLES[kind]), **wrong}, dict(access=[BaseWorld.Access.RED])
        obj = stored.objects()[kind, 'new']
        ways = dict(PATCH=lambda: stored.change(kind, obj, new),
                    PUT=lambda: api._api_manager.replace_on_disk_object(obj, {**new, api.id_property: 'new'}, kind, api.id_property))
        [legacy] = [name for name in LEGACY if name == 'persist_' + api.obj_class.__name__.lower()] or [None]
        if legacy:
            ways[legacy] = lambda: getattr(rest_svc, legacy)(access, {**self._another(LEGACY[legacy]), **wrong, 'id': 'new'})
        return ways

    async def _check_each_way(self, stored, kind, wrong, error):
        ways, before = self._ways(stored, kind, wrong), self._state(stored)
        for name, change in ways.items():
            with pytest.raises(error):
                await change()
            assert self._state(stored) == before, name
        return set(ways)

    def test_each_way_of_the_legacy_api_belongs_to_a_kind(self, stored):
        assert set(LEGACY) <= {'persist_' + api.obj_class.__name__.lower() for api in stored.apis.values()}

    @pytest.mark.parametrize('kind', KINDS)
    async def test_the_disk_is_full(self, stored, monkeypatch, kind):
        await stored.create(kind, BaseWorld.Access.RED)
        full_disk = mock.AsyncMock(side_effect=OSError('mock error'))
        monkeypatch.setattr(FileSvc, 'save_file', full_disk)
        ways = await self._check_each_way(stored, kind, {}, (OSError, JsonHttpInternalServerError))
        assert full_disk.await_count == len(ways) >= 2

    @pytest.mark.parametrize('kind', KINDS)
    async def test_a_value_is_refused(self, stored, kind):
        await stored.create(kind, BaseWorld.Access.RED)
        no_lists = {name: 5 for name, value in EXAMPLES[kind].items() if isinstance(value, list)}
        assert no_lists
        await self._check_each_way(stored, kind, no_lists, (ma.ValidationError, DataValidationError))

    @pytest.mark.parametrize('kind', KINDS)
    async def test_no_change_waits(self, stored, kind):
        """So nobody else stores an object while the server changes one, and no such object is lost when the others are put back."""
        await stored.create(kind, BaseWorld.Access.RED)
        for name, change in self._ways(stored, kind).items():
            with pytest.raises(StopIteration):  # it has ended; what it waits for would come back here
                change().send(None)
            assert stored.objects()[kind, 'new'].name == 'changed', name


class TestTeamOfAnObject:
    """An object belongs to the team of the user who made it, also after a start with the files alone."""

    @staticmethod
    async def _check_after_restarts(stored, key, access):
        for _ in range(2):
            await stored.start()
            assert stored.objects()[key].access == access

    def test_the_ways_to_save_an_object_are_found(self, stored):
        ways = {name for api in stored.apis.values() for name, _ in inspect.getmembers(api._api_manager, inspect.iscoroutinefunction)
                if name.endswith('_on_disk_object')}
        assert ways == {'create_on_disk_object', 'find_and_update_on_disk_object', 'update_on_disk_object', 'replace_on_disk_object'}
        assert {name for name in dir(RestService) if name.startswith('persist_')} == set(LEGACY)

    @pytest.mark.parametrize('access', TEAMS, ids=lambda access: access.name)
    @pytest.mark.parametrize('kind', KINDS)
    async def test_it_stays_after_each_way_to_save(self, stored, kind, access):
        await stored.create(kind, access)
        await self._check_after_restarts(stored, (kind, 'new'), access)
        await stored.change(kind, stored.objects()[kind, 'new'], dict(name='changed'))
        await self._check_after_restarts(stored, (kind, 'new'), access)
        api, data = stored.apis[kind], copy.deepcopy(EXAMPLES[kind])
        if 'tactic' in data:
            data['tactic'] = 'collection'  # its file moves to another folder
        await api._api_manager.replace_on_disk_object(stored.objects()[kind, 'new'], {**data, api.id_property: 'new'}, kind, api.id_property)
        await self._check_after_restarts(stored, (kind, 'new'), access)

    @pytest.mark.parametrize('access', TEAMS, ids=lambda access: access.name)
    @pytest.mark.parametrize('name', LEGACY)
    async def test_it_stays_after_the_legacy_api(self, stored, name, access):
        await getattr(BaseService.get_service('rest_svc'), name)(dict(access=[access]), dict(copy.deepcopy(LEGACY[name]), id='new'))
        (key, obj), = [(key, obj) for key, obj in stored.objects().items() if key[1] == 'new']
        assert obj.access == access
        await self._check_after_restarts(stored, key, access)

    @pytest.mark.parametrize('kind', KINDS)
    async def test_a_shared_object_stays_shared(self, stored, kind):
        api = stored.apis[kind]
        await api._api_manager._save_and_reload_object(await api._api_manager._get_new_object_file_path('new', kind),
                                                       dict(copy.deepcopy(EXAMPLES[kind]), id='new'), api.obj_class, BaseWorld.Access.APP)
        await stored.change(kind, stored.objects()[kind, 'new'], dict(name='changed'))
        await self._check_after_restarts(stored, (kind, 'new'), BaseWorld.Access.APP)

    async def test_a_state_saved_by_an_older_release_is_enough(self, stored):
        """The first start after an update notes the teams of all objects."""
        for kind in KINDS:
            await stored.create(kind, BaseWorld.Access.BLUE)
        await stored.data_svc.save_state()
        os.remove(OWNER_STORE)
        with mock.patch('app.service.data_svc.os.replace', side_effect=os.replace) as replace:
            await stored.start()
        assert [call.args[1] for call in replace.mock_calls] == [OWNER_STORE]  # written once, however many objects there are
        os.remove('data/object_store')
        for kind in KINDS:
            await self._check_after_restarts(stored, (kind, 'new'), BaseWorld.Access.BLUE)

    async def test_an_id_that_is_free_again_belongs_to_its_new_owner(self, stored):
        for access in (BaseWorld.Access.RED, BaseWorld.Access.BLUE):
            await stored.create('sources', access)
            await self._check_after_restarts(stored, ('sources', 'new'), access)
            manager = stored.apis['sources']._api_manager
            await manager.remove_object_from_memory_by_id('new', 'sources', 'id')
            await manager.remove_object_from_disk_by_id('new', 'sources')

    async def test_a_file_that_is_gone_at_a_start_has_no_owner(self, stored):
        await stored.create('sources', BaseWorld.Access.RED)
        file, = Path('data/sources').glob('*.yml')
        content = file.read_text()
        file.unlink()
        await stored.start()
        file.write_text(content)
        await stored.data_svc.reload_data()
        assert stored.objects()['sources', 'new'].access == BaseWorld.Access.APP

    async def test_an_owner_store_that_cannot_be_read_is_reported(self, stored, caplog):
        await stored.create('sources', BaseWorld.Access.RED)
        Path(OWNER_STORE).write_text('broken')
        await stored.start()
        assert 'Failed to read ' + OWNER_STORE in caplog.text

    async def test_a_fresh_start_forgets_the_teams(self, stored):
        await stored.create('sources', BaseWorld.Access.RED)
        assert os.path.exists(OWNER_STORE)
        await stored.data_svc.destroy()
        assert not os.path.exists(OWNER_STORE)
