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

import copy

import pytest

from app.api.v2 import errors
from app.api.v2.managers import config_api_manager
from app.api.v2.managers.config_api_manager import ConfigApiManager, ConfigNotFound, ConfigUpdateNotAllowed
from app.utility.base_world import BaseWorld

RED = dict(access=(BaseWorld.Access.RED, BaseWorld.Access.APP))


class StubDataService:
    def __init__(self,):
        self.abilities = []

    async def locate(self, key):
        assert key == 'abilities'
        return self.abilities


@pytest.fixture
def base_world(app_config, agent_config):
    BaseWorld.clear_config()
    BaseWorld.apply_config('main', app_config, apply_hash=True)
    BaseWorld.apply_config('agents', agent_config)

    yield BaseWorld

    BaseWorld.clear_config()


def test_filter_keys():
    mapping = {
        'foo': 1,
        'bar': 2,
        'baz': {
            'key3': 3,
            'key4': 4
        }
    }

    filtered = config_api_manager.filter_keys(mapping, keys_to_remove=['baz', 'bar'])
    expected = {'foo': 1}
    assert filtered == expected


def test_get_filtered_config_remove_sensitive_keys(base_world, data_svc):
    test_conf = {
        'users': 'this should be filtered',
        'host': 'this should be filtered',
        'foo': '1',
        'bar': '2',
        'baz': '3'
    }
    base_world.apply_config('test', test_conf)

    manager = ConfigApiManager(data_svc, None)
    filtered = manager.get_filtered_config('test')
    expected = {
        'foo': '1',
        'bar': '2',
        'baz': '3'
    }

    assert filtered == expected


def test_get_filtered_config_all_sensitive_keys_filtered(base_world, data_svc):
    sensitive_conf = {key: 'foo' for key in config_api_manager.SENSITIVE_CONFIG_PROPS}
    base_world.apply_config('test', sensitive_conf)
    assert base_world.get_config(name='test') == sensitive_conf

    manager = ConfigApiManager(data_svc, None)
    filtered = manager.get_filtered_config('test')
    assert filtered == {}


def test_shipped_secrets_are_neither_shown_nor_changed(base_world, data_svc, shipped_secrets):
    assert {'api_key_red', 'app.contact.ftp.pword', 'app.contact.gist'} <= set(shipped_secrets)
    base_world.apply_config('main', dict(shipped_secrets, shown='yes'))
    manager = ConfigApiManager(data_svc, None)

    assert manager.get_filtered_config('main') == dict(shown='yes')
    for name in shipped_secrets:
        with pytest.raises(ConfigUpdateNotAllowed):
            manager.update_main_config(prop=name, value='changed')
    assert base_world.get_config(name='main') == dict(shipped_secrets, shown='yes')


def test_get_filtered_config_throws_exception_on_not_found(base_world, data_svc):
    manager = ConfigApiManager(data_svc, None)

    with pytest.raises(ConfigNotFound):
        manager.get_filtered_config('THIS DOES NOT EXIST')


def test_update_main_config(base_world, data_svc):
    manager = ConfigApiManager(data_svc, None)
    manager.update_main_config(prop='app.contact.http', value='http://10.10.10.10:8888')
    assert manager.get_filtered_config('main')['app.contact.http'] == 'http://10.10.10.10:8888'


def test_update_main_config_throws_exception_on_sensitive_field(base_world, data_svc):
    manager = ConfigApiManager(data_svc, None)

    with pytest.raises(ConfigUpdateNotAllowed):
        manager.update_main_config(prop='host', value='this is not allowed')


def test_no_protected_setting_can_be_changed(base_world, data_svc):
    manager = ConfigApiManager(data_svc, None)
    protected = config_api_manager.SENSITIVE_CONFIG_PROPS | config_api_manager.PLUGIN_LIST_PROPS
    assert {'users', 'plugins', 'plugin', 'plugins.live.enabled'} <= protected
    before = copy.deepcopy(base_world.get_config(name='main'))
    for prop in protected:
        with pytest.raises(ConfigUpdateNotAllowed):
            manager.update_main_config(prop=prop, value='new')
    assert base_world.get_config(name='main') == before


def test_list_of_plugins_is_still_shown(base_world, data_svc):
    base_world.set_config('main', 'plugins', ['sandcat'])
    assert ConfigApiManager(data_svc, None).get_filtered_config('main')['plugins'] == ['sandcat']


