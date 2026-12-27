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

"""POST /api/rest still reads for plugins that were written before version 5.4.0. It changes nothing, whatever is sent, answers as before,
and shows nobody more than /api/v2 does. What release 5.3.0 could do there stands in tests/api/v2/old_api_routes.json and
old_api_cases.py, so none of it is forgotten. The objects and their fields come from the running server."""

import copy
import json
import logging
import re
from itertools import chain
from pathlib import Path

import pytest
from aiohttp import hdrs

from app.objects.c_plugin import Plugin
from app.service.auth_svc import NOT_FROM_OWN_PAGE
from app.utility import older_interface
from app.utility.base_world import BaseWorld
from app.utility.older_interface import ADDRESS, DOWNLOAD, LISTS, READS
from tests.api.v2.changes_page import KEYS, NAME
from tests.api.v2.old_api import ANSWERS, IDS, ROUTES, compare, read
from tests.api.v2.old_api_cases import CASES

RELEASE, RECORDED = read(ROUTES), read(ANSWERS)
NOT_IN_V2 = {'data_encoders'}  # /api/v2 has no list of these, so nobody gets one here either
CALLERS = {'nobody': {}, 'wrong key': dict(KEY='wrong'), **{team: dict(KEY=key) for team, key in KEYS.items()}}
METHODS = sorted(hdrs.METH_ALL - {hdrs.METH_CONNECT, hdrs.METH_OPTIONS})  # a tunnel, and what every address of this server answers with 200
OLD_BODIES = [case.old.body for case in CASES.values() if case.old.path == ADDRESS]
READING = [name for name, case in CASES.items() if (case.old.method, case.old.path) == ('POST', ADDRESS) and case.old.body['index'] in READS]
OTHER = dict(red='blue', blue='red')
# What each kind of object calls itself, so that a copy of it can get a name of its own
NAMES = ('paw', 'ability_id', 'adversary_id', 'planner_id', 'id', 'name')
OUTPUT = 'the output of '


async def ask(server, body, team='red', method='POST', **headers):
    async with server.client.request(method, ADDRESS, json=body, headers={**CALLERS[team], **headers}, allow_redirects=False) as answer:
        return answer.status, await (answer.json() if answer.content_type == 'application/json' else answer.text())


def id_of(obj):
    """The name of the field that tells this object from others, and its value."""
    return next((name, obj[name]) for name in IDS if obj.get(name))


@pytest.fixture
def of_each_team(recorder):
    """An object of each kind that only one team may see, and a profile for all that uses an ability and an objective of each team."""
    ram = recorder.server.data_svc.ram
    for kind in LISTS:
        first = ram[kind][0]
        for team in KEYS:
            own = copy.copy(first)
            own.access = BaseWorld.Access[team.upper()]
            for name in NAMES:
                if hasattr(own, name):
                    setattr(own, name, 'only ' + team)
            ram[kind].append(own)
    profile = copy.copy(ram['adversaries'][0])
    profile.access, profile.adversary_id, profile.objective = BaseWorld.Access.APP, 'for all', 'only blue'
    profile.atomic_ordering = ['only red', 'only blue', NAME]
    ram['adversaries'].append(profile)
    return recorder.server


def test_what_it_reads_is_in_v2_too(recorder):
    """The table says where. Each kind of object that 5.3.0 had is in it."""
    assert set(LISTS) == set(RELEASE['kinds']) - NOT_IN_V2 and len(READS) >= 12
    there = {re.sub('{.*?}', '{}', route.resource.canonical) for route in recorder.server.client.app.router.routes() if route.resource and route.method == 'GET'}
    named = {index: {re.sub('{.*?}', '{}', address) for address in re.findall(r'GET (/api/v2[\w/{}]+)', instead)} for index, instead in READS.items()}
    assert {index: addresses for index, addresses in named.items() if not addresses or addresses - there} == {}


@pytest.mark.parametrize('name', READING)
async def test_it_answers_as_before(name, recorder):
    case = CASES[name]
    did = await recorder.ask(case.old, first=case.first)
    assert {path.split('/')[0] for path in did} <= {'status', 'answer'}, 'It changed something'
    if case.old.body['index'] == 'exfil_files':  # as /api/v2 does, which also has the files that a contact puts into no folder of an operation
        assert compare(RECORDED[name], did, case.moved, case.different) == ({}, set())
    else:
        assert did == RECORDED[name]


