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

from unittest.mock import AsyncMock

import pytest
import marshmallow as ma
from aiohttp import web

from app.api.v2.errors import DataValidationError
from app.api.v2.managers.base_api_manager import BaseApiManager
from app.objects.c_planner import Planner
from app.objects.interfaces.i_object import FirstClassObjectInterface
from app.utility.base_object import BaseObject
from app.utility.base_world import BaseWorld

pytestmark = pytest.mark.usefixtures('init_base_world')


class StubDataService:
    def __init__(self):
        self.ram = {}
        self.conf = {}
        self.Access = BaseWorld.Access

    def apply_config(self, prop, config):
        self.conf[prop] = config

    def get_config(self, prop=None, name=None):
        if prop in self.conf:
            return self.conf[prop]


class TestSchema(ma.Schema):
    __test__ = False

    name = ma.fields.String()
    value = ma.fields.String()

    @ma.post_load()
    def build_test_object(self, data, **kwargs):
        return None if kwargs.get('partial') is True else TestObject(**data)


class TestObject(FirstClassObjectInterface, BaseObject):
    __test__ = False

    schema = TestSchema()
    display_schema = TestSchema()

    @property
    def unique(self):
        return self.hash('%s' % self.name)

    def __init__(self, name, value=''):
        super().__init__()
        self.name = name
        self.value = value

    def store(self, ram):
        ram_key = 'tests'
        existing = self.retrieve(ram[ram_key], self.unique)
        if not existing:
            ram[ram_key].append(self)
            return self.retrieve(ram[ram_key], self.unique)
        existing.update('name', self.name)
        existing.update('value', self.value)
        return existing


class RestrictedFieldSchema(ma.Schema):
    __test__ = False

    class Meta:
        # A dump_only field (secret) present in a request body is not a load
        # error -- it's simply not writable, as with PlannerSchema,
        # AdversarySchema and ObjectiveSchema, which also exclude unknown fields.
        unknown = ma.EXCLUDE

    name = ma.fields.String()
    description = ma.fields.String()
    secret = ma.fields.String(dump_only=True)

    @ma.post_load()
    def build_restricted_field_object(self, data, **kwargs):
        return None if kwargs.get('partial') is True else RestrictedFieldObject(**data)


class RestrictedFieldObject(FirstClassObjectInterface, BaseObject):
    """A minimal on-disk object with a dump_only field, used to prove that
    update_on_disk_object() won't let a client write a dump_only field
    regardless of which object type it belongs to."""
    __test__ = False

    schema = RestrictedFieldSchema()
    display_schema = RestrictedFieldSchema()

    @property
    def unique(self):
        return self.hash('%s' % self.name)

    def __init__(self, name='', description='', secret=''):
        super().__init__()
        self.name = name
        self.description = description
        self.secret = secret

    def store(self, ram):
        ram_key = 'restricted_field_objects'
        existing = self.retrieve(ram[ram_key], self.unique)
        if not existing:
            ram[ram_key].append(self)
            return self.retrieve(ram[ram_key], self.unique)
        existing.update('description', self.description)
        existing.update('secret', self.secret)
        return existing


@pytest.fixture(scope='module', autouse=True)
def use_own_config(own_config):
    """Every test of this file starts from the shipped settings."""


def test_find_objects(agent):
    stub_data_svc = StubDataService()
    stub_data_svc.ram['agents'] = [
        agent(paw='agent0', sleep_min=2, sleep_max=5, watchdog=0),
        agent(paw='agent1', sleep_min=2, sleep_max=5, watchdog=0)
    ]
    manager = BaseApiManager(data_svc=stub_data_svc, file_svc=None)

    agents = list(manager.find_objects('agents'))

    assert len(agents) == len(stub_data_svc.ram['agents'])


def test_find_objects_with_search(agent):
    search_property = 'sleep_min'
    search_value = 2

    stub_data_svc = StubDataService()
    stub_data_svc.ram['agents'] = [
        agent(paw='agent0', sleep_min=1, sleep_max=5, watchdog=0),
        agent(paw='agent1', sleep_min=2, sleep_max=5, watchdog=0),
        agent(paw='agent2', sleep_min=2, sleep_max=5, watchdog=0),
        agent(paw='agent3', sleep_min=3, sleep_max=5, watchdog=0),
    ]
    manager = BaseApiManager(data_svc=stub_data_svc, file_svc=None)

    search = {search_property: search_value}
    agents = list(manager.find_objects('agents', search=search))

    assert len(agents) == 2
    for agent in agents:
        assert getattr(agent, search_property) == search_value


