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

from typing import List

from app.api.v2 import validation
from app.api.v2.errors import DataValidationError
from app.api.v2.managers.base_api_manager import BaseApiManager
from app.utility.base_world import BaseWorld
from app.utility.config_util import CONTACT_SECRETS, select_ability_ids


# not shown by the API, and changed in the configuration file only
SENSITIVE_CONFIG_PROPS = frozenset([
    'api_key_blue',
    'api_key_red',
    'auth.login.handler.module',
    'crypt_salt',
    'encryption_key',
    'host',
    'port',
    'requirements',
    'users',
    *CONTACT_SECRETS
])

# The settings the API may change, beside 'plugin', which adds a plugin to the list 'plugins'. The running server reads
# them each time it uses them, and _check_main_config_value knows which values it can use. Every other setting is changed
# in the configuration file while the server is stopped.
CHANGEABLE_CONFIG_PROPS = frozenset([
    'ability_refresh',
    'app.contact.http',
    'objects.planners.default'
])


def filter_keys(mapping, keys_to_remove):
    filtered = {}

    for key, val in mapping.items():
        if key not in keys_to_remove:
            filtered[key] = val

    return filtered


def filter_sensitive_props(config_map):
    """Return a copy of `config_map` with top-level sensitive keys removed."""
    return filter_keys(config_map, keys_to_remove=SENSITIVE_CONFIG_PROPS)


class ConfigUpdateNotAllowed(Exception):
    def __init__(self, property, message=None):
        super().__init__(message or f'Updating property is disallowed: {property}')
        self.property = property


class ConfigNotFound(Exception):
    def __init__(self, config_name, message=None):
        super().__init__(message or f'Config not found: {config_name}')
        self.config_name = config_name


class ConfigApiManager(BaseApiManager):
    def __init__(self, data_svc, file_svc, config_interface=None):
        super().__init__(data_svc=data_svc, file_svc=file_svc)
        self._config_interface = config_interface or BaseWorld

    def get_filtered_config(self, name):
        """Return the configuration for the input `name` with sensitive fields removed."""
        try:
            config = self._config_interface.get_config(name=name)
        except KeyError:
            raise ConfigNotFound(name)
        return filter_sensitive_props(config)

    def update_main_config(self, prop, value):
        validation.check_not_empty_string(prop, name='prop')

        if prop == 'plugin':
            self._check_name('plugins', value, prop)
            enabled_plugins = self._config_interface.get_config(
                name='main',
                prop='plugins'
            )

            if value not in enabled_plugins:
                enabled_plugins.append(value)
        elif prop in CHANGEABLE_CONFIG_PROPS:
            self._config_interface.set_config(
                name='main',
                prop=prop,
                value=self._check_main_config_value(prop, value)
            )
        else:
            raise ConfigUpdateNotAllowed(prop)

    def _check_main_config_value(self, prop, value):
        """Take a changeable setting and its new value as text -> the value to store."""
        value = value.strip()
        if prop == 'ability_refresh':
            validation.check_seconds(value, name=prop)
            return int(value)
        if prop == 'app.contact.http':
            validation.check_http_address(value, name=prop)
        else:
            self._check_name('planners', value, prop)
        return value

    def _check_name(self, ram_key, value, prop):
        if not self.find_object(ram_key, dict(name=value)):
            raise DataValidationError(message=f'Value must be the name of one of the {ram_key}', name=prop, value=value)

    async def update_global_agent_config(self, access: dict, sleep_min: int = None, sleep_max: int = None, watchdog: int = None,
                                         untrusted_timer: int = None, implant_name: str = None, architecture: str = None,
                                         bootstrap_abilities: List[str] = None, deadman_abilities=None):
        """Set the defaults of new agents. The lists of abilities change as select_ability_ids says."""
        set_config = self._config_interface.set_config

        if sleep_min is not None:
            validation.check_positive_integer(sleep_min, name='sleep_min')
            set_config(name='agents', prop='sleep_min', value=sleep_min)
        if sleep_max is not None:
            validation.check_positive_integer(sleep_max, name='sleep_max')
            set_config(name='agents', prop='sleep_max', value=sleep_max)
        if untrusted_timer is not None:
            validation.check_positive_integer(untrusted_timer, name='untrusted_timer')
            set_config(name='agents', prop='untrusted_timer', value=untrusted_timer)
        if watchdog is not None:
            validation.check_positive_integer(watchdog, name='watchdog')
            set_config(name='agents', prop='watchdog', value=watchdog)
        if implant_name is not None:
            validation.check_not_empty_string(implant_name, name='implant_name')
            set_config(name='agents', prop='implant_name', value=implant_name)
        if architecture is not None:
            validation.check_not_empty_string(architecture, name='architecture')
            set_config(name='agents', prop='architecture', value=architecture)
        if bootstrap_abilities is not None:
            await self._update_agent_ability_list_property(bootstrap_abilities, 'bootstrap_abilities', access)
        if deadman_abilities is not None:
            await self._update_agent_ability_list_property(deadman_abilities, 'deadman_abilities', access)

    async def _update_agent_ability_list_property(self, ability_id_list, prop, access):
        """Set the specified agent config property with the specified abilities."""
        requested = [ability_id.strip() for ability_id in ability_id_list]
        current = self._config_interface.get_config(name='agents', prop=prop) or []
        abilities_to_set = select_ability_ids(requested, current, await self._data_svc.locate('abilities'), access)

        for ability_id in set(filter(None, requested)).difference(abilities_to_set):
            self.log.debug('Could not find ability with id "%s"', ability_id)

        self._config_interface.set_config(name='agents', prop=prop, value=abilities_to_set)