async def test_nothing_that_is_sent_changes_anything(recorder):
    """Each thing that the older API could read or change, with each method and from each caller."""
    server, wrong, seen = recorder.server, {}, set()
    actions = [row.split()[1] for row in RELEASE['actions']]
    plain = [dict(index=index) for index in dict.fromkeys([*READS, *server.data_svc.ram, *actions, 'unknown', ''])]
    before = await recorder.look()
    assert len(plain) >= 30 and len(OLD_BODIES) >= 80 and len(READING) >= 25 and len(METHODS) >= 7
    for method in METHODS:
        for caller in CALLERS:
            for body in plain + OLD_BODIES:
                status, answer = await ask(server, body, caller, method)
                if method != 'POST':
                    right = status == 410
                elif caller not in KEYS:
                    right = status == 401
                elif body['index'] not in READS:
                    right = status == 410
                else:
                    right = status == 200 or body not in plain and status in (400, 403, 404) or body == dict(index='result') and status == 422
                if status == 410 and method != 'HEAD':
                    right &= '/api/v2' in json.dumps(answer['details'])
                seen.add(status)
                if not right:
                    wrong[method, caller, json.dumps(body)] = status, str(answer)[:100]
    assert wrong == {} and seen >= {200, 400, 401, 410, 422}
    assert await recorder.look() == before
    assert not recorder.saves.called


async def test_a_team_sees_in_a_list_what_v2_shows_it(of_each_team):
    """The only difference is the older form of a profile, and what stands in it is in the lists of /api/v2 as well."""
    server = of_each_team
    for team in KEYS:
        in_v2 = {}
        for kind in LISTS:
            status, objects = await server.request('GET', '/api/v2/' + kind, team)
            in_v2[kind] = {id_of(obj)[1]: obj for obj in objects}
            assert status == 200 and len(in_v2[kind]) == len(objects), kind
        for kind in LISTS:
            status, shown = await ask(server, dict(index=kind), team)
            assert status == 200 and {id_of(obj)[1] for obj in shown} == set(in_v2[kind]) and len(shown) == len(in_v2[kind]), kind
            assert 'only ' + team in in_v2[kind] and 'only ' + OTHER[team] not in in_v2[kind], kind
            for obj in shown:
                same = in_v2[kind][id_of(obj)[1]]
                if kind == 'adversaries':
                    steps, objective = obj.pop('atomic_ordering'), obj.pop('objective')
                    assert [step for step in steps if step != in_v2['abilities'].get(step['ability_id'])] == []
                    assert objective == in_v2['objectives'].get(same['objective'], same['objective'])
                    same = {name: value for name, value in same.items() if name not in ('atomic_ordering', 'objective')}
                assert obj == same, kind


async def test_a_team_gets_no_object_of_the_other_by_its_name(of_each_team):
    """Neither with each of its fields as a condition, nor with a team or a hidden value in the request."""
    server, refused = of_each_team, 0
    for team, other in OTHER.items():
        for kind in LISTS:
            hidden = next(obj for obj in server.data_svc.ram[kind] if obj.access == BaseWorld.Access[other.upper()])
            shown = json.loads(json.dumps(hidden.display, default=str))
            for name in shown:
                status, found = await ask(server, {'index': kind, name: shown[name]}, team)
                assert status == 200 and [obj for obj in found if 'only ' + other in id_of(obj)] == [], (kind, name)
            for access in (other.upper(), other, BaseWorld.Access[other.upper()].value, [BaseWorld.Access[other.upper()].value]):
                status, found = await ask(server, dict(index=kind, access=access), team)
                assert (status, found) == (200, []) if 'access' in shown else status == 400, kind
            for name in vars(hidden).keys() - shown.keys() - (hidden.display_schema or hidden.schema).fields.keys():
                refused += 1
                assert (await ask(server, {'index': kind, name: 'x'}, team))[0] == 400, (kind, name)
            assert [id_of(obj)[1] for obj in (await ask(server, {'index': kind, id_of(shown)[0]: 'only ' + team}, team))[1]] == ['only ' + team], kind
    assert refused >= 60


