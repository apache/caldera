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

"""Every request that the web pages send to the API goes to a route that this server has.

A page sends its requests with $api or axios. A use of these, or of what a browser has for it, that the test cannot read is a failure,
because its address may not exist. It does not know a client that comes from another file under another name, nor what a value of the page
in an address is.
"""

import re
from pathlib import Path
from unittest import mock

import pytest

from app.api.v2 import make_app

SOURCES = Path(__file__).parents[3] / 'plugins' / 'magma' / 'src'
COPIES = 'plugins/'  # in SOURCES, once the pages are built: the pages of the other plugins. Their requests count too, but how they are written is up to them
# $api.get("..."), $api.head("..."), $api.patch(`...${id}...`), also with the address on the next line: whatever is called on $api. The text
# has to be the whole address: a comma or the closing bracket comes after it
ADDRESS = r"""\$api\s*\.\s*(\w+)\(\s*(["'`])(/%s(?:(?!\2).)*)\2(?=\s*[,)])"""
REQUEST, OTHER_REQUEST = re.compile(ADDRESS % 'api/v2/'), re.compile(ADDRESS % '(?!api/v2/)')
# By these names a page sends a request. Each use that is none of those here is one that this test cannot read
CLIENT = re.compile(r'\$api\b|\baxios\b|\bfetch\s*\(|\bXMLHttpRequest\b')
MADE = re.compile(r"""import axios from "axios"|const \$api = (?:axios\.create\(|inject\("\$api"\))|provide\("\$api", \$api\)""")
GIVEN = re.compile(r'(\w+)\((?:[^()]*,)?\s*\$api(?=\s*[,)])')  # to a function, which has to call it $api too:
TAKEN = re.compile(r'(\w+)(?: = (?:async )?)?\((?:[^()]*,)?\s*\$api\s*(?:,[^()]*)?\)\s*(?:=>|\{)')
PLACEHOLDER = re.compile(r'\$\{(?:[^{}]|\{[^{}]*\})*\}')
VALUE = '<value>'
QUOTES = '"', "'", '`'
needs_pages = pytest.mark.skipif(not SOURCES.is_dir(), reason='The web pages (plugins/magma) are not there')


def _page_files() -> dict[str, str]:
    """The source files of the pages, without their tests -> what is in them."""
    return {path.relative_to(SOURCES).as_posix(): path.read_text(encoding='utf-8') for path in sorted([*SOURCES.rglob('*.vue'), *SOURCES.rglob('*.js')])
            if 'tests' not in path.relative_to(SOURCES).parts}


def _find_requests(files: dict[str, str]) -> tuple[set[tuple[str, str]], list[tuple[str, str]]]:
    """The requests of all pages as (method, address), and what this test cannot read, as (file, code)."""
    requests, unread = set(), []
    takes_it = {name for text in files.values() for name in TAKEN.findall(text)}
    for name, text in files.items():
        requests.update((method.upper(), PLACEHOLDER.sub(VALUE, address).split('?')[0]) for method, _, address in REQUEST.findall(text))
        for known in (REQUEST, OTHER_REQUEST, MADE, TAKEN):
            text = known.sub('', text)
        unread += [(name, function) for function in GIVEN.findall(text) if function not in takes_it]
        text = GIVEN.sub('', text)
        unread += [(name, text[use.start():].split('\n')[0]) for use in CLIENT.finditer(text)]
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
    requests, unread = _find_requests(_page_files())
    missing = [f'{method} {address}' for method, address in sorted(requests) if not _has_route(router, method, address.removeprefix('/api/v2'))]
    assert missing == []
    assert [use for use in unread if not use[0].startswith(COPIES)] == []
    # As many as today. Lower it only with a reason.
    assert len(requests) >= 57


@pytest.mark.parametrize('code', [
    '$api({ url: "/api/v2/x" })', '$api?.get("/api/v2/x")', '$api["get"]("/api/v2/x")', '$api.get(address)', '$api.get("x")', '$api.get?.("/api/v2/x")',
    'const { get } = $api;', 'const client = $api;', 'const get = $api.get;', '$api\n  .request({ url: "/api/v2/x" })', 'axios.get("/api/v2/x")',
    'const client = axios.create({});', 'load($api);\nfunction load(client) {}', 'load(1, $api);', 'fetch("/api/v2/x")', 'new XMLHttpRequest()',
    *('$api.get(%s/api/v2/x%s%s)' % (quote, quote, more) for quote in QUOTES for more in (
        ' + "/y"', '\n  + y, z', '.concat("/y")', '.replace("x", "y"), z', '[0]', ' || "/api/v2/y"', ' ? "/api/v2/y" : "/api/v2/z"', '\n  .trim()')),
    '$api.get("/api" + "/v2/x")', '$api.get("/" + address)', '$api.get(`/api/v2/${x ? `y` : `z`}`)', '$api.get("/api/v2/x" + (y), "z")',
])
def test_a_use_that_it_cannot_read_is_told(code):
    assert _find_requests({'page': code})[1] != []


@pytest.mark.parametrize('code, requests', [
    ('$api.get("/api/v2/x")', {('GET', '/api/v2/x')}), ('$api\n  .put(\n  `/api/v2/${x.y}?z=1`, z)', {('PUT', '/api/v2/<value>')}), ('$api.get("/plugin/x")', set()),
    ('const $api = inject("$api");', set()), ('load(1, $api, 2);\nasync load(x, $api, y) {}', set()), ('load($api);\nconst load = async ($api) => $api.get("/plugin/x")', set()),
])
def test_a_use_that_it_can_read(code, requests):
    assert _find_requests({'page': code}) == (requests, [])


@needs_pages
async def test_what_they_read_by_name_is_there(api_v2_client, api_cookies):
    """A route takes any word in the place of a parameter, such as `main` in /config/{name}. So each address without a value of the page is read."""
    addresses = sorted((method, address) for method, address in _find_requests(_page_files())[0] if method in ('GET', 'HEAD') and VALUE not in address)
    answers = {(method, address): (await api_v2_client.request(method, address, cookies=api_cookies)).status for method, address in addresses}
    assert {request: status for request, status in answers.items() if status != 200} == {}
    # One less than before: the page with the operations hears of changes and asks no more for /operations/summary
    assert len(answers) >= 17