async def test_update_global_agent_config(base_world, data_svc):
    manager = ConfigApiManager(data_svc, None)
    await manager.update_global_agent_config(RED, sleep_min=5, sleep_max=10)

    agent_config = manager.get_filtered_config('agents')
    assert agent_config['sleep_min'] == 5
    assert agent_config['sleep_max'] == 10


async def test_update_global_agent_config_allows_partial_updates(base_world, data_svc):
    manager = ConfigApiManager(data_svc, None)
    agent_config = manager.get_filtered_config('agents')

    await manager.update_global_agent_config(RED)  # no arguments passed in--should no-op
    assert manager.get_filtered_config('agents') == agent_config


async def test_update_global_agent_config_updates_list_properties(base_world, ability):
    stub_data_svc = StubDataService()
    stub_data_svc.abilities = [
        ability('ability-1'),
        ability('ability-2'),
        ability('ability-3')
    ]

    manager = ConfigApiManager(data_svc=stub_data_svc, file_svc=None)
    await manager.update_global_agent_config(
        RED,
        deadman_abilities=['ability-1', 'ability-2'],
        bootstrap_abilities=['ability-3']
    )

    agent_config = manager.get_filtered_config('agents')
    assert agent_config['deadman_abilities'] == ['ability-1', 'ability-2']
    assert agent_config['bootstrap_abilities'] == ['ability-3']


async def test_update_global_agent_config_throws_validation_error_bad_sleep_min(base_world, data_svc):
    manager = ConfigApiManager(data_svc, None)

    with pytest.raises(errors.DataValidationError):
        await manager.update_global_agent_config(RED, sleep_min=-1)


async def test_update_global_agent_config_throws_validation_error_bad_sleep_max(base_world, data_svc):
    manager = ConfigApiManager(data_svc, None)

    with pytest.raises(errors.DataValidationError):
        await manager.update_global_agent_config(RED, sleep_max=-1)


async def test_update_global_agent_config_throws_validation_error_bad_watchdog(base_world, data_svc):
    manager = ConfigApiManager(data_svc, None)

    with pytest.raises(errors.DataValidationError):
        await manager.update_global_agent_config(RED, watchdog=-1)


async def test_update_global_agent_config_throws_validation_error_bad_untrusted_timer(base_world, data_svc):
    manager = ConfigApiManager(data_svc, None)

    with pytest.raises(errors.DataValidationError):
        await manager.update_global_agent_config(RED, untrusted_timer=-1)


async def test_update_global_agent_config_throws_validation_error_bad_implant_name(base_world, data_svc):
    manager = ConfigApiManager(data_svc, None)

    with pytest.raises(errors.DataValidationError):
        await manager.update_global_agent_config(RED, implant_name='')


async def test_update_global_agent_config_throws_validation_error_bad_architecture(base_world, data_svc):
    manager = ConfigApiManager(data_svc, None)

    with pytest.raises(errors.DataValidationError):
        await manager.update_global_agent_config(RED, architecture='')


async def test_update_global_agent_config_sets_architecture(base_world, data_svc):
    manager = ConfigApiManager(data_svc, None)
    await manager.update_global_agent_config(RED, architecture='arm64')
    assert BaseWorld.get_config(prop='architecture', name='agents') == 'arm64'


def test_update_main_config_throws_validation_error_empty_prop(base_world, data_svc):
    manager = ConfigApiManager(data_svc, None)

    with pytest.raises(errors.DataValidationError):
        manager.update_main_config(prop='', value=1234)


@pytest.mark.parametrize('value', ['', 'relative/path', '/', '/etc'])
def test_update_main_config_throws_exception_on_read_only_exfil_dir(base_world, data_svc, value):
    """exfil_dir is a setting that the API shows and does not change. It is set in the
    configuration file, while the server is stopped. A request to change it is refused,
    whatever the value is.
    """
    BaseWorld.set_config('main', 'exfil_dir', '/tmp/caldera')
    manager = ConfigApiManager(data_svc, None)

    with pytest.raises(ConfigUpdateNotAllowed):
        manager.update_main_config(prop='exfil_dir', value=value)
    assert BaseWorld.get_config(name='main', prop='exfil_dir') == '/tmp/caldera'


def test_get_filtered_config_includes_read_only_exfil_dir(base_world, data_svc):
    BaseWorld.set_config('main', 'exfil_dir', '/tmp/caldera')
    manager = ConfigApiManager(data_svc, None)
    assert manager.get_filtered_config('main')['exfil_dir'] == '/tmp/caldera'