@pytest.mark.parametrize('kind', LISTS)
async def test_a_condition_on_a_field_that_only_some_objects_have(kind, of_each_team, monkeypatch):
    """An object without the field does not meet it, whatever the value is: null is a value like any other."""
    rest_svc = of_each_team.services['rest_svc']
    display_objects = rest_svc.display_objects

    async def _display_with_field(*args):
        first, *others = await display_objects(*args)
        assert others
        return [dict(first, some_field=value), *others]

    monkeypatch.setattr(rest_svc, 'display_objects', _display_with_field)
    for value in (None, '', 0, 'text'):
        found = {asked: (await ask(of_each_team, dict(index=kind, some_field=asked)))[1] for asked in (None, 'text')}
        assert {asked: len(objects) for asked, objects in found.items()} == {asked: int(value == asked) for asked in found}, value


async def test_a_team_reads_the_result_of_its_own_steps_only(recorder):
    """As the address of /api/v2 for the same step answers. Also of a step that an agent got without an operation, of one that is only possible
    and of one that is not there."""
    server, seen = recorder.server, []
    steps = [('operations', operation.id, link) for operation in server.data_svc.ram['operations'] for link in operation.chain]
    steps += [('agents', agent.paw, link) for agent in server.data_svc.ram['agents'] for link in agent.links]
    for _, _, link in steps:
        link.output = True
        server.services['file_svc'].write_result_file(link.id, BaseWorld.encode_string(json.dumps(dict(stdout=OUTPUT + link.id, stderr='', exit_code='0'))))
    for team in KEYS:
        possible = server.get('operations', team).potential_links[0].id
        for kind, owner, link_id in [*((kind, owner, link.id) for kind, owner, link in steps), ('operations', team, possible), ('operations', team, 'nothing')]:
            status, answer = await ask(server, dict(index='result', link_id=link_id), team)
            status_of_v2, in_v2 = await server.request('GET', '/api/v2/%s/%s/links/%s/result' % (kind, owner, link_id), team)
            assert status == status_of_v2, (team, link_id)
            assert answer == dict(link=in_v2['link'], output=in_v2['result']) if status == 200 else 'output' not in str(answer)
            seen.append(status)
    assert len(steps) >= 3 and set(seen) == {200, 403, 404}


async def test_collected_files_are_those_of_v2(recorder):
    server = recorder.server
    for body, query in ((dict(), ''), (dict(operation_id='red'), '?operation_id=red'), (dict(operation_id=''), ''), (dict(operation_id=None), ''),
                        (dict(operation_id='nobody'), '?operation_id=nobody')):
        for team in KEYS:
            assert await ask(server, dict(index='exfil_files', **body), team) == await server.request('GET', '/api/v2/exfil_files' + query, team)


WRONG_BODIES = {
    'nothing': b'', 'no JSON': b'{', 'a word': b'agents', 'a form': b'index=agents', 'a list': b'[]', 'a list of objects': b'[{"index": "agents"}]', 'a text': b'"agents"',
    'a number': b'1', 'null': b'null', 'bytes that are no text': b'{"index": "\xff"}', 'too many levels': b'[' * 200000, 'too many levels of objects': b'{"a":' * 200000,
    'a number with too many digits': b'{"index": "agents", "ability_id": "a", "paw": %s}' % (b'9' * 5000)}


@pytest.mark.parametrize('body', WRONG_BODIES.values(), ids=WRONG_BODIES)
async def test_a_wrong_body_is_answered_as_in_v2(body, recorder):
    """After the login: without one the answer is always 401. Two addresses of v2 differ in what they say about an empty body."""
    answers = []
    for method, address in (('POST', '/api/v2/abilities'), ('PATCH', '/api/v2/config/main'), ('POST', ADDRESS)):
        async with recorder.server.client.request(method, address, data=body, headers={'Content-Type': 'application/json', **CALLERS['red']}) as answer:
            answers.append((answer.status, answer.content_type))
            assert json.loads(await answer.text())
    assert answers[-1] in answers[:-1] and answers[-1][0] in (400, 422)
    async with recorder.server.client.post(ADDRESS, data=body, headers={'Content-Type': 'application/json'}) as answer:
        assert answer.status == 401


