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

import datetime
import json
import pathlib
import re
import shutil
import sys
from unittest.mock import AsyncMock

import aiohttp
import pytest
import yaml

from app.api.v2.handlers.base_object_api import BaseObjectApi
from app.objects.c_ability import Ability
from app.objects.c_adversary import Adversary, DEFAULT_OBJECTIVE_ID
from app.objects.c_agent import Agent
from app.objects.c_obfuscator import Obfuscator
from app.objects.c_objective import Objective
from app.objects.c_operation import Operation
from app.objects.c_planner import Planner
from app.objects.c_schedule import Schedule
from app.objects.c_source import Adjustment, Source
from app.objects.secondclass.c_executor import Executor
from app.objects.secondclass.c_goal import Goal
from app.objects.secondclass.c_link import Link
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld
from app.utility.config_util import MAX_NAME_BYTES
from app.utility.depth_limit import MAX_DEPTH
from tests.many_levels import DEPTHS, HERE, count_levels, text_with, walk
from tests.stopped_clock import half_a_day_later, stopped_clock
from tests.wrong_kinds import (KINDS, STORED, TOO_LONG, get_deep_places, get_every_place, get_longer_lists, get_missing_fields, get_places,
                               get_unknown_values, get_value, make_example)


def make_agent():
    """An agent with a command that it has not taken yet."""
    agent = Agent(paw=STORED, sleep_min=1, sleep_max=2, watchdog=0, executors=['sh'], platform='linux')
    link = Link(id=STORED, paw=STORED, command='cnVu', ability=OBJECTS['abilities'](), executor=Executor(name='sh', platform='linux', command='run'))
    link.access = BaseWorld.Access.RED
    agent.links = [link]
    return agent


def make_operation():
    """An operation with a command whose agent was lost before it took it: one that can still be changed, and also marked as detected."""
    link = Link(id=STORED, paw=STORED, command='cnVu', ability=OBJECTS['abilities'](), executor=Executor(name='sh', platform='linux', command='run'),
                status=Link.states.fget(None)['UNTRUSTED'])
    link.access, link.finish = BaseWorld.Access.RED, BaseWorld.get_current_timestamp()
    operation = Operation(id=STORED, name='old', group='', agents=[OBJECTS['agents']()], adversary=OBJECTS['adversaries'](), planner=OBJECTS['planners'](),
                          source=OBJECTS['sources'](), access=BaseWorld.Access.RED)
    operation.chain = [link]
    operation.set_start_details()
    return operation


# One stored object for each kind that a request can change or name.
OBJECTS = dict(
    abilities=lambda: Ability(ability_id=STORED, name='old', tactic='discovery', technique_id='T1', technique_name='test',
                              executors=[Executor(name='sh', platform='linux', command='run')]),
    adversaries=lambda: Adversary(adversary_id=STORED, name='old', atomic_ordering=[STORED]),
    agents=make_agent,
    objectives=lambda: Objective(id=STORED, name='old', goals=[Goal(target='a', value='b')]),
    planners=lambda: Planner(planner_id=STORED, name='atomic', description='test', module='app.planners.atomic', params={}),
    sources=lambda: Source(id=STORED, name='basic', facts=[]),
    obfuscators=lambda: Obfuscator(name='plain-text', description='test', module='app.obfuscators.plain_text'),
    operations=make_operation,
    schedules=lambda: Schedule(id=STORED, schedule='0 0 * * *', task=make_operation()),
)
FILES = {'objectives', 'adversaries', 'abilities', 'planners', 'sources'}
# Values in the form of a file, for fields that are shown in another form and are not read from that.
ONLY_IN_FILES = dict(sources=dict(adjustments={STORED: dict(trait=[dict(value='value', offset=1)])}))
SAVES = ('POST', 'PUT', 'PATCH')
# Known faults, older than these tests: they refuse an unknown field without its name. An entry has to go when they give it.
UNNAMED = {('DELETE', '/api/v2/facts', 'unknown'), ('DELETE', '/api/v2/relationships', 'unknown')}

