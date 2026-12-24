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

"""Every request that the web pages send to the API goes to a route that this server has."""

import re
from pathlib import Path
from unittest import mock

import pytest

from app.api.v2 import make_app

SOURCES = Path(__file__).parents[3] / 'plugins' / 'magma' / 'src'
# $api.get("..."), $api.patch(`...${id}...`), also with the address on the next line
REQUEST = re.compile(r"""\$api\s*\.\s*(get|post|put|patch|delete)\(\s*(["'`])(/api/v2/.*?)\2""")
ANY_REQUEST = re.compile(r'\$api\s*\.\s*(?:get|post|put|patch|delete)\(')
OTHER_REQUEST = re.compile(r"""\$api\s*\.\s*(?:get|post|put|patch|delete)\(\s*(["'`])/(?!api/v2/)""")
PLACEHOLDER = re.compile(r'\$\{(?:[^{}]|\{[^{}]*\})*\}')
VALUE = '<value>'


def _find_requests() -> tuple[set[tuple[str, str]], list[str]]:
    """The requests of all pages as (method, address), and those whose address this test cannot read."""
    requests, unread = set(), []
    for path in sorted([*SOURCES.rglob('*.vue'), *SOURCES.rglob('*.js')]):
        if 'tests' in path.relative_to(SOURCES).parts:
            continue
        text = path.read_text(encoding='utf-8')
        found = REQUEST.findall(text)
        requests.update((method.upper(), PLACEHOLDER.sub(VALUE, address).split('?')[0]) for method, _, address in found)
        if len(ANY_REQUEST.findall(text)) != len(found) + len(OTHER_REQUEST.findall(text)):
            unread.append(path.name)
    return requests, unread


def _has_route(router, method: str, address: str) -> bool:
    """Whether a route of the API takes this method and this address. A value can also be a word of the route: report or event-logs."""
    parts = address.split('/')
    for route in router.routes():
        known = route.resource.canonical.split('/')
        if route.method in (method, '*') and len(known) == len(parts) and \
                all(VALUE in part or '{' in word or part == word for part, word in zip(parts, known)):
            return True
    return False


@pytest.mark.skipif(not SOURCES.is_dir(), reason='The web pages (plugins/magma) are not there')
def test_the_pages_ask_only_for_routes_of_this_server():
    router = make_app(mock.MagicMock()).router
    requests, unread = _find_requests()
    missing = [f'{method} {address}' for method, address in sorted(requests) if not _has_route(router, method, address.removeprefix('/api/v2'))]
    assert missing == []
    assert unread == []
    # As many as today. Lower it only with a reason.
    assert len(requests) >= 55