async def test_a_program_that_does_not_say_that_it_sends_json(recorder):
    """The older API did not look at that."""
    for content_type in ('application/x-www-form-urlencoded', 'text/plain', 'application/octet-stream'):
        async with recorder.server.client.post(ADDRESS, data=b'{"index": "agents", "paw": "red"}', headers={'Content-Type': content_type, **CALLERS['red']}) as answer:
            assert [agent['paw'] for agent in await answer.json()] == ['red']


@pytest.mark.parametrize('wrong', [{}, dict(index=None), dict(index=1), dict(index=['agents']), dict(index={}), dict(index='result'), dict(index='result', link_id=None),
                                   dict(index='result', link_id=['red']), dict(index='exfil_files', operation_id={}), dict(index='agents', nothing='x'),
                                   {'index': 'agents', '\ud800': 'x'}], ids=ascii)
async def test_a_body_that_says_too_little_is_refused(wrong, recorder):
    status, answer = await ask(recorder.server, wrong)
    assert status in (400, 422) and answer


async def test_too_large_a_body(recorder):
    """The limit is that of the address, the answer the same."""
    too_large = b'{"index": "%s"}' % (b'a' * 27 * 1024 * 1024)
    answers = []
    for address in (ADDRESS, '/api/v2/agents/red/links'):
        async with recorder.server.client.post(address, data=too_large, headers={'Content-Type': 'application/json', **CALLERS['red']}) as answer:
            answers.append((answer.status, answer.reason, answer.content_type))
    assert answers[0] == answers[1] and answers[0][0] == 413


async def test_a_page_of_another_server_gets_nothing(recorder):
    """With the login of a user. A page of this server gets the list."""
    client = recorder.server.client
    async with client.post('/enter', data=dict(username='red', password=KEYS['red']), allow_redirects=False) as answer:
        assert answer.cookies
    for origin, expected in ((str(client.make_url('')).rstrip('/'), 200), ('http://other.example', 403)):
        async with client.post(ADDRESS, json=dict(index='agents'), headers=dict(Origin=origin)) as answer:
            assert answer.status == expected
            assert expected == 200 or await answer.json() == NOT_FROM_OWN_PAGE


