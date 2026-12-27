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

"""Compares /api/v2 with the old API: for each thing that the old one did, a request of v2 has to do the same.

old_api_routes.json has every address and every action of release 5.3.0, so each of them needs a case in old_api_cases.py.
old_api_answers.json has what the old API answers and changes. A difference to it is a failure unless the case says why it is right. The
explanations are checked too: one that explains nothing has to go.

UPDATE_ANSWERS=1 writes the answers again, for a change of the objects or the cases. Read what has changed in them.
"""

import ast
import copy
import inspect
import json
import os
import re
import textwrap
from dataclasses import replace

import pytest

from app.api.rest_api import RestApi
from tests.api.v2.old_api import ANSWERS, ROUTES, Clock, Recorder, add_objects, compare, read
from tests.api.v2.old_api_cases import CASES, REFUSED, Request

LAST_RELEASE, RECORDED = read(ROUTES), read(ANSWERS)
HAS_COUNTERPART = [name for name, case in CASES.items() if case.new]
REFUSED_BY_V2 = [name for name in HAS_COUNTERPART if REFUSED['answer'] in CASES[name].different.values()]

# Addresses of release 5.3.0 that no case has and that are not in the app of a test, and why.
GONE = {'/campaign/': 'a page of the older web interface', '/advanced/': 'a page of the older web interface',
        '/assets': 'is there when the pages of the web interface are built', '/beacon': 'a contact adds it', '/weather': 'a contact adds it'}


@pytest.fixture
async def recorder(start_server, monkeypatch):
    Clock.start(monkeypatch)
    server = await start_server()
    await server.store_objects()
    await add_objects(server)
    return Recorder(server, monkeypatch)


def differences(name, new):
    case = CASES[name]
    unexplained, unused = compare(RECORDED[name], new, case.moved, case.different)
    return dict(unexplained=unexplained, explains_nothing=unused)


def actions_of_today():
    """The actions of /api/rest as its code lists them, empty when it is gone."""
    if not hasattr(RestApi, 'rest_core'):
        return set()
    tree = ast.parse(textwrap.dedent(inspect.getsource(inspect.getclosurevars(RestApi.rest_core).nonlocals['func'])))
    table = next(node.value for node in ast.walk(tree) if isinstance(node, ast.Assign) and node.targets[0].id == 'options')
    return {'%s %s' % (method.arg, action.arg) for method in table.keywords for action in method.value.keywords}


def leaves(value, path=()):
    """The path of each value in a request that is no object with values of its own. A list counts as one value."""
    if isinstance(value, dict) and value:
        return [leaf for name, part in value.items() for leaf in leaves(part, (*path, name))]
    return [path]


@pytest.mark.parametrize('name', [name for name, case in CASES.items() if not case.gone])
async def test_the_old_api_does_what_is_recorded(name, recorder):
    did = await recorder.ask(CASES[name].old, first=CASES[name].first)
    if os.getenv('UPDATE_ANSWERS'):
        RECORDED[name] = did
        ANSWERS.write_text(json.dumps({name: RECORDED[name] for name in CASES if name in RECORDED}, indent=1) + '\n')
    assert did == RECORDED[name]


@pytest.mark.parametrize('name', HAS_COUNTERPART)
async def test_v2_does_the_same(name, recorder):
    did = await recorder.ask(*CASES[name].new, first=CASES[name].first)
    assert differences(name, did) == dict(unexplained={}, explains_nothing=set())
    empty = {path for path, value in did.items() if path.startswith('answer') and value in ([], {}) and any(place.startswith(path + '/') for place in RECORDED[name])}
    assert empty == set(), 'A reason explains also a list of v2 that is empty. Give the server something to show there, in add_objects().'


@pytest.mark.parametrize('name', REFUSED_BY_V2)
async def test_what_v2_refuses_changes_nothing(name, recorder):
    """The reason for a difference covers all that the old API did, so it would also cover a part that v2 did before the refusal."""
    did = await recorder.ask(*CASES[name].new, first=CASES[name].first)
    assert did['status'] >= 400 and {path for path in did if path.partition('/')[0] not in ('status', 'answer')} == set()


