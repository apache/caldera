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
# $api.get("..."), $api.head("..."), $api.patch(`...${id}...`), also with the address on the next line: whatever is called on $api
REQUEST = re.compile(r"""\$api\s*\.\s*(\w+)\(\s*(["'`])(/api/v2/.*?)\2""")
ANY_REQUEST = re.compile(r'\$api\s*\.\s*\w+\(')
OTHER_REQUEST = re.compile(r"""\$api\s*\.\s*\w+\(\s*(["'`])/(?!api/v2/)""")
PLACEHOLDER = re.compile(r'\$\{(?:[^{}]|\{[^{}]*\})*\}')
VALUE = '<value>'
needs_pages = pytest.mark.skipif(not SOURCES.is_dir(), reason='The web pages (plugins/magma) are not there')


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


@needs_pages
def test_the_pages_ask_only_for_routes_of_this_server():
    router = make_app(mock.MagicMock()).router
    requests, unread = _find_requests()
    missing = [f'{method} {address}' for method, address in sorted(requests) if not _has_route(router, method, address.removeprefix('/api/v2'))]
    assert missing == []
    assert unread == []
    # As many as today. Lower it only with a reason.
    assert len(requests) >= 57


@needs_pages
async def test_what_they_read_by_name_is_there(api_v2_client, api_cookies):
    """A route takes any word in the place of a parameter, such as `main` in /config/{name}. So each address without a value of the page is read."""
    addresses = sorted((method, address) for method, address in _find_requests()[0] if method in ('GET', 'HEAD') and VALUE not in address)
    answers = {(method, address): (await api_v2_client.request(method, address, cookies=api_cookies)).status for method, address in addresses}
    assert {request: status for request, status in answers.items() if status != 200} == {}
    assert len(answers) >= 18