class TestTheLogNamesWhoAsks:

    PAGE = "restRequest('POST', {'index': 'agents'}, (data) => {\n    show(data, 1);\n});\n" \
           "restRequest('PUT', {'index': 'agents'}, show);\n" \
           "this.$api.post('/api/rest', {\n    index: 'result', link_id: id});\n"

    @pytest.fixture
    async def ask_from(self, recorder, monkeypatch, caplog):
        """Sends a request as a page of a plugin does -> what the log says about it."""
        monkeypatch.setattr(older_interface, '_named', set())
        Path('plugins/demo/templates').mkdir(parents=True)
        Path('plugins/demo/templates/demo.html').write_text(self.PAGE)
        for name, enabled in (('demo', True), ('off', False)):
            plugin = Plugin(name=name, description='of a test', address='/%s/start' % name)
            plugin.enabled = enabled
            await recorder.server.data_svc.store(plugin)
        caplog.set_level(logging.DEBUG)

        async def _ask(page, body, method='POST', address=ADDRESS, team='red'):
            caplog.clear()
            headers = dict(CALLERS[team], **({'Referer': str(recorder.server.client.make_url('')).rstrip('/') + page} if page else {}))
            async with recorder.server.client.request(method, address, json=body, headers=headers, allow_redirects=False) as answer:
                self.status = answer.status
            return [record.getMessage() for record in caplog.records if record.name == 'older_interface']
        return _ask

    async def test_once_for_each_thing_that_a_plugin_reads(self, ask_from):
        """With the lines of its files and what to use instead."""
        for index in READS:
            place = {'agents': ' (plugins/demo/templates/demo.html, line 1)', 'result': ' (plugins/demo/templates/demo.html, line 5)'}.get(index, '')
            body = dict(index=index, **(dict(link_id='red') if index == 'result' else {}))
            line = 'The plugin demo asks POST /api/rest for "%s"%s. This goes in the next release. Use instead: %s' % (index, place, READS[index])
            assert [await ask_from(page, body) for page in ('/plugin/demo/gui', '/plugins/demo', '/demo/start?a=b')] == [[line], [], []]
            assert self.status == 200

    async def test_once_for_each_thing_that_is_refused(self, ask_from):
        for method in METHODS:
            place = {'PUT': ' (plugins/demo/templates/demo.html, line 4)'}.get(method, '')
            for address, shown in ((DOWNLOAD, DOWNLOAD), ('/api/agents', '/api/{name}'), *([(ADDRESS, ADDRESS)] if method != 'POST' else [])):
                line = 'The plugin demo asks %s %s and is refused%s. /api/v2 has taken its place, and /api/docs describes it' % (
                    method, shown, place if address == ADDRESS else '')
                assert [await ask_from('/plugin/demo/gui', dict(index='agents'), method, address, team) for team in ('red', 'nobody')] == [[line], []]
                assert self.status == 410
        with open('plugins/demo/templates/demo.html', 'a') as page:
            page.write("restRequest('POST', {'index': 'operation_report', 'op_id': id}, save);\n")
        for index in ('operation_report', 'contact'):  # one line, with the places that are refused and none that still reads
            line = 'The plugin demo asks POST /api/rest and is refused (plugins/demo/templates/demo.html, line 7). /api/v2 has taken its place, and /api/docs describes it'
            assert await ask_from('/plugin/demo/gui', dict(index=index, op_id='red')) == ([line] if index == 'operation_report' else [])
            assert self.status == 410

    async def test_who_is_no_plugin(self, ask_from):
        """Each page that nobody knows and each program is named once for each thing that it reads. What anybody can send without a login is not."""
        senders = {'/plugin/off/gui': "The page '/plugin/off/gui'", '/plugin/[bold]unknown': "The page '/plugin/[bold]unknown'",
                   '/exfilledfiles': "The page '/exfilledfiles'", None: "A program ('Python/"}
        for index in ('agents', 'sources'):
            for page, start in senders.items():
                [line], again = [await ask_from(page, dict(index=index)) for _ in range(2)]
                assert line.startswith(start) and ' asks POST /api/rest for "%s". This goes' % index in line and again == [], (page, index)
        assert [await ask_from(page, dict(index='planners'), team='nobody') for page in ('/plugin/demo/gui', '/x', None)] == [[], [], []]
        assert [await ask_from(page, {}, 'PUT') for page in ('/plugin/off/gui', '/plugin/unknown', None)] == [[], [], []]
        assert [await ask_from('/plugin/demo/gui', {}, method) for method in ('MADE-UP', 'ANOTHER')] == [[], []]

    async def test_a_client_cannot_fill_the_log(self, ask_from, monkeypatch):
        """With a new name for each request. What a plugin does is named all the same."""
        monkeypatch.setattr(older_interface, 'MOST_SENDERS', 5)
        lines = [await ask_from('/page/%d' % number, dict(index='agents')) for number in range(12)]
        assert [len(found) for found in lines] == [1] * 5 + [0] * 7 and self.status == 200
        assert len(await ask_from('/plugin/demo/gui', dict(index='agents'))) == 1

    async def test_each_page_of_a_plugin_is_known(self, ask_from, monkeypatch):
        """The older page, the one in the web interface, and an address of its own. Some plugins write their name with capitals."""
        for page in ('/plugin/demo/gui', '/plugins/demo', '/demo/start', '/plugins/Demo'):
            monkeypatch.setattr(older_interface, '_named', set())
            assert (await ask_from(page, dict(index='agents')))[0].startswith('The plugin demo asks POST /api/rest for "agents" ('), page

    async def test_a_page_with_an_address_that_is_none(self, ask_from):
        assert len(await ask_from('//[', dict(index='agents'))) == 1 and self.status == 200


def test_every_word_of_the_table_is_one_that_5_3_0_had():
    actions = {row.split()[1] for row in RELEASE['actions']}
    assert set(READS) <= actions | set(RELEASE['kinds']) and set(chain(LISTS, ('result', 'exfil_files'))) == set(READS)
