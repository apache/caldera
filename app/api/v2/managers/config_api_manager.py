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

import socket
from functools import partial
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
    'plugins.live.enabled',
    'port',
    'requirements',
    'users',
    *CONTACT_SECRETS
])

# The settings the API may change -> the check of a new value, which returns the value to store. Every other setting is
# changed in the configuration file while the server is stopped. These are shown, but not changed here:
# - exfil_dir, reports_dir, app.contact.ftp.server.dir and app.contact.tunnel.ssh.host_key_file name a folder or file that
#   the server reads or writes.
# - live_updates_max_waiting and live_updates_wait_seconds have to fit the limits of a proxy before the server.
# - plugins is changed through its own address, /api/v2/plugins.
CHANGEABLE_CONFIG_PROPS = {
    'ability_refresh': partial(validation.check_whole_number, maximum=86400),  # seconds, up to a day
    'api_upload_max_size_mb': partial(validation.check_whole_number, maximum=1024),
    'app.contact.dns.domain': validation.check_host_name,
    'app.contact.dns.socket': validation.check_host_and_port,
    'app.contact.ftp.host': validation.check_host,
    'app.contact.ftp.port': partial(validation.check_whole_number, maximum=65535),
    'app.contact.ftp.user': validation.check_plain_name,
    'app.contact.html': validation.check_web_path,
    'app.contact.http': validation.check_http_address,
    'app.contact.slack.bot_id': validation.check_plain_name,
    'app.contact.slack.channel_id': validation.check_plain_name,
    'app.contact.tcp': validation.check_host_and_port,
    'app.contact.tunnel.ssh.socket': validation.check_host_and_port,
    'app.contact.tunnel.ssh.user_name': validation.check_plain_name,
    'app.contact.udp': validation.check_host_and_port,
    'app.contact.websocket': validation.check_ip_address_and_port,  # and see _check_events_arrive
    'client_max_size_mb': partial(validation.check_whole_number, maximum=1024),
    'objects.planners.default': None,  # the name of a loaded planner, see _check_main_config_value
    'reachable_host_traits': validation.check_plain_names,
    'session_expiration_days': validation.check_days
}

# The settings with a port the server listens on, over TCP and over UDP. Each needs a port of its own.
LISTENING_CONFIG_PROPS = (
    ('port', 'app.contact.ftp.port', 'app.contact.tcp', 'app.contact.tunnel.ssh.socket', 'app.contact.websocket'),
    ('app.contact.dns.socket', 'app.contact.udp')
)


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
    """Shows and changes the settings of the server for the routes below /api/v2/config. Secrets are never shown, and only the settings in CHANGEABLE_CONFIG_PROPS can change."""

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
        """Give one setting of the main configuration a new value.

        :param prop: name of the setting
        :param value: the new value as text; it is checked and stored in the type that the setting has
        :raises ConfigUpdateNotAllowed: the setting cannot be changed here, or the configuration does not have it
        :raises DataValidationError: the name is empty, or the setting cannot have this value
        """
        validation.check_not_empty_string(prop, name='prop')

        if prop in CHANGEABLE_CONFIG_PROPS and prop in self._config_interface.get_config(name='main'):
            # A setting that is not in the configuration is not added: a contact without its address in the file stays off.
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
        if prop == 'objects.planners.default':
            self._check_name('planners', value, prop)
            return value
        checked = CHANGEABLE_CONFIG_PROPS[prop](value, name=prop)
        self._check_port_is_free(prop, checked)
        if prop == 'app.contact.websocket':
            self._check_events_arrive(prop, checked)
        return checked

    def _check_port_is_free(self, prop, value):
        """Refuse a port that another listener of the server has in the main configuration. TCP and UDP are looked at apart.

        :param prop: Setting that is about to change; one that is not in LISTENING_CONFIG_PROPS always passes
        :param value: Its checked new value, a port or an address that ends with one
        :raises DataValidationError: another setting of the same protocol has this port
        """
        def port_of(address):
            """Get the port as text from an address such as '0.0.0.0:7010', or from a port alone."""
            return str(address).rpartition(':')[2]

        for listening in LISTENING_CONFIG_PROPS:
            others = [self._config_interface.get_config(name='main', prop=other) for other in listening if other != prop]
            if prop in listening and port_of(value) in map(port_of, others):
                raise DataValidationError(message='Value must have a port that the server does not use for something else',
                                          name=prop, value=value)

    def _check_events_arrive(self, prop, value):
        """This machine has to be able to listen at this address. The port the running server has open for events is free at
        the next start."""
        host, port = value.split(':')
        open_port = self._data_svc.get_service('event_svc').ws_uri.rpartition(':')[2]
        try:
            with socket.socket() as server:
                server.bind((host, 0 if port == open_port else int(port)))
                server.listen()
                socket.create_connection(server.getsockname(), timeout=1).close()
        except OSError:
            raise DataValidationError(message='Value must be an address of this server with a port that is not in use',
                                      name=prop, value=value)

    def _check_name(self, ram_key, value, prop):
        """Check that value is the name of a stored object, for a setting that refers to one.

        :param ram_key: Kind of object, such as 'planners'
        :param value: Name to look for
        :param prop: Setting that the error names
        :raises DataValidationError: no object of this kind has the name
        """
        if not self.find_object(ram_key, dict(name=value)):
            raise DataValidationError(message=f'Value must be the name of one of the {ram_key}', name=prop, value=value)

    async def update_global_agent_config(self, access: dict, sleep_min: int = None, sleep_max: int = None, watchdog: int = None,
                                         untrusted_timer: int = None, implant_name: str = None, architecture: str = None,
                                         bootstrap_abilities: List[str] = None, deadman_abilities=None):
        """Set the defaults of new agents. The lists of abilities change as select_ability_ids says.

        Nothing is set before every value is checked and ready. A name that is saved already may stay, because the agents page
        sends every setting, also those that the user has not changed.
        """
        numbers = dict(sleep_min=sleep_min, sleep_max=sleep_max, untrusted_timer=untrusted_timer, watchdog=watchdog)
        names = dict(implant_name=implant_name, architecture=architecture)  # they become a part of commands
        lists = dict(bootstrap_abilities=bootstrap_abilities, deadman_abilities=deadman_abilities)

        for name, value in numbers.items():
            if value is not None:
                validation.check_positive_integer(value, name=name)
        for name, value in names.items():
            if value is not None and value != self._config_interface.get_config(name='agents', prop=name):
                validation.check_plain_name(value, name=name)
        settings = {name: value for name, value in {**numbers, **names}.items() if value is not None}
        for name, ability_ids in lists.items():
            if ability_ids is not None:
                settings[name] = await self._select_abilities(ability_ids, name, access)
        for name, value in settings.items():
            self._config_interface.set_config(name='agents', prop=name, value=value)

    async def _select_abilities(self, ability_id_list, prop, access):
        """The new list of abilities for the specified agent config property."""
        requested = [ability_id.strip() for ability_id in ability_id_list]
        current = self._config_interface.get_ids(prop, name='agents')
        abilities_to_set = select_ability_ids(requested, current, await self._data_svc.locate('abilities'), access)

        for ability_id in set(filter(None, requested)).difference(abilities_to_set):
            self.log.debug('Could not find ability with id "%s"', ability_id)

        return abilities_to_set
