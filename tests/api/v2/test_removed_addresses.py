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

"""An address of the older API is answered with 410 and the place of its successor, whoever asks, and changes nothing. No file of ours
names one. The addresses are those of release 5.3.0, tests/api/v2/old_api_routes.json, so none is forgotten. One of them still reads:
test_older_api.py."""

import json
import re
from pathlib import Path

import aiohttp
import pytest
from aiohttp import hdrs, web

from app.utility.base_service import BaseService
from app.utility.older_interface import ADDRESS
from tests.api.v2.changes_page import KEYS
from tests.api.v2.old_api import MANUAL, ROUTES, TABLE, read, without_table

ROOT = Path(__file__).resolve().parents[3]
RELEASE = read(ROUTES)
METHODS = ('GET', 'HEAD', 'POST', 'PUT', 'PATCH', 'DELETE')
READS = ('POST', ADDRESS)
# What release 5.3.0 had and this one has not, and why it needs no answer of its own.
NOT_THE_API = {'/campaign/': 'a page of the older web interface', '/advanced/': 'a page of the older web interface',
               '/assets': 'is there when the web interface is built', '/beacon': 'a contact adds it', '/weather': 'a contact adds it'}
CALLERS = {'nobody': {}, 'wrong key': dict(KEY='wrong'), **{team: dict(KEY=key) for team, key in KEYS.items()}}
# Bodies with which the older API made, changed and deleted something, and one that it did not understand.
BODIES = [dict(json=dict(index='operations', name='new', group='red')), dict(json=dict(index='agents', paw='red', sleep_max=9)),
          dict(json=dict(index='agents', paw='red')), dict(data='{')]


@pytest.fixture
async def with_agent_files(server):
    folder = Path('exfil/host-red')
    folder.mkdir(parents=True)
    (folder / 'found.txt').write_text('found')
    return server


def _gone(app):
    """The addresses that release 5.3.0 had for its API: every method, and every value for the name in the address."""
    there = {route.resource.canonical for route in app.router.routes() if route.resource}
    gone = [row.split(' ', 1)[1] for row in RELEASE['core']]
    gone = [address for address in gone if address not in there and not address.startswith(tuple(NOT_THE_API))]
    return sorted({re.sub(r'{\w+}', name, address) for address in gone for name in (*RELEASE['kinds'], 'unknown', 'v1', 'v20', 'documents')})


def _state(server):
    objects = {kind: [obj.display for obj in objects] for kind, objects in server.data_svc.ram.items()}
    return json.dumps(objects, default=str, sort_keys=True), {str(path): path.read_bytes() for path in Path().rglob('*') if path.is_file()}


async def _ask(server, method, address, **options):
    async with server.client.request(method, address, allow_redirects=False, **options) as answer:
        return answer.status, answer.content_type, await answer.text()


async def test_each_one_says_so_and_changes_nothing(with_agent_files):
    server, wrong = with_agent_files, {}
    gone, before = _gone(server.client.app), _state(server)
    assert {'/api/rest', '/api/agents', '/file/download_exfil'} <= set(gone) and len(gone) >= 17
    for address in gone:
        for method in METHODS if address != ADDRESS else set(METHODS) - {READS[0]}:
            for name, headers in CALLERS.items():
                for body in BODIES if address == '/api/rest' else [dict(params=dict(file='ZXhmaWwvaG9zdC1yZWQvZm91bmQudHh0'))]:
                    status, content_type, text = await _ask(server, method, address, headers=headers, **body)
                    told = method == 'HEAD' or '/api/v2' in json.dumps(json.loads(text)['details'])
                    if (status, content_type, told) != (410, 'application/json', True):
                        wrong[method, address, name] = status, content_type, text[:100]
    assert wrong == {}
    assert _state(server) == before


@pytest.mark.parametrize('headers', CALLERS.values(), ids=CALLERS)
async def test_a_payload_sent_the_older_way(with_agent_files, headers):
    """The older web interface sent it to the address for the files of agents, with the name of the folder."""
    before, form = _state(with_agent_files), aiohttp.FormData()
    form.add_field('file', b'new', filename='new.txt')
    status, _, text = await _ask(with_agent_files, 'POST', '/file/upload', data=form, headers=dict(headers, Directory='payloads'))
    assert (status, '/api/v2' in text) == (410, True)
    assert _state(with_agent_files) == before


async def test_a_plugin_can_have_an_address_like_one_of_them(with_agent_files):
    """A plugin that somebody else wrote may have an address beside /api/v2. It answers there, also at one that core had."""
    async def answer(_):
        return web.Response(text='the plugin')
    app, gone = web.Application(), _gone(with_agent_files.client.app)
    own = ['/api/demo', '/api/demo/things', *gone]
    for address in own:
        app.router.add_route(hdrs.METH_ANY, address, answer)
    plugin_routes = BaseService.get_service('app_svc').plugin_routes
    await plugin_routes.swap('demo', app)
    assert {(await _ask(with_agent_files, 'POST', address))[::2] for address in own} == {(200, 'the plugin')}
    await plugin_routes.swap('demo', None)
    assert {(await _ask(with_agent_files, *READS))[0]} == {401}
    assert {(await _ask(with_agent_files, 'POST', address))[0] for address in gone if address != ADDRESS} == {410}


