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

import re
from urllib.parse import urlsplit

from app.api.v2.errors import DataValidationError

HTTP_ADDRESS = re.compile(r'https?://([a-z0-9_][a-z0-9_.-]*|\[[0-9a-f:.]+])(:[0-9]{1,5})?(/[a-z0-9._~/-]*)?',
                          flags=re.ASCII | re.IGNORECASE)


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


def check_http_address(value, name=None):
    """Accepts http(s)://host[:port][/path]. The address becomes a part of the commands that start an agent, so no other
    characters are accepted."""
    try:
        valid = HTTP_ADDRESS.fullmatch(value) and urlsplit(value).port != 0
    except (TypeError, ValueError):  # not text, or an IPv6 address or a port that does not exist
        valid = False
    if not valid:
        raise DataValidationError(
            message='Value must be an address like http://10.10.10.10:8888',
            name=name,
            value=value
        )


def check_seconds(value, name=None):
    """Accepts the text of a whole number from 1 to 999999999."""
    if not isinstance(value, str) or not re.fullmatch('[1-9][0-9]{0,8}', value):
        raise DataValidationError(
            message='Value must be a whole number of seconds from 1 to 999999999',
            name=name,
            value=value
        )
