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

import ipaddress
import re
from urllib.parse import urlsplit

from app.api.v2.errors import DataValidationError

FLAGS = re.ASCII | re.IGNORECASE
HTTP_ADDRESS = re.compile(r'https?://([a-z0-9_][a-z0-9_.-]*|\[[0-9a-f:.]+])(:[0-9]{1,5})?(/[a-z0-9._~/-]*)?', FLAGS)
HOST_NAME = re.compile(r'[a-z0-9_][a-z0-9_-]{0,62}(\.[a-z0-9_-]{1,63})*', FLAGS)
IP_ADDRESS = re.compile(r'[0-9.]+|[0-9a-f.]*:[0-9a-f.:]*', FLAGS)
PLAIN_NAME = re.compile(r'[a-z0-9_][a-z0-9_.-]{0,127}', FLAGS)
WEB_PATH = re.compile(r'(/[a-z0-9_~-][a-z0-9_.~-]*)+', FLAGS)
# the first parts of the web paths that the server answers, then those of the pages of the web interface
SERVER_PATHS = ('advanced', 'api', 'assets', 'beacon', 'campaign', 'enter', 'file', 'gui', 'logout', 'plugin', 'static',
                'abilities', 'adversaries', 'agents', 'contacts', 'docs', 'exfilledfiles', 'factsources', 'login', 'objectives',
                'obfuscators', 'operations', 'payloads', 'planners', 'plugins', 'schedules', 'settings')


def _is_integer(value):
    return isinstance(value, int)


def _is_string(value):
    return isinstance(value, (str, bytes))


def check_positive_integer(value, name=None):
    if not _is_integer(value) or value < 0:
        raise DataValidationError(
            message='Value must be a positive integer',
            name=name,
            value=value,
        )


def check_not_empty_string(value, name=None):
    if not _is_string(value) or len(value) == 0:
        raise DataValidationError(
            message='Value must be a non-empty string',
            name=name,
            value=value
        )


def _is_whole_number(value, minimum, maximum):
    return re.fullmatch('0|[1-9][0-9]{0,8}', value) is not None and minimum <= int(value) <= maximum


def _is_host_name(value):
    return HOST_NAME.fullmatch(value) is not None and len(value) < 254 and not IP_ADDRESS.fullmatch(value)


def _is_host(value):
    if not IP_ADDRESS.fullmatch(value):
        return _is_host_name(value)
    try:
        return bool(ipaddress.ip_address(value))
    except ValueError:
        return False


def _is_host_and_port(value):
    host, _, port = value.rpartition(':')
    return ':' not in host and _is_host(host) and _is_whole_number(port, 1, 65535)


def _is_http_address(value):
    try:
        return HTTP_ADDRESS.fullmatch(value) is not None and urlsplit(value).port != 0
    except ValueError:  # an IPv6 address or a port that does not exist
        return False


# The functions below take the text of a new value -> the value to store. Names, addresses and paths have plain characters only.

def _checked(value, valid, message, name):
    if not valid:
        raise DataValidationError(message=f'Value must be {message}', name=name, value=value)
    return value


def check_whole_number(value, name=None, minimum=1, maximum=999999999):
    return int(_checked(value, _is_whole_number(value, minimum, maximum),
                        f'a whole number from {minimum} to {maximum}', name))


def check_days(value, name=None):
    """Takes a part of a day too: '0.5' is 12 hours."""
    valid = re.fullmatch('[0-9]{1,3}([.][0-9]{1,3})?', value) is not None and 0.1 <= float(value) <= 365
    checked = float(_checked(value, valid, 'a number of days from 0.1 to 365', name))
    return int(checked) if checked.is_integer() else checked


def check_http_address(value, name=None):
    return _checked(value, _is_http_address(value), 'an address like http://10.10.10.10:8888', name)


def check_host_name(value, name=None):
    return _checked(value, _is_host_name(value), 'a host name', name)


def check_host(value, name=None):
    return _checked(value, _is_host(value), 'a host name or an IP address', name)


def check_host_and_port(value, name=None):
    return _checked(value, _is_host_and_port(value), 'a host and a port like 0.0.0.0:7010', name)


def check_ip_address_and_port(value, name=None):
    """Takes no host name, because a name can stand for several addresses."""
    valid = _is_host_and_port(value) and IP_ADDRESS.fullmatch(value.rpartition(':')[0]) is not None
    return _checked(value, valid, 'an IP address and a port like 0.0.0.0:7012', name)


def check_web_path(value, name=None):
    valid = WEB_PATH.fullmatch(value) is not None and value.split('/')[1] not in SERVER_PATHS
    return _checked(value, valid, 'a path like /weather that the server does not use itself', name)


def check_plain_name(value, name=None):
    return _checked(value, PLAIN_NAME.fullmatch(value) is not None, 'a name of letters, digits, ".", "_" and "-"', name)


def check_plain_names(value, name=None):
    """Takes names with commas between them -> the list of names. No text gives an empty list."""
    return [check_plain_name(part.strip(), name) for part in value.split(',') if part.strip()]