def test_find_object(agent):
    search_property = 'paw'
    search_value = 'agent0'

    test_agent = agent(paw='agent0', sleep_min=1, sleep_max=5, watchdog=0)
    stub_data_svc = StubDataService()
    stub_data_svc.ram['agents'] = [
        agent(paw='agent1', sleep_min=2, sleep_max=5, watchdog=0),
        agent(paw='agent2', sleep_min=2, sleep_max=5, watchdog=0),
        test_agent,
    ]
    manager = BaseApiManager(data_svc=stub_data_svc, file_svc=None)

    search = {search_property: search_value}
    agent = manager.find_object('agents', search=search)

    assert agent == test_agent


def test_dump(data_svc, agent):
    test_agent = agent(sleep_min=2, sleep_max=5, watchdog=0)
    dumped_agent = test_agent.schema.dump(test_agent)

    manager = BaseApiManager(data_svc=data_svc, file_svc=None)
    manager_dumped_agent = manager.dump_object_with_filters(test_agent)

    for key in manager_dumped_agent:
        assert manager_dumped_agent[key] == dumped_agent[key]


def test_dump_with_exclude(data_svc, agent):
    exclude_key = 'paw'

    test_agent = agent(sleep_min=2, sleep_max=5, watchdog=0)
    dumped_agent = test_agent.schema.dump(test_agent)

    manager = BaseApiManager(data_svc=data_svc, file_svc=None)
    manager_dumped_agent = manager.dump_object_with_filters(test_agent, exclude=[exclude_key])

    assert exclude_key in dumped_agent
    assert exclude_key not in manager_dumped_agent
    for key in manager_dumped_agent:
        assert manager_dumped_agent[key] == dumped_agent[key]


def test_dump_with_include(data_svc, agent):
    include_key = 'paw'

    test_agent = agent(sleep_min=2, sleep_max=5, watchdog=0)
    dumped_agent = test_agent.schema.dump(test_agent)

    manager = BaseApiManager(data_svc=data_svc, file_svc=None)
    manager_dumped_agent = manager.dump_object_with_filters(test_agent, include=[include_key])

    assert include_key in dumped_agent
    assert include_key in manager_dumped_agent
    assert len(manager_dumped_agent.keys()) == 1
    assert manager_dumped_agent[include_key] == dumped_agent[include_key]


def test_find_and_dump_objects_with_sort(agent):
    sort_property = 'paw'

    stub_data_svc = StubDataService()
    stub_data_svc.ram['agents'] = [
        agent(paw='agent5', sleep_min=2, sleep_max=5, watchdog=0),
        agent(paw='agent1', sleep_min=2, sleep_max=5, watchdog=0),
        agent(paw='agent3', sleep_min=2, sleep_max=5, watchdog=0),
        agent(paw='agent0', sleep_min=2, sleep_max=5, watchdog=0),
        agent(paw='agent4', sleep_min=2, sleep_max=5, watchdog=0),
        agent(paw='agent2', sleep_min=2, sleep_max=5, watchdog=0),
    ]
    manager = BaseApiManager(data_svc=stub_data_svc, file_svc=None)

    dumped_agents = manager.find_and_dump_objects('agents', sort=sort_property)

    assert len(dumped_agents) == len(stub_data_svc.ram['agents'])
    prev_paw = None
    for dumped_agent in dumped_agents:
        assert not prev_paw or dumped_agent[sort_property] > prev_paw
        prev_paw = dumped_agent[sort_property]


def test_find_and_dump_objects_with_sort_and_default(agent):
    stub_data_svc = StubDataService()
    stub_data_svc.ram['agents'] = [
        agent(paw='agentF', sleep_min=2, sleep_max=5, watchdog=0),
        agent(paw='agentB', sleep_min=2, sleep_max=5, watchdog=0),
        agent(paw='agentD', sleep_min=2, sleep_max=5, watchdog=0),
        agent(paw='agentA', sleep_min=2, sleep_max=5, watchdog=0),
        agent(paw='agentE', sleep_min=2, sleep_max=5, watchdog=0),
        agent(paw='agentC', sleep_min=2, sleep_max=5, watchdog=0),
    ]
    stub_data_svc.apply_config('objects.agents.default', 'agentE')
    manager = BaseApiManager(data_svc=stub_data_svc, file_svc=None)
    dumped_agents = manager.find_and_dump_objects('agents', sort='paw')
    assert len(dumped_agents) == len(stub_data_svc.ram['agents'])
    assert dumped_agents[0]['paw'] == 'agentE'
    prev_paw = None
    for dumped_agent in dumped_agents[1:]:
        assert not prev_paw or dumped_agent['paw'] > prev_paw
        prev_paw = dumped_agent['paw']


