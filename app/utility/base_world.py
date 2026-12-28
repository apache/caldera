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

import binascii
import string
import re
import yaml
import logging
import subprocess
import packaging.version
from base64 import b64encode, b64decode
from datetime import datetime, timezone
from importlib import import_module
from random import randint, choice
from enum import Enum

import marshmallow as ma

from app.utility.config_util import hash_config_creds, write_config_file

MAX_ERROR_LENGTH = 1000  # characters of an error that a report shows

# a setting that is a number of seconds -> its lowest value, and the one in the shipped file
SECONDS = dict(ability_refresh=(1, 60), sleep_max=(0, 60), sleep_min=(0, 30), untrusted_timer=(0, 90), watchdog=(0, 0))


class BaseWorld:
    """
    A collection of base static functions for service & object module usage
    """

    _app_configuration = dict()
    _unusable_settings = dict()  # (configuration, setting) -> its value that the log has named

    re_base64 = re.compile('[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}', flags=re.DOTALL)
    TIME_FORMAT = '%Y-%m-%dT%H:%M:%SZ'

    @staticmethod
    def apply_config(name, config, apply_hash=False, overwrite_path=''):
        """
        Hashes credentials and API keys if needed. Overwrites config at path with secure
        version if any changes are made. If the file cannot be written, the config is applied anyway.
        """
        if apply_hash:
            changes_made = hash_config_creds(config)
            if changes_made and overwrite_path:
                logging.debug(f'Overwriting config file {overwrite_path} with secure values')
                try:
                    write_config_file(overwrite_path, yaml.safe_dump(config, default_flow_style=False))
                except OSError as e:
                    logging.warning(f'Could not write {overwrite_path}, so its passwords and API keys may still be there in '
                                    f'plain text. They work as usual. {type(e).__name__}: {e}')
        BaseWorld._app_configuration[name] = config

    @staticmethod
    def clear_config():
        """Forget all settings that apply_config() has set, and which of them the log has named as not usable. Tests start and end with it."""
        BaseWorld._app_configuration = {}
        BaseWorld._unusable_settings = {}

    @staticmethod
    def get_config(prop=None, name=None):
        name = name if name else 'main'
        if prop:
            return BaseWorld._app_configuration[name].get(prop)
        return BaseWorld._app_configuration[name]

    @classmethod
    def get_seconds(cls, prop: str, name: str = 'main') -> int:
        """A setting that is a number of seconds, for work that must go on whatever the setting holds. Up to 5.3.0 the server also
        saved other values in its settings files: a number as text counts as the number, and for one that is none the shipped value does."""
        lowest, shipped = SECONDS[prop]

        def convert(value):
            """Return value as a whole number of seconds, or None if it is below the lowest one allowed or is true or false."""
            seconds = int(value)
            float(seconds)  # the clock of the event loop needs one
            return None if isinstance(value, bool) or seconds < lowest else seconds  # YAML takes a word such as off for a bool
        return cls._get_usable_config(prop, name, convert, shipped, 'a number of seconds from %d on' % lowest)

    @classmethod
    def get_ids(cls, prop: str, name: str = 'main') -> list:
        """A setting that is a list of ids, for work that must go on whatever the setting holds. If it is none, no id counts, also
        not the shipped ones: what an id stands for may run on an agent, and nobody asked for that."""
        return cls._get_usable_config(prop, name, lambda value: None if value and isinstance(value, str) else list(value or ()), [], 'a list of ids')

    @classmethod
    def _get_usable_config(cls, prop, name, convert, otherwise, wanted):
        """The setting as convert returns it. If that is None or an error, `otherwise` counts and the log names the setting, but once
        for each value: this is asked for whenever an agent calls."""
        value = usable = None
        try:
            value = cls.get_config(prop, name)
            usable = convert(value)
        except (AttributeError, OverflowError, TypeError, ValueError):  # the first one: the settings file holds no settings
            pass
        named = BaseWorld._unusable_settings
        if usable is not None:
            named.pop((name, prop), None)
            return usable
        if named.get((name, prop), ...) is not value:
            named[name, prop] = value
            logging.warning('The setting %s is not %s: %r. The server uses %r instead.' % (prop, wanted, value, otherwise))
        return otherwise

    @staticmethod
    def set_config(name, prop, value):
        if value is not None:
            logging.debug('Configuration (%s) update, setting %s=%s' % (name, prop, value))
            BaseWorld._app_configuration[name][prop] = value

    @staticmethod
    def decode_bytes(s, strip_newlines=True):
        decoded = b64decode(s).decode('utf-8', errors='ignore')
        return decoded.replace('\r\n', '').replace('\n', '') if strip_newlines else decoded

    @staticmethod
    def encode_string(s):
        return str(b64encode(s.encode()), 'utf-8')

    @staticmethod
    def jitter(fraction):
        i = fraction.split('/')
        min, max = int(i[0]), int(i[1])
        if min > max:
            logging.warning(f'Jitter range max value (max={max}) less than min value (min={min}). Using min={max} and max={min}.')
            min, max = max, min
        return randint(min, max)

    @staticmethod
    def create_logger(name):
        return logging.getLogger(name)

    @staticmethod
    def strip_yml(path):
        if path:
            with open(path, encoding='utf-8') as seed:
                return list(yaml.load_all(seed, Loader=yaml.FullLoader))
        return []

    @staticmethod
    def get_current_timestamp(date_format=TIME_FORMAT):
        return datetime.now(timezone.utc).strftime(date_format)

    @staticmethod
    def get_timestamp_from_string(datetime_str, date_format=TIME_FORMAT):
        return datetime.strptime(datetime_str, date_format)

    @staticmethod
    def describe_error(error: BaseException) -> str:
        """The kind and the text of an error for a report. A long text, such as the output of a build, is cut; log the error itself."""
        text = repr(error)
        return text if len(text) <= MAX_ERROR_LENGTH else text[:MAX_ERROR_LENGTH] + '...'

    @staticmethod
    async def load_module(module_type, module_info):
        module = import_module(module_info['module'])
        return getattr(module, module_type)(module_info)

    @staticmethod
    def generate_name(size=16):
        return ''.join(choice(string.ascii_lowercase) for _ in range(size))

    @staticmethod
    def generate_number(size=6):
        return randint((10 ** (size - 1)), ((10 ** size) - 1))

    @staticmethod
    def is_base64(s):
        try:
            b64decode(s, validate=True)
            return True
        except binascii.Error:
            return False

    @staticmethod
    def is_uuid4(s):
        """True if the whole text s has the form of a UUID in small letters. Which version of UUID it is does not matter."""
        if BaseWorld.re_base64.fullmatch(s):
            return True
        return False

    @staticmethod
    def check_requirement(params):
        def check_module_version(module, version, attr=None, **kwargs):
            attr = attr if attr else '__version__'
            mod_version = getattr(import_module(module), attr, '')
            return compare_versions(mod_version, version)

        def check_program_version(command, version, **kwargs):
            output = subprocess.check_output(command.split(' '), stderr=subprocess.STDOUT, shell=False, timeout=10)
            return compare_versions(output.decode('utf-8'), version)

        def compare_versions(version_string, minimum_version):
            version = parse_version(version_string)
            return packaging.version.parse(version) >= packaging.version.parse(str(minimum_version))

        def parse_version(version_string, pattern=r'([0-9]+(?:\.[0-9]+)+)'):
            groups = re.search(pattern, version_string)
            if groups:
                return groups[1]
            return '0.0.0'

        checkers = dict(
            python_module=check_module_version,
            installed_program=check_program_version
        )

        try:
            requirement_type = params.get('type')
            return checkers[requirement_type](**params)
        except FileNotFoundError:
            return False
        except Exception as e:
            logging.getLogger('check_requirement').error(repr(e))
            return False

    class Access(Enum):
        APP = 0
        RED = 1
        BLUE = 2
        HIDDEN = 3

    class Privileges(Enum):
        User = 0
        Elevated = 1


class AccessSchema(ma.Schema):
    """The access of an object as JSON, by the name of a value of BaseWorld.Access: APP, RED, BLUE or HIDDEN. An ability can have one."""

    access = ma.fields.Enum(BaseWorld.Access)


class PrivilegesSchema(ma.Schema):
    """The rights of a process as JSON, by the name of a value of BaseWorld.Privileges: User or Elevated."""

    privilege = ma.fields.Enum(BaseWorld.Privileges)
