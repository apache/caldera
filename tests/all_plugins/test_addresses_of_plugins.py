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

"""Whoever manages a plugin asks /api/v2/plugins/<its name>/. Its older addresses are gone: they answer 404 and nothing names them. The
older ones are those of release 5.3.0, tests/api/v2/old_api_routes.json; those of today come from the plugins that are turned on."""

import json
import re

import pytest

from app.utility.base_service import BaseService
from tests.all_plugins.ask_pages import OWN, RED, add_things, data_svc
from tests.all_plugins.plugin_files import API, PLUGINS, ROOT, web_files
from tests.api.v2.old_api import ROUTES, read, without_table


RELEASE = read(ROUTES)['plugins']
# The addresses of a plugin that are not below /api/v2, and who needs them there. Nobody can manage anything at one of them.
OUTSIDE = {
    '/plugins/emu/beacons': 'an agent reports here',
    '/debrief': 'files of its page', '/logodebrief': 'the pictures of its reports', '/docs': 'the manual', '/plugin/training/assets': 'files of its page',
    '/plugin/fieldmanual/gui': 'opens the manual, which is the same for everybody',
    '/plugin/training/solution-guides/certificates/{cert_name}': 'a page to read, which a link opens',
    '/plugin/training/solution-guides/certificates/{cert_name}/badges/{badge_name}/flags/{flag_name}': 'a page to read, which a link opens',
}
MAY_BE_MISSING = {'/docs'}  # is there when the manual has been made


def _routes():
    """(method, address) of every route that the plugins have added, folders with files too."""
    return {(route.method, route.resource.canonical) for route in BaseService.get_service('app_svc').plugin_routes if route.method != 'HEAD'}


def _of_the_last_release(plugin_names):
    return {(name, *row.split(' ', 1)) for name, rows in RELEASE.items() if name in plugin_names for row in rows}


async def test_every_address_is_in_the_api_or_has_a_reason(server, plugin_names):
    addresses = {address for _, address in _routes()}
    assert len([address for address in addresses if address.startswith(API)]) >= 30
    assert {address for address in addresses if not address.startswith(API)} - set(OUTSIDE) == set(), 'Put it below /api/v2, or say why not'
    if plugin_names == PLUGINS:
        assert set(OUTSIDE) - addresses <= MAY_BE_MISSING, 'These need no line in OUTSIDE any more'


async def test_every_older_address_is_gone(server, plugin_names):
    """Every one that no plugin has any more is answered with 404, whatever is asked, and changes nothing."""
    await add_things()
    there, wrong, asked = {address for _, address in _routes()}, {}, 0
    before = json.dumps({kind: [obj.display for obj in objects] for kind, objects in data_svc().ram.items()}, default=str)
    for name, method, address in sorted(_of_the_last_release(plugin_names)):
        if address in there:
            assert address in OUTSIDE, address
            continue
        if address.count('/') == 1:
            continue  # it was a folder with files; any address with only one part shows the web interface
        for used in ('GET', 'POST', 'PUT', 'DELETE') if method == '*' else (method,):
            asked += 1
            async with server.request(used, re.sub(r'{\w+}', OWN, address), headers=RED, json=dict(name=OWN), allow_redirects=False) as answer:
                if answer.status != 404:
                    wrong[name, used, address] = answer.status, (await answer.text())[:100]
    assert asked >= 40
    assert wrong == {}
    assert json.dumps({kind: [obj.display for obj in objects] for kind, objects in data_svc().ram.items()}, default=str) == before


def test_no_page_names_an_older_address(plugin_names):
    """Neither a page nor a script nor the manual of a plugin, whichever plugin has the address. Only the table of the older and the new requests does."""
    gone = {address for _, _, address in _of_the_last_release(plugin_names) if address.count('/') > 1} - set(OUTSIDE)
    names = re.compile('|'.join(sorted((re.sub(r'\\{\w+\\}', r'[^/\\s]+', re.escape(address)) + r'(?![\w/-])' for address in gone), reverse=True)))
    texts = web_files(ROOT, plugin_names)
    texts.update((path.relative_to(ROOT).as_posix(), path.read_text(encoding='utf-8')) for name in plugin_names
                 for pattern in ('*.md', 'docs/**/*.md', 'sphinx-docs/**/*.md', 'sphinx-docs/**/*.rst') for path in (ROOT / 'plugins' / name).glob(pattern))
    assert len(gone) >= 35 and len(texts) >= 60
    assert {(file, found[0]) for file, text in texts.items() for found in names.finditer(without_table(file, text))} == set()


@pytest.mark.parametrize('headers', [dict(), dict(KEY='wrong')])
async def test_every_address_of_a_plugin_in_the_api_needs_a_login(server, headers):
    """Those that only read, too."""
    answers = {}
    for method, address in sorted(_routes()):
        if address.startswith(API):
            for used in ('GET', 'POST') if method == '*' else (method,):
                async with server.request(used, re.sub(r'{\w+}', OWN, address), headers=headers, json={}, allow_redirects=False) as answer:
                    answers[used, address] = answer.status
    assert answers and {route: status for route, status in answers.items() if status != 401} == {}