def test_create_object_from_schema():
    stub_data_svc = StubDataService()
    stub_data_svc.ram['tests'] = []
    manager = BaseApiManager(data_svc=stub_data_svc, file_svc=None)

    data = {'name': 'test_name', 'value': 'test_value'}
    access = {'access': (BaseWorld.Access.RED, BaseWorld.Access.APP)}
    obj = manager.create_object_from_schema(TestSchema, data, access)

    assert obj.name == 'test_name' and obj.value == 'test_value'


def test_create_object_from_schema_duplicate():
    stub_data_svc = StubDataService()
    stub_data_svc.ram['tests'] = []
    manager = BaseApiManager(data_svc=stub_data_svc, file_svc=None)

    data = {'name': 'test_name', 'value': 'test_value'}
    access = {'access': (BaseWorld.Access.RED, BaseWorld.Access.APP)}
    manager.create_object_from_schema(TestSchema, data, access)
    manager.create_object_from_schema(TestSchema, data, access)

    assert len(stub_data_svc.ram) == 1


def test_find_and_update_object(agent):
    stub_data_svc = StubDataService()
    stub_data_svc.ram['tests'] = [
        TestObject(name='name0', value='value0'),
        TestObject(name='name1', value='value1'),
    ]
    manager = BaseApiManager(data_svc=stub_data_svc, file_svc=None)

    data = {'value': 'value1'}
    search = {'name': 'name0'}
    manager.find_and_update_object('tests', data, search)

    assert len(stub_data_svc.ram['tests']) == 2
    for test_obj in stub_data_svc.ram['tests']:
        assert test_obj.value == 'value1'


def test_replace_object(agent):
    stub_data_svc = StubDataService()
    test_obj = TestObject(name='name0', value='value0')
    stub_data_svc.ram['tests'] = [test_obj]
    manager = BaseApiManager(data_svc=stub_data_svc, file_svc=None)

    data = {'name': 'name0'}
    manager.replace_object(test_obj, data)

    assert len(stub_data_svc.ram['tests']) == 1
    assert not stub_data_svc.ram['tests'][0].value


def test_find_and_update_object_blocks_dump_only_field_write():
    """In-memory counterpart of test_update_on_disk_object_blocks_dump_only_field_write:
    the generic update_object()/replace_object() path (used by Operation and
    Schedule PATCH) must never let a client-supplied value for a dump_only
    field reach the stored object, the same way update_on_disk_object()
    already guarantees for the on-disk path."""
    existing_obj = RestrictedFieldObject(name='obj0', description='original', secret='original-secret')
    stub_data_svc = StubDataService()
    stub_data_svc.ram['restricted_field_objects'] = [existing_obj]
    manager = BaseApiManager(data_svc=stub_data_svc, file_svc=None)

    data = {'description': 'updated', 'secret': 'client-supplied'}
    manager.find_and_update_object('restricted_field_objects', data, {'name': 'obj0'})

    updated = stub_data_svc.ram['restricted_field_objects'][0]
    assert updated.description == 'updated'
    assert updated.secret != 'client-supplied'


def test_filter_loadable_fields_drops_dump_only_keys():
    data = {'name': 'obj0', 'description': 'new description', 'secret': 'client-supplied'}

    filtered = BaseApiManager._filter_loadable_fields(data, RestrictedFieldObject)

    assert filtered == {'name': 'obj0', 'description': 'new description'}
    assert 'secret' not in filtered


def test_filter_loadable_fields_respects_data_key():
    # Planner.planner_id (data_key='id') and Planner.module are both
    # dump_only -- a client can't use either the API key ('id') or the
    # attribute name to write them through a create/update request.
    data = {'id': '123', 'module': 'os', 'description': 'legit update'}

    filtered = BaseApiManager._filter_loadable_fields(data, Planner)

    assert filtered == {'description': 'legit update'}
    assert 'id' not in filtered
    assert 'module' not in filtered