def test_there_is_something_to_compare():
    """Two answers that are both empty are the same, whatever v2 does."""
    assert {name for name in set(HAS_COUNTERPART) - set(REFUSED_BY_V2)
            if all(value in ('', [], {}, None) for path, value in RECORDED[name].items() if path != 'status')} == set()


def test_every_action_has_a_case():
    recorded, today = set(LAST_RELEASE['actions']), actions_of_today()
    assert len(recorded) >= 24
    tried = {name: '%s %s' % (case.old.method, case.old.body['index']) for name, case in CASES.items() if case.old.path == '/api/rest'}
    assert (recorded | today) - set(tried.values()) == set()
    if today:
        assert {name for name, case in CASES.items() if case.gone} == {name for name, action in tried.items() if action in recorded - today}


def test_every_case_has_a_request_of_v2_or_says_why_not():
    """Each action that the old API still had needs at least one case with a request, whatever other cases say."""
    assert {name for name, case in CASES.items() if bool(case.new) == bool(case.ends)} == set()
    compared = {'%s %s' % (case.old.method, case.old.body['index']) for case in CASES.values() if case.new and case.old.path == '/api/rest'}
    assert set(LAST_RELEASE['actions']) - compared == set()


def test_every_kind_of_object_has_a_case(recorder):
    """A kind that came after release 5.3.0 needs none: nobody has used the old API for it."""
    core, plugins = set(LAST_RELEASE['kinds']), {kind for kinds in LAST_RELEASE['kinds_of_plugins'].values() for kind in kinds}
    assert len(core) >= 11 and len(plugins) >= 5
    assert {name.removeprefix('all ') for name in CASES if name.startswith('all ')} == core | plugins <= set(recorder.server.data_svc.ram)


def test_every_address_stays_or_has_a_case(recorder):
    assert len(LAST_RELEASE['core']) >= 27
    there = {(route.method, route.resource.canonical) for route in recorder.server.client.app.router.routes() if route.resource}
    tried = {(case.old.method, case.old.path.partition('?')[0]) for case in CASES.values()}
    replaced, explained = set(), set()
    for method, address in (row.split(' ', 1) for row in LAST_RELEASE['core']):
        pattern = re.compile(re.sub(r'\\{\w+\\}', '[^/]+', re.escape(address)))
        if any(method in ('*', used) and pattern.fullmatch(path) for used, path in tried):
            replaced.add(address)
        elif (method, address) not in there:
            explained.add(next((start for start in GONE if address.startswith(start)), address))
    assert explained == set(GONE), 'An address needs a case or a line in GONE, and a line there an address.'
    assert replaced >= {'/api/rest', '/api/{index}', '/file/download_exfil'}


async def test_the_lists_have_two_addresses(recorder):
    """GET /api/<kind> gives the same list as POST /api/rest, which the cases use."""
    for name, case in CASES.items():
        if name.startswith('all '):
            with_name = Request('GET', '/api/' + name.removeprefix('all '))
            assert await recorder.ask(with_name) == await recorder.ask(case.old)


@pytest.mark.parametrize('name, number, path', [
    pytest.param(name, number, path, id='%s without %s' % (name, '.'.join(path)))
    for name, case in CASES.items() if case.different.get('status') != REFUSED['status']
    for number, request in enumerate(case.new) for path in leaves(request.body or {}) if path])
async def test_a_value_that_v2_loses_is_noticed(name, number, path, recorder):
    """Each value of each request is left out once, as if v2 did not know its field."""
    requests, body = list(CASES[name].new), copy.deepcopy(CASES[name].new[number].body)
    holder = body
    for key in path[:-1]:
        holder = holder[key]
    del holder[path[-1]]
    requests[number] = replace(requests[number], body=body)
    assert differences(name, await recorder.ask(*requests, first=CASES[name].first)) != dict(unexplained={}, explains_nothing=set())


@pytest.mark.parametrize('name', [name for name, case in CASES.items() if any('?' in request.path for request in case.new)])
async def test_a_condition_that_v2_loses_is_noticed(name, recorder):
    """The same for a condition in the address."""
    requests = [replace(request, path=request.path.partition('?')[0]) for request in CASES[name].new]
    assert differences(name, await recorder.ask(*requests, first=CASES[name].first)) != dict(unexplained={}, explains_nothing=set())