async def test_the_web_page_answers_for_no_address_of_an_api(with_agent_files):
    """It answers with 200 at any address that nobody else has. A program that asks below /api/ would take that for a success."""
    gone = [address for address in _gone(with_agent_files.client.app) if address.startswith('/api/')]
    asked = ['/api/', '/api/docs/', '/api/docs/more', *(address + more for address in gone for more in ('/', '/more', '/more/of/it'))]
    assert len(asked) >= 40
    answers = {address: (await _ask(with_agent_files, 'GET', address))[0] for address in asked}
    assert {address: status for address, status in answers.items() if status != 404} == {}


async def test_the_addresses_of_the_api_and_its_manual_are_no_such(with_agent_files):
    for address in ('/api/v2/health', '/api/docs', '/api/docs/swagger.json'):
        assert (await _ask(with_agent_files, 'GET', address, headers=CALLERS['red']))[0] == 200, address


ENDINGS = ('.py', '.js', '.mjs', '.vue', '.html', '.md', '.rst', '.yml', '.yaml', '.json', '.sh', '.ps1', '.go')
# Libraries, pages that were built and the texts of ATT&CK. And our tests: they have to name an address to ask it.
NOT_READ = {'node_modules', 'dist', '_build', 'swagger', 'package-lock.json', '.git', 'attack18_cache.json', 'tests'}
# An address of another server is no address of ours: https://example.com/api/things. One of this server can have a name to fill in.
OTHER_SERVER = re.compile(r'https?://(?!localhost|127\.0\.0\.1|0\.0\.0\.0|[$#{<\[])[\w.-]+\.[a-z]{2,}(?::\d+)?/\S*')
OLD_API = re.compile(r'(?<!app/)(?<!tests/)(?<![\w.-])api/(?!v2\b|docs\b)[\w{$<*]|\bfile/download_exfil\b')  # app/api is a folder of ours


STILL_NAME_ONE = {'app/api/older_api.py': 'answers there', 'app/utility/older_interface.py': 'finds who uses it',
                  'static/js/shared.js': 'an older page calls restRequest() without an address',
                  'plugins/fieldmanual/sphinx-docs/Update-Your-Own-Plugin.md': 'tells people with a plugin of their own what to change'}


def _names_one(line):
    return bool(OLD_API.search(OTHER_SERVER.sub('', line)))


def test_nothing_names_one():
    """The program, the pages, the settings, the tools and the manual, which has a table of the older and the new requests. Of a plugin that is
    not here nothing can be read. The files in STILL_NAME_ONE go with the rest of the older API."""
    files = [path for top in ('app', 'static', 'conf', 'tools', 'plugins', 'server.py', 'README.md') for path in (ROOT / top, *(ROOT / top).rglob('*'))
             if path.is_file() and path.suffix in ENDINGS and not NOT_READ & set(path.relative_to(ROOT).parts)]
    assert len(files) >= 150, len(files)
    found = {'%s:%d' % (path.relative_to(ROOT), number): line.strip()[:120] for path in files
             for number, line in enumerate(without_table(path.relative_to(ROOT).as_posix(), path.read_text(encoding='utf-8', errors='replace')).splitlines(), 1)
             if _names_one(line)}
    here = {place: line for place, line in found.items() if place.split(':')[0] not in STILL_NAME_ONE}
    assert here == {}
    there = {name for name in STILL_NAME_ONE if (ROOT / name).is_file() or not name.startswith('plugins/')}
    assert {place.split(':')[0] for place in found} == there, 'Take a file that names none off the list'
    assert not (ROOT / MANUAL).is_file() or TABLE in (ROOT / MANUAL).read_text(encoding='utf-8'), 'The table is gone, or has another title'


def test_only_the_table_of_the_manual_is_left_out():
    text = 'before%safter' % TABLE
    assert (without_table(MANUAL, text), without_table('README.md', text)) == ('before', text)


@pytest.mark.parametrize('line, names_one', [
    ("fetch('/api/rest')", True), ("`${url}/api/rest`", True), ('POST http://localhost:8888/api/rest', True), ('see `api/agents`', True),
    ('$server/file/download_exfil?file=x', True), ("apiV2('GET', '/api/v2/agents')", False), ('/api/docs', False),
    ('https://api.example.com/api/things', False), ('from app.api.rest_api import RestApi', False), ("'/file/download'", False)])
def test_what_counts_as_a_name(line, names_one):
    assert _names_one(line) == names_one