async def test_update_on_disk_object_blocks_dump_only_field_write(mocker):
    existing_obj = RestrictedFieldObject(name='obj0', description='original', secret='original-secret')
    stub_data_svc = StubDataService()
    stub_data_svc.ram['restricted_field_objects'] = [existing_obj]
    manager = BaseApiManager(data_svc=stub_data_svc, file_svc=None)

    with mocker.patch.object(BaseApiManager, 'strip_yml') as mock_strip_yml, \
            mocker.patch.object(manager, '_get_existing_object_file_path', new_callable=AsyncMock) as mock_get_path, \
            mocker.patch.object(manager, '_save_and_reload_object', new_callable=AsyncMock) as save_and_reload:
        mock_strip_yml.return_value = [{'name': 'obj0', 'description': 'original', 'secret': 'original-secret'}]
        mock_get_path.return_value = 'data/restricted_field_objects/obj0.yml'

        await manager.update_on_disk_object(existing_obj, {'description': 'updated', 'secret': 'client-supplied'},
                                            'restricted_field_objects', 'name', RestrictedFieldObject)

        written_data = save_and_reload.call_args.args[1]
        assert written_data['description'] == 'updated'
        assert written_data['secret'] == 'original-secret'


async def test_update_planner_on_disk_object_cannot_set_module(mocker):
    """A PATCH-style update to a Planner's on-disk object keeps its stored `module`."""
    existing_planner = Planner(name='atomic', planner_id='123', module='plugins.stockpile.app.planners.atomic',
                               description='original')
    stub_data_svc = StubDataService()
    stub_data_svc.ram['planners'] = [existing_planner]
    manager = BaseApiManager(data_svc=stub_data_svc, file_svc=None)

    with mocker.patch.object(BaseApiManager, 'strip_yml') as mock_strip_yml, \
            mocker.patch.object(manager, '_get_existing_object_file_path', new_callable=AsyncMock) as mock_get_path, \
            mocker.patch.object(manager, '_save_and_reload_object', new_callable=AsyncMock) as save_and_reload:
        mock_strip_yml.return_value = [dict(id='123', name='atomic', module='plugins.stockpile.app.planners.atomic',
                                            description='original', params={}, stopping_conditions=[],
                                            ignore_enforcement_modules=[], allow_repeatable_abilities=False,
                                            plugin='')]
        mock_get_path.return_value = 'data/planners/123.yml'

        await manager.update_on_disk_object(existing_planner, {'module': 'os', 'description': 'a legitimate update'},
                                            'planners', 'planner_id', Planner)

        written_data = save_and_reload.call_args.args[1]
        assert written_data['module'] == 'plugins.stockpile.app.planners.atomic'
        assert written_data['module'] != 'os'
        assert written_data['description'] == 'a legitimate update'


async def test_update_planner_on_disk_object_cannot_set_id(mocker):
    """A PATCH-style update to a Planner's on-disk object keeps its stored
    planner_id (the on-disk 'id' field), which a restart reads back."""
    existing_planner = Planner(name='atomic', planner_id='123', module='plugins.stockpile.app.planners.atomic',
                               description='original')
    stub_data_svc = StubDataService()
    stub_data_svc.ram['planners'] = [existing_planner]
    manager = BaseApiManager(data_svc=stub_data_svc, file_svc=None)

    with mocker.patch.object(BaseApiManager, 'strip_yml') as mock_strip_yml, \
            mocker.patch.object(manager, '_get_existing_object_file_path', new_callable=AsyncMock) as mock_get_path, \
            mocker.patch.object(manager, '_save_and_reload_object', new_callable=AsyncMock) as save_and_reload:
        mock_strip_yml.return_value = [dict(id='123', name='atomic', module='plugins.stockpile.app.planners.atomic',
                                            description='original', params={}, stopping_conditions=[],
                                            ignore_enforcement_modules=[], allow_repeatable_abilities=False,
                                            plugin='')]
        mock_get_path.return_value = 'data/planners/123.yml'

        await manager.update_on_disk_object(existing_planner,
                                            {'id': 'client-chosen-id', 'description': 'a legitimate update'},
                                            'planners', 'planner_id', Planner)

        written_data = save_and_reload.call_args.args[1]
        assert written_data['id'] == '123'
        assert written_data['id'] != 'client-chosen-id'
        assert written_data['description'] == 'a legitimate update'