# Known gap, older than these tests: when a part of an ability is missing, these requests get the name of the ability only, and the log
# of the server has the name of the part. An entry has to go when the answer names the part.
NAME_THE_OBJECT_ONLY = {('POST', '/api/v2/abilities'), ('PUT', '/api/v2/abilities/{ability_id}'), ('PATCH', '/api/v2/abilities/{ability_id}')}


class Api:
    """The v2 API with one stored object of each kind, in a data folder of its own."""

    def __init__(self, client, cookies):
        self.client, self.cookies = client, cookies
        self.data_svc = BaseService.get_service('data_svc')

    async def seed(self):
        await self.data_svc.store(Objective(id=DEFAULT_OBJECTIVE_ID, name='default'))
        for kind, make in OBJECTS.items():
            obj = make()
            obj.access = BaseWorld.Access.RED
            await self.data_svc.store(obj)
            if kind in FILES:
                folder = pathlib.Path('data', kind, 'discovery' if kind == 'abilities' else '')
                folder.mkdir(parents=True, exist_ok=True)
                content = json.dumps([obj.display] if kind == 'abilities' else obj.display)  # JSON is YAML too
                (folder / (STORED + '.yml')).write_text(content)

    async def reset(self):
        for objects in self.data_svc.ram.values():
            objects.clear()
        shutil.rmtree('data', ignore_errors=True)
        await self.seed()

    def get_routes(self):
        """Every route that takes an object as JSON, with its schema, read from the routes of the app."""
        for route in self.client.app.router.routes():
            for schema in getattr(route.handler, '__schemas__', []):
                if schema['location'] == 'json' and route.method in SAVES + ('DELETE',):
                    yield route.method, route.resource.canonical, schema['schema']

    def get_handler(self, method, path):
        return next(route.handler for route in self.client.app.router.routes() if (route.method, route.resource.canonical) == (method, path))

    async def send(self, method, path, body):
        """Send a body, also `null`, to the stored object."""
        return await self.send_text(method, path, json.dumps(body))

    async def send_text(self, method, path, text, content_type='application/json'):
        for name in ('id', 'paw', 'ability_id', 'adversary_id', 'planner_id', 'link_id', 'name'):
            path = path.replace('{%s}' % name, STORED)
        page = str(self.client.make_url('')).rstrip('/')  # a browser names it with every request that is no GET
        resp = await self.client.request(method, path, cookies=self.cookies, data=text,
                                         headers={'Content-Type': content_type, 'Origin': page})
        return resp.status, await resp.text()

    def get_state(self):
        """Everything that a refused request must leave alone."""
        files = {str(path): path.read_bytes() for path in sorted(pathlib.Path('data').rglob('*')) if path.is_file()}
        with stopped_clock():
            return files, {kind: [obj.display for obj in self.data_svc.ram[kind]] for kind in self.data_svc.ram}


@pytest.fixture
async def api(api_v2_client, api_cookies, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(Operation, 'run', AsyncMock())  # these tests are about the request, not about the work it starts
    monkeypatch.setattr(Operation, 'minutes_used', 0)  # it changes by itself while a test runs
    config = {name: dict(values) for name, values in BaseWorld._app_configuration.items()}
    api = Api(api_v2_client, api_cookies)
    await api.seed()
    yield api
    for objects in api.data_svc.ram.values():
        objects.clear()
    BaseWorld._app_configuration.clear()
    BaseWorld._app_configuration.update(config)


@pytest.fixture
async def refusal(api):
    """The status that a wrong value gets in a field that no hook looks at."""
    status, answer = await api.send('PATCH', '/api/v2/objectives/{id}', dict(name=['text']))
    assert 400 <= status < 500 and list(json.loads(answer)['json']) == ['name']
    return status


class TestWrongKindsInRequests:

    async def test_only_a_change_is_seen_as_one(self, api, monkeypatch):
        """The tests compare what is stored before and after a request. How long they take makes no difference, for any kind of object,
        and a change does: of the times of an operation, also inside a schedule, of the last call of an agent, or of anything else."""
        before = api.get_state()
        assert before[1].keys() >= OBJECTS.keys() and all(before[1][kind] for kind in OBJECTS)
        with half_a_day_later():
            assert api.get_state() == before
        agent, second = api.data_svc.ram['agents'][0], datetime.timedelta(seconds=1)
        changes = [(agent, dict(last_seen=agent.last_seen + second, trusted=False, _marked_for_stop=True))]
        for operation in (api.data_svc.ram['operations'][0], api.data_svc.ram['schedules'][0].task):
            changes.append((operation, dict(start=operation.start + datetime.timedelta(microseconds=1), finish=BaseWorld.get_current_timestamp(),
                                            chain=[], autonomous=0)))
        for obj, values in changes:
            for name, value in values.items():
                with monkeypatch.context() as change:
                    change.setattr(obj, name, value)
                    assert api.get_state() != before, name
        assert api.get_state() == before

    async def test_a_value_of_the_wrong_kind_gets_the_refusal_of_any_wrong_value(self, api, refusal):
        """Send a value of the wrong kind in every place of every request, and objects without the parts they need. The answer names
        the field and nothing is changed."""
        routes, places, faults = list(api.get_routes()), 0, []
        before = api.get_state()
        for method, path, schema in routes:
            for place in get_places(schema):
                places += 1
                status, answer = await api.send(method, path, place.body)
                after = api.get_state()
                if status >= 500 or place.refused and (status != refusal or '"%s"' % (place.name or '_schema') not in answer):
                    faults.append('%s %s %s: %s %s' % (method, path, json.dumps(place.body), status, ' '.join(answer.split())[:80]))
                elif status >= 400 and after != before:
                    faults.append('%s %s %s: %s, but it changed something' % (method, path, json.dumps(place.body), status))
                before = after
        assert len(routes) >= 37 and places >= 3312, 'Fewer than on the day this test was written: %d, %d' % (len(routes), places)
        assert not faults, '%d of %d\n%s' % (len(faults), places, '\n'.join(faults))

    async def test_a_request_without_a_body_is_no_error_of_the_server(self, api):
        """Every route that takes an object. If it needs one, the refusal has a reason and nothing is changed."""
        routes, faults, before = list(api.get_routes()), [], api.get_state()
        for method, path, _ in routes:
            for body in (None, '', 'null'):
                status, answer = await api.send_text(method, path, body)
                after = api.get_state()
                if status >= 500 or status >= 400 and (after != before or not json.loads(answer)):
                    faults.append('%s %s %r: %s %s%s' % (method, path, body, status, answer[:80], '' if after == before else ', and it changed something'))
                if after != before:
                    await api.reset()
                    before = api.get_state()
        assert len(routes) >= 37, 'Fewer than on the day this test was written: %d' % len(routes)
        assert not faults, '\n'.join(faults)

    async def test_one_wrong_value_in_a_valid_object_is_refused(self, api, refusal):
        """Send an object that is valid except for one field, at any depth: without a value, with a value of the wrong kind, or with
        a field that nobody knows. If it is refused, the answer names the field and nothing is changed."""
        places, faults, unnamed = 0, [], set()
        for method, path, schema in api.get_routes():
            await api.reset()
            status, answer = await api.send(method, path, make_example(schema))
            if status >= 300:
                faults.append('%s %s refuses its example: %s %s' % (method, path, status, answer))
            await api.reset()
            before = api.get_state()
            for place in get_deep_places(schema):
                places += 1
                status, answer = await api.send(method, path, place.body)
                after = api.get_state()
                if 400 <= status < 500 and place.name not in answer and (method, path, place.name) in UNNAMED and after == before:
                    unnamed.add((method, path, place.name))
                elif status >= 500 or status >= 400 and (place.name not in answer or after != before) or place.refused and status != refusal:
                    faults.append('%s %s %s = %s: %s %s%s' % (
                        method, path, '.'.join(map(str, place.path)), json.dumps(get_value(place.body, place.path)), status,
                        ' '.join(answer.split())[:200], '' if after == before else ', and it changed something'))
                if after != before:
                    await api.reset()
                    before = api.get_state()
        assert places >= 3993, 'Fewer than on the day this test was written: %d' % places
        assert not faults, '%d of %d\n%s' % (len(faults), places, '\n'.join(faults))
        assert unnamed == UNNAMED

    async def test_a_missing_field_is_named(self, api):
        """Leave out one field of a valid object, at any depth. If that is refused, the answer names the field and nothing is changed."""
        places, refusals, faults, unnamed = 0, 0, [], set()
        for method, path, schema in api.get_routes():
            await api.reset()
            before = api.get_state()
            for place in get_missing_fields(schema):
                places += 1
                status, answer = await api.send(method, path, place.body)
                after = api.get_state()
                refusals += 400 <= status < 500
                if 400 <= status < 500 and place.name not in answer and (method, path) in NAME_THE_OBJECT_ONLY and after == before:
                    unnamed.add((method, path))
                elif status >= 500 or status >= 400 and (place.name not in answer or after != before):
                    faults.append('%s %s without %s: %s %s%s' % (method, path, '.'.join(map(str, place.path)), status, ' '.join(answer.split())[:200],
                                                                 '' if after == before else ', and it changed something'))
                if after != before:
                    await api.reset()
                    before = api.get_state()
        assert places >= 954 and refusals >= 137, 'Fewer than on the day this test was written: %d, %d' % (places, refusals)
        assert not faults, '%d of %d\n%s' % (len(faults), places, '\n'.join(faults))
        assert unnamed == NAME_THE_OBJECT_ONLY

    async def test_a_value_that_nobody_knows_is_refused_or_finds_nothing(self, api):
        """Put an unknown text or number, or a text that UTF-8 cannot write, in the place of every value of a valid object, at any depth. It is never
        an error of the server, and a refused request changes nothing."""
        places, refusals, faults = 0, 0, []
        for method, path, schema in api.get_routes():
            await api.reset()
            before = api.get_state()
            for place in get_unknown_values(schema):
                places += 1
                status, answer = await api.send(method, path, place.body)
                after = api.get_state()
                refusals += 400 <= status < 500
                if status >= 500 or status >= 400 and after != before:
                    faults.append('%s %s %s: %s %s%s' % (method, path, '.'.join(map(str, place.path)), status, ' '.join(answer.split())[:200],
                                                         '' if after == before else ', and it changed something'))
                if after != before:
                    await api.reset()
                    before = api.get_state()
        assert places >= 2185 and refusals >= 190, 'Fewer than on the day this test was written: %d, %d' % (places, refusals)
        assert not faults, '%d of %d\n%s' % (len(faults), places, '\n'.join(faults))

    async def test_a_text_in_an_address_that_no_file_can_have_as_its_name(self, api):
        """Each part of each address that names something, one after the other. It is never an error of the server, and a refused request changes nothing."""
        schemas = {(method, path): schema for method, path, schema in api.get_routes()}
        requests = [(route.method, route.resource.canonical, name) for route in api.client.app.router.routes()
                    if route.resource and route.resource.canonical.startswith('/api/v2/') for name in re.findall(r'{(\w+)}', route.resource.canonical)]
        assert len(requests) >= 90, 'Fewer than on the day this test was written: %d' % len(requests)
        assert {method for method, _, _ in requests} >= {'GET', 'DELETE', *SAVES}
        faults, before = [], api.get_state()
        for method, path, name in requests:
            schema = schemas.get((method, path))
            status, answer = await api.send(method, path.replace('{%s}' % name, TOO_LONG), make_example(schema) if schema else {})
            after = api.get_state()
            if status >= 500 or status >= 400 and after != before:
                faults.append('%s %s %s: %s %s%s' % (method, path, name, status, answer[:200], '' if after == before else ', and it changed something'))
            if after != before:
                await api.reset()
                before = api.get_state()
        assert not faults, '%d of %d\n%s' % (len(faults), len(requests), '\n'.join(faults))

    async def test_a_file_with_a_long_name(self, api):
        """Every route that takes a file: the same file twice with the longest name, and one whose name is too long."""
        paths = [route.resource.canonical for route in api.client.app.router.routes() for schema in getattr(route.handler, '__schemas__', [])
                 if schema['location'] == 'form']
        assert len(paths) >= 2, paths
        pathlib.Path('data/payloads').mkdir()
        new = json.dumps(dict(make_example(Ability.schema), ability_id='new'))
        for path in paths:
            for name, expected in ((TOO_LONG[1:], (200,)), (TOO_LONG[1:], (200, 400)), (TOO_LONG, (200, 400))):
                before = api.get_state()
                form = aiohttp.FormData()
                form.add_field('file', new, filename=name)
                async with api.client.post(path, cookies=api.cookies, data=form) as answer:
                    assert answer.status in expected, (path, len(name), await answer.text())
                assert answer.status == 200 or api.get_state() == before

    @pytest.mark.parametrize('kind, field, rest', [
        ('abilities', 'ability_id', '.yml'), ('abilities', 'tactic', ''), ('adversaries', 'adversary_id', '.yml'), ('objectives', 'id', '.yml'),
        ('sources', 'id', '.yml'), ('operations', 'id', Operation.LOG_FILE % '')])
    async def test_the_longest_text_that_becomes_a_name(self, api, kind, field, rest):
        """It is taken, and one more character is refused with the reason, before anything is written. The rest of the name is not from the request."""
        path = '/api/v2/' + kind
        schema = next(schema for method, route, schema in api.get_routes() if (method, route) == ('POST', path))
        longest = 'a' * (MAX_NAME_BYTES - len(rest))
        before = api.get_state()
        status, answer = await api.send('POST', path, {**make_example(schema), field: longest + 'a'})
        assert (status, api.get_state()) == (400, before)
        assert longest + 'a' in answer and any(reason in answer for reason in ('at most', 'too long'))
        status, answer = await api.send('POST', path, {**make_example(schema), field: longest})
        assert status == 200 and json.loads(answer)[field] == longest
        if kind in FILES:
            assert any(longest + rest in file.parts for file in pathlib.Path('data', kind).rglob('*.yml'))

    @pytest.mark.parametrize('kind', sorted(FILES))
    async def test_a_stored_object_whose_id_is_too_long(self, api, kind):
        """It can be from a file with another name. It is shown as before, and a change is refused, because no file could have its name."""
        methods = {method: api.get_handler(method, path).__self__ for method, path, _ in api.get_routes()
                   if method in ('PUT', 'PATCH') and re.fullmatch(r'/api/v2/%s/{\w+}' % kind, path)}
        obj = OBJECTS[kind]()
        setattr(obj, methods['PATCH'].id_property, TOO_LONG)
        obj.name = 'other'
        obj.access = BaseWorld.Access.RED
        await api.data_svc.store(obj)
        before, address = api.get_state(), '/api/v2/%s/%s' % (kind, TOO_LONG)
        assert (await api.send('GET', address, {}))[0] == 200
        for method in methods:
            status, answer = await api.send(method, address, dict(name='new'))
            assert (status, api.get_state()) == (400, before), answer
            assert TOO_LONG in answer

    async def test_an_object_without_an_id_gets_one(self, api):
        """Every kind of object that a POST can store. The answer has the new id, and what is stored has it too."""
        kinds, faults = [], []
        for method, path, schema in api.get_routes():
            handler = getattr(api.get_handler(method, path), '__self__', None)
            if method != 'POST' or not isinstance(handler, BaseObjectApi) or path.rsplit('/', 1)[1] != handler.ram_key or \
                    handler.ram_key not in api.data_svc.ram:
                continue
            kinds.append(handler.ram_key)
            await api.reset()
            body, ids = make_example(schema), []
            del body[handler.id_property]
            for name in ('first', 'second'):
                status, answer = await api.send(method, path, dict(body, name=name) if 'name' in body else body)
                ids.append(json.loads(answer).get(handler.id_property) if status == 200 else '%s %s' % (status, answer))
            stored = [getattr(obj, handler.id_property) for obj in api.data_svc.ram[handler.ram_key]]
            if not all(ids) or len(set(ids)) < 2 or not set(ids) <= set(stored):
                faults.append('%s: %s' % (path, ids))
            elif handler.ram_key in FILES and not set(ids) <= {file.stem for file in pathlib.Path('data', handler.ram_key).rglob('*.yml')}:
                faults.append('%s: no file has the new id' % path)
        assert len(kinds) >= 7, 'Fewer than on the day this test was written: %s' % kinds
        assert not faults, '\n'.join(faults)

    async def test_the_facts_of_a_source_without_an_id_get_the_new_one(self, api):
        fact = dict(trait='a', value='b')
        status, answer = await api.send('POST', '/api/v2/sources', dict(name='new', facts=[fact], relationships=[dict(source=fact, edge='has', target=fact)]))
        source = json.loads(answer)
        assert status == 200 and source['id']
        relationship = source['relationships'][0]
        assert {f['source'] for f in (*source['facts'], relationship['source'], relationship['target'])} == {source['id']}

    async def test_the_file_of_an_object_has_what_was_sent(self, api):
        """Not the form that a load makes of it: a `pre_load` hook changes the data that it gets."""
        routes, faults = 0, []
        for method, path, schema in api.get_routes():
            kind = path.split('/')[-2]
            if method not in ('PUT', 'PATCH') or kind not in FILES:
                continue
            routes += 1
            await api.reset()
            sent = {**make_example(schema), **ONLY_IN_FILES.get(kind, {})}
            status, answer = await api.send(method, path, sent)
            content = yaml.safe_load(next(pathlib.Path('data', kind).rglob('*.yml')).read_text())
            content = content[0] if isinstance(content, list) else content
            faults += ['%s %s %s: %s' % (method, path, name, content.get(name)) for name, value in sent.items()
                       if content.get(name) != value and not name.endswith('id')]  # the id in the address decides
            assert status == 200, answer
        assert routes >= 9, 'Fewer than on the day this test was written: %d' % routes
        assert not faults, '\n'.join(faults)

    async def test_every_entry_of_a_list_is_kept(self, api):
        """Give each list of a valid object, at any depth, one entry more. Its file has both, and so has the object that is made of the file."""
        places, faults = 0, []
        for method, path, schema in api.get_routes():
            handler = getattr(api.get_handler(method, path), '__self__', None)
            if method not in SAVES or getattr(handler, 'ram_key', None) not in FILES or not isinstance(schema, type(handler.obj_class.schema)):
                continue
            for place, bodies in get_longer_lists({**make_example(schema), **ONLY_IN_FILES.get(handler.ram_key, {})}):
                places += 1
                answers = []
                for body in bodies:
                    await api.reset()
                    status, answer = await api.send(method, path, body)
                    answers.append('%s %s' % (status, ' '.join(answer.split())[:200]))
                    if status == 200:
                        break
                kept = []
                if status == 200:
                    file, = [path for path in pathlib.Path('data', handler.ram_key).rglob('*.yml') if (path.stem == STORED) == (method != 'POST')]
                    content = yaml.safe_load(file.read_text())
                    kept = [content[0] if isinstance(content, list) else content]
                    if place[0] not in ONLY_IN_FILES.get(handler.ram_key, {}):
                        obj = next(obj for obj in reversed(api.data_svc.ram[handler.ram_key]) if (getattr(obj, handler.id_property) == STORED) == (method != 'POST'))
                        kept.append((obj.load_schema or obj.schema).dump(obj))
                if not kept or any(len(get_value(each, place)) != 2 for each in kept):
                    faults.append('%s %s %s: %s' % (method, path, '.'.join(map(str, place)), answers))
        assert places >= 81, 'Fewer than on the day this test was written: %d' % places
        assert not faults, '%d of %d\n%s' % (len(faults), places, '\n'.join(faults))

    @pytest.mark.parametrize('method', ['PUT', 'PATCH'])
    async def test_adjustments_are_still_there_after_the_next_start(self, api, method):
        status, answer = await api.send(method, '/api/v2/sources/{id}', dict(name='new', **ONLY_IN_FILES['sources']))
        assert status == 200, answer
        api.data_svc.ram['sources'].clear()
        await api.data_svc.load_yaml_file(Source, 'data/sources/%s.yml' % STORED, BaseWorld.Access.RED)
        assert api.data_svc.ram['sources'][0].adjustments == [Adjustment(STORED, 'trait', 'value', 1)]

    @pytest.mark.parametrize('method', ['PUT', 'PATCH'])
    @pytest.mark.parametrize('field, value', [('facts', [dict(value='1')]), ('relationships', [dict(edge='has')]), ('rules', [{}])])
    async def test_a_refused_change_of_a_source_leaves_its_file(self, api, refusal, method, field, value):
        """The next change is taken again, and the next start finds the source as it was."""
        before = api.get_state()
        status, answer = await api.send(method, '/api/v2/sources/{id}', {'name': 'new', field: value})
        assert status == refusal and list(json.loads(answer)['json']) == [field]
        assert api.get_state() == before
        assert (await api.send(method, '/api/v2/sources/{id}', dict(name='other')))[0] == 200
        api.data_svc.ram['sources'].clear()
        await api.data_svc.load_yaml_file(Source, 'data/sources/stored.yml', BaseWorld.Access.RED)
        assert [source.name for source in api.data_svc.ram['sources']] == ['other']

    @pytest.mark.parametrize('method, path', [('POST', ''), ('PUT', '/{id}'), ('PUT', '/new'), ('PATCH', '/{id}')])
    async def test_goals_and_phases(self, api, refusal, method, path):
        """A goal has to be an object, the phases of a profile an object with a list for each phase."""
        wrong = [('objectives', 'goals', [dict(target='a', value='b'), value]) for kind, value in KINDS.items() if kind != 'object']
        wrong += [('adversaries', 'phases', value) for kind, value in KINDS.items() if kind != 'object']
        wrong += [('adversaries', 'phases', {'1': ['a'], '2': value}) for kind, value in KINDS.items() if kind != 'list']
        faults, before = [], api.get_state()
        for collection, field, value in wrong:
            status, answer = await api.send(method, '/api/v2/%s%s' % (collection, path), {'name': 'new', field: value})
            after = api.get_state()
            if status != refusal or list(json.loads(answer)['json']) != [field] or after != before:
                faults.append('%s: %s%s' % (json.dumps({field: value}), status, '' if after == before else ', and it changed something'))
            before = after
        assert not faults, '\n'.join(faults)


FEW = 4  # levels
MANY = sys.getrecursionlimit() * 6 // 10  # levels, as many as every version of Python reads from JSON
MARK = 'the value that is looked for'


class TestLevelsOfWhatIsKept:
    """A value that the server keeps has only so many levels of lists and objects."""

    @staticmethod
    def get_facts():
        """What the server has beside the stored objects. It is saved in a file of its own, and is another dictionary after a start."""
        return BaseService.get_service('knowledge_svc')._KnowledgeService__loaded_knowledge_module.fact_ram

    def get_memory(self, api):
        return [api.data_svc.ram, self.get_facts(), BaseWorld._app_configuration]

    async def start_again(self, api, path):
        """Save the state, list the objects of the kind that was changed, and restore them -> what did not work."""
        kind, faults = path.split('/')[3], []

        async def show(when):
            status, answer = await api.send_text('GET', '/api/v2/' + kind, None)
            if status != 200 or len(json.loads(answer)) != len(api.data_svc.ram[kind]):
                faults.append('it cannot be listed %s: %s %s' % (when, status, answer[:80]))

        if kind in OBJECTS:
            await show('at once')
        numbers = {name: len(objects) for name, objects in api.data_svc.ram.items() if name not in api.data_svc.NOT_SAVED}
        try:
            await api.data_svc.save_state()
            await BaseService.get_service('knowledge_svc').save_state()
        except RecursionError as e:
            return [*faults, 'the state cannot be saved: %s' % e]
        for name in numbers:
            api.data_svc.ram[name].clear()
        await api.data_svc.restore_state()
        await BaseService.get_service('knowledge_svc').restore_state()
        if {name: len(api.data_svc.ram[name]) for name in numbers} != numbers:
            faults.append('not every object is restored')
        if kind in OBJECTS:
            await show('after a start')
        return faults

    @pytest.mark.parametrize('value, fewest', [(HERE, 4), ([dict(ability_id=STORED, later=HERE)], 9), (dict(key=HERE), 4)],
                             ids=['plain', 'in a list of objects', 'in an object'])
    async def test_what_is_accepted_can_be_saved_listed_and_restored(self, api, value, fewest):
        """Put a value with a few levels in every place of every request. Where it is kept, a value with many levels is refused, or kept in a
        form that has only a few."""
        usual, asked, accepted, kept, faults = count_levels(self.get_memory(api)), 0, 0, set(), []

        async def ask(route, body, depth, kind='object', inside='1'):
            await api.reset()
            for entries in self.get_facts().values():
                entries.clear()
            status, answer = await api.send_text(*route, text_with(body, depth, kind, inside))
            is_kept = any(part == MARK for _, part in walk(self.get_memory(api)))
            wrong = ['%s' % answer[:80]] if status >= 500 else await self.start_again(api, route[1]) if status < 400 else []
            if count_levels(self.get_memory(api)) > usual + MAX_DEPTH:
                wrong.append('it is kept')
            faults.extend('%s %s %s with %d levels: %s, %s' % (*route, name, depth, status, reason) for reason in wrong)
            return status, is_kept

        for method, path, schema in api.get_routes():
            for place in get_every_place(schema, value):
                asked, name = asked + 1, '.'.join(map(str, place.path))
                status, is_kept = await ask((method, path), place.body, FEW, inside=json.dumps(MARK))
                accepted += status < 400
                if is_kept:
                    kept.add((method, path, name))
                    for kind, depth in ((kind, depth) for kind in ('list', 'object') for depth in (MAX_DEPTH - 1, *DEPTHS)):
                        await ask((method, path), place.body, depth, kind)
                elif status < 400:
                    await ask((method, path), place.body, MANY)
        assert len(kept) >= fewest and accepted >= 400 and asked >= 1402, 'Fewer than on the day this test was written: %s, %d, %d' % (kept, accepted, asked)
        assert not faults, '%d of %d\n%s' % (len(faults), asked, '\n'.join(faults))


class TestCharsetOfTheBody:
    WORD = 'valu\u00e9'
    CHARSETS = ('utf-8', 'latin-1', 'cp1252', 'utf-16')  # the last letter of the word is written in another way in the first, the next two and the last one

    async def ask(self, api, route, body):
        """Send the body to the stored objects, in each charset -> for each: the status, and whether the answer and what is stored have the word."""
        results = {}
        for charset in self.CHARSETS:
            await api.reset()
            text = json.dumps(body, ensure_ascii=False).encode(charset)
            status, answer = await api.send_text(*route, text, 'application/json; charset=' + charset)
            results[charset] = status, json.dumps(self.WORD)[1:-1] in answer, any(part == self.WORD for _, part in walk(api.data_svc.ram))
        return results

    async def test_a_body_means_the_same_in_every_charset(self, api):
        """The check of a body and the handler both read it in the charset that the header names, if core reads that charset. So does a handler whose request has no
        check of the body. The word is put in the place of one value after the other, until a handler takes the body."""
        routes = {(method, path): [*(place.body for place in get_every_place(schema, self.WORD)), make_example(schema)]
                  for method, path, schema in api.get_routes()}
        with_check, taken, faults = set(routes), set(), []
        for route in api.client.app.router.routes():
            if route.resource.canonical.startswith('/api/v2/'):
                routes.setdefault((route.method, route.resource.canonical), [dict(trait=self.WORD)])
        for route, bodies in routes.items():
            for body in bodies:
                results = await self.ask(api, route, body)
                if len(set(results.values())) > 1:
                    faults.append('%s %s %s: %s' % (*route, body, results))
                if results['utf-8'][0] < 300:
                    taken.add(route)
                    break
        assert not faults, '\n'.join(faults)
        assert not with_check - taken and len(with_check) >= 37 and len(routes) >= 135, 'Fewer than on the day this test was written'