async def test_new_object_with_the_id_of_a_stored_one(mocker):
    """The id is cleaned before it is used: the cleaned one may belong to a stored object, which is not replaced."""
    stored = Planner(planner_id='123', name='stored', module='m')
    data_svc = StubDataService()
    data_svc.ram['planners'] = [stored]
    manager = BaseApiManager(data_svc=data_svc, file_svc=None)
    with mocker.patch.object(manager, '_save_and_reload_object', new_callable=AsyncMock) as save_and_reload:
        for planner_id in ('123', '1/2/3', '123!'):
            with pytest.raises(web.HTTPBadRequest):
                await manager.create_on_disk_object(dict(planner_id=planner_id, name='new'), dict(access=[stored.access]),
                                                    'planners', 'planner_id', Planner)
        save_and_reload.assert_not_called()


def test_sanitize_id():
    valid = '766be199-7316-4b26-b3db-e272aaf7e0d4'
    assert valid == BaseApiManager._sanitize_id(valid)
    assert valid.upper() == BaseApiManager._sanitize_id(valid.upper())
    assert valid == BaseApiManager._sanitize_id('../.././&%$!"#766be19:9-73[16-]4b}26-b{3d!b-e272..\\//aaf/*7e0d4')
    assert 'testid123TEST' == BaseApiManager._sanitize_id('testid123TEST')
    with pytest.raises(DataValidationError):
        BaseApiManager._sanitize_id('../../.')
    with pytest.raises(DataValidationError):
        BaseApiManager._sanitize_id('')
    # Non-string IDs should raise a DataValidationError
    with pytest.raises(DataValidationError):
        BaseApiManager._sanitize_id(12345)


def test_sanitize_id_logs_warning_when_changed(caplog):
    # Capture warnings when an ID is mutated by sanitization
    caplog.set_level('WARNING')
    original = 'abc/def?ghi'
    sanitized = BaseApiManager._sanitize_id(original)
    assert sanitized == 'abcdefghi'
    # Ensure a warning was emitted that includes the sanitized ID
    assert any('Sanitized ID' in rec.getMessage() and sanitized in rec.getMessage() for rec in caplog.records)


@pytest.mark.parametrize('object_id', ['ab', 'a.b', 'a b'])
async def test_existing_object_file_has_the_id_as_its_name(mocker, object_id):
    """Also when the file is not there yet, and when a new object could not have this id."""
    file_svc = mocker.Mock(find_file_path=AsyncMock(return_value=(None, None)))
    manager = BaseApiManager(data_svc=mocker.Mock(), file_svc=file_svc)
    assert await manager._get_existing_object_file_path(object_id, 'sources') == f'data/sources/{object_id}.yml'
    file_svc.find_file_path.assert_awaited_once_with(f'{object_id}.yml', location='sources')


async def test_existing_object_file_id_with_a_folder_is_refused(mocker):
    manager = BaseApiManager(data_svc=mocker.Mock(),
                             file_svc=mocker.Mock(find_file_path=AsyncMock(return_value=(None, None))))
    with pytest.raises(DataValidationError):
        await manager._get_existing_object_file_path('../adversaries/ab', 'sources')


async def test_remove_object_from_disk_by_id_removes_only_its_own_file(mocker, tmp_path):
    own, other = tmp_path / 'a.b.yml', tmp_path / 'ab.yml'
    own.touch()
    other.touch()

    async def find_file_path(name, location=''):
        return None, str(tmp_path / name) if (tmp_path / name).exists() else None

    manager = BaseApiManager(data_svc=mocker.Mock(), file_svc=mocker.Mock(find_file_path=find_file_path))
    await manager.remove_object_from_disk_by_id('a.b', 'sources')
    assert not own.exists() and other.exists()
    await manager.remove_object_from_disk_by_id('a.b', 'sources')
    assert other.exists()


@pytest.mark.parametrize('text, removed', [('adversary_id: a.b', True), ('adversary_id: A.b', False), ('- id: a.b', True), ('- id: A.b', False),
                                           ('id: [a.b', False), ('', False)])
async def test_remove_object_from_disk_by_id_file_not_in_the_list(mocker, tmp_path, monkeypatch, text, removed):
    """A disk that ignores upper and lower case finds a file that the search by name does not find."""
    monkeypatch.chdir(tmp_path)
    path = tmp_path / 'data' / 'adversaries' / 'a.b.yml'
    path.parent.mkdir(parents=True)
    path.write_text(text)
    manager = BaseApiManager(data_svc=mocker.Mock(),
                             file_svc=mocker.Mock(find_file_path=AsyncMock(return_value=(None, None))))
    await manager.remove_object_from_disk_by_id('a.b', 'adversaries')
    assert path.exists() != removed
