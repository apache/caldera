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
"""The check of a request body: how its time grows with the body, and how deep a body can be.

The bodies come from the request schemas of the v2 routes, so a new route, list or check is tested without a change here.
"""

import copy
import enum
import gc
import json
import re
import sys
import time
from pathlib import Path
from unittest import mock

import marshmallow as ma
import pytest

import app
from app.api.v2 import make_app
from app.api.v2.responses import apispec_request_validation_middleware
from app.objects.c_adversary import Adversary, AdversarySchema, StepField, StepSchema
from app.objects.c_source import Adjustment, SourceSchema
from app.service.auth_svc import HEADER_API_KEY
from app.service.rest_svc import RestService
from app.utility.depth_limit import MAX_DEPTH
from tests.api.v2.old_api_cases import CASES
from tests.many_levels import DEPTHS, HERE, nested, text_with

ENTRIES = 4000  # with fewer, the usual cost of an entry hides how the time grows

# Lists and dictionaries that cannot have many entries. An entry has to go when its list can.
WITHOUT_MANY_ENTRIES = {
    'StepMetadataSchema.executor_facts': 'takes one entry for each of the three systems',
}

# Lists that every request body throws away before they are checked. An entry has to go when its list is used.
THROWN_AWAY = {
    'LinkSchema.facts': 'a link in a body loses its facts',
    'VisibilitySchema.adjustments': 'a link in a body loses its visibility',
}

# Routes whose handler reads the bytes and not the text of a request, so only UTF-8, UTF-16 and UTF-32. An entry has to go when that changes.
READ_AS_BYTES = {'POST /facts', 'POST /relationships'}


def make_data_folders():
    """The folders for what a route saves, below the present one."""
    for folder in (Path(app.__file__).parents[1] / 'data').iterdir():
        if folder.is_dir():
            Path('data', folder.name).mkdir(parents=True)


def request_schemas():
    """The schema of each v2 route that takes a body, by route."""
    routes = make_app(mock.MagicMock()).router.routes()
    return {'%s %s' % (route.method, route.resource.canonical): entry['schema'] for route in routes
            for entry in getattr(route.handler, '__schemas__', []) if entry['location'] == 'json'}


def example(field, number):
    """A valid value for a field, another one for each number."""
    for validator in field.validators:
        if isinstance(validator, ma.validate.OneOf):
            return validator.choices[0]
    if 'example' in field.metadata:
        return field.metadata['example']
    if isinstance(getattr(field, 'enum', None), enum.EnumMeta):
        return list(field.enum)[0].name
    if isinstance(field, ma.fields.Nested):
        value = {key_of(f): example(f, number) for f in field.schema.load_fields.values()}
        return [value] if field.many else value
    if isinstance(field, StepField):
        return dict(ability_id='ability', metadata=dict(step_id='step-%d' % number))
    if isinstance(field, ma.fields.List):
        return [example(field.inner, number)]
    if isinstance(field, ma.fields.Dict):
        return {'key-%d' % number: example(field.value_field, number) if field.value_field else number}
    if isinstance(field, ma.fields.DateTime):
        return '2026-01-01T00:00:00Z'
    if isinstance(field, ma.fields.Boolean):
        return True
    return number if isinstance(field, ma.fields.Number) else 'value-%d' % number


def key_of(field):
    return field.data_key or field.name


def fields_in(schema, body_with=lambda value: value):
    """Every field of a schema and of the schemas in it, as (schema class, field name), the field, and a function that
    makes a valid body with a given value in this field."""
    needed = {key_of(f): example(f, 1) for f in schema.load_fields.values()
              if f.required or type(f) in (ma.fields.String, ma.fields.Integer)}
    for field in schema.load_fields.values():
        yield from _fields_from(field, (type(schema).__name__, field.name),
                                lambda value, key=key_of(field): body_with({**needed, key: value}))


def _fields_from(field, name, body_with):
    yield name, field, body_with
    if isinstance(field, StepField):
        yield from fields_in(StepSchema(), body_with)
    elif isinstance(field, ma.fields.Nested):
        yield from fields_in(field.schema, (lambda value: body_with([value])) if field.many else body_with)
    elif isinstance(field, ma.fields.List):
        yield from _fields_from(field.inner, (*name, 'entry'), lambda value: body_with([value]))
    elif isinstance(field, ma.fields.Dict) and field.value_field:
        yield from _fields_from(field.value_field, (*name, 'value'), lambda value: body_with({'linux': value}))


def is_looked_at(schema, body_with):
    """False if the schema throws the value away: then a value of a wrong kind is no error."""
    try:
        schema.load(body_with('no list or dictionary'))
    except (ma.ValidationError, TypeError):
        return True
    return False


def lists_of_any_length():
    """Every list and dictionary that a body can hold, once: in the outermost body that looks at it, so that the checks of all
    schemas around it run too. None if no body does."""
    found = {}
    for schema in request_schemas().values():
        for name, field, body_with in fields_in(schema):
            limited = any(isinstance(v, ma.validate.Length) and v.max for v in field.validators)
            if isinstance(field, (ma.fields.List, ma.fields.Dict)) and not limited:
                depth = str(body_with('here')).count('{')
                if depth > found.setdefault(name, (0, None))[0] and is_looked_at(schema, body_with):
                    found[name] = depth, (schema, field, body_with)
    return {'.'.join(name): place for name, (_, place) in sorted(found.items())}


ALL_LISTS = lists_of_any_length()
LISTS = {name: place for name, place in ALL_LISTS.items() if place}


def body_with_entries(field, body_with, count):
    values = [example(field, number) for number in range(1, count + 1)]
    if isinstance(field, ma.fields.Dict):
        return body_with({key: value for entry in values for key, value in entry.items()})
    return body_with([entry for value in values for entry in value])


def seconds_to_load(schema, body):
    gc.collect()
    gc.disable()
    try:
        start = time.process_time()
        schema.load(body)
        return time.process_time() - start
    finally:
        gc.enable()


def assert_time_grows_with(schema, body_of):
    """Four times the entries do not take sixteen times as long."""
    short, long = [], []
    for _ in range(6):  # the shortest of a few runs, because a busy computer only makes a run longer
        short.append(seconds_to_load(schema, body_of(ENTRIES)))
        long.append(seconds_to_load(schema, body_of(4 * ENTRIES)))
        if min(long) < 7 * min(short):
            break
    assert min(long) < 7 * min(short)


class TestTimeGrowsWithTheBody:
    def test_the_lists_are_found(self):
        assert len(LISTS) >= 43
        assert set(ALL_LISTS) - set(LISTS) == set(THROWN_AWAY)
        assert {'AdversarySchema.atomic_ordering', 'StepMetadataSchema.executor_facts', 'ObjectiveSchema.goals'} <= set(LISTS)

    @pytest.mark.parametrize('name', WITHOUT_MANY_ENTRIES)
    def test_exceptions_are_still_needed(self, name):
        schema, field, body_with = LISTS[name]
        with pytest.raises((AttributeError, ma.ValidationError)):
            schema.load(body_with_entries(field, body_with, ENTRIES))

    @pytest.mark.parametrize('name', sorted(set(LISTS) - set(WITHOUT_MANY_ENTRIES)))
    def test_four_times_the_entries_do_not_take_sixteen_times_as_long(self, name):
        schema, field, body_with = LISTS[name]
        assert_time_grows_with(schema, lambda count: body_with_entries(field, body_with, count))

    @pytest.mark.parametrize('adjustments', [
        lambda count: {'ability-%d' % n: dict(trait=[dict(value='a', offset=1)]) for n in range(count)},
        lambda count: dict(ability={'trait-%d' % n: [dict(value='a', offset=1)] for n in range(count)}),
        lambda count: dict(ability=dict(trait=[dict(value='value-%d' % n, offset=1) for n in range(count)]))],
        ids=['abilities', 'traits', 'values'])
    def test_adjustments_of_a_source(self, adjustments):
        schema = request_schemas()['POST /sources']
        assert len(schema.load(dict(name='source', adjustments=adjustments(3))).adjustments) == 3
        assert_time_grows_with(schema, lambda count: dict(name='source', adjustments=adjustments(count)))

    def test_both_forms_of_adjustments(self):
        """The list that is shown and the form of a file mean the same. An entry of the list has to be whole."""
        def load(adjustments):
            return SourceSchema().load(dict(id='source', adjustments=adjustments)).adjustments

        schema = SourceSchema(partial=True)
        listed = example(schema.load_fields['adjustments'], 2)
        entry = listed[0]
        in_file = {entry['ability_id']: {entry['trait']: [dict(value=entry['value'], offset=entry['offset'])]}}
        assert load(listed) == load(in_file) == [Adjustment(**entry)]
        assert load(schema.dump(dict(adjustments=load(in_file)))['adjustments']) == load(in_file)
        assert not schema.validate(dict(adjustments=listed))
        for name in entry:
            errors = schema.validate(dict(adjustments=[{key: value for key, value in entry.items() if key != name}]))
            assert list(errors['adjustments'][0]) == [name]

    @pytest.mark.parametrize('ids, named', [('abcd', []), ('abab', ['a', 'b']), ('ccca', ['c'])])
    def test_repeated_step_ids_are_named_once(self, ids, named):
        steps = [dict(ability_id='1', metadata=dict(step_id=step_id)) for step_id in ids]
        errors = AdversarySchema().validate(dict(atomic_ordering=['1', '1', *steps]))
        assert errors == (dict(atomic_ordering=['These step ids are used more than once: %s.' % ', '.join(named)]) if named else {})


class TestCharsetOfTheBody:
    async def test_what_is_created_has_the_text_of_the_request(self, api_v2_client, monkeypatch, tmp_path):
        """The check of a body and the handler both read it in the charset that the header names."""
        monkeypatch.chdir(tmp_path)
        make_data_folders()
        created = {}
        for number, charset in enumerate(('utf-8', 'latin-1', 'utf-16'), start=1):
            headers = {'Content-Type': 'application/json; charset=%s' % charset, HEADER_API_KEY: 'ADMIN123'}
            for route, schema in request_schemas().items():
                method, path = route.split()
                if method == 'POST' and '{' not in path:
                    body = json.dumps({key_of(field): example(field, number) for field in schema.load_fields.values()})
                    text = body.replace('"value-%d"' % number, '"valu\u00e9-%d"' % number)
                    async with api_v2_client.post('/api/v2' + path, data=text.encode(charset), headers=headers) as resp:
                        if resp.status == 200 and 'valu\u00e9-%d' % number in str(await resp.json()):
                            created.setdefault(charset, set()).add(route)
        assert created['utf-8'] == created['utf-16'] and len(created['utf-8']) >= 6
        assert created['utf-8'] - created['latin-1'] == READ_AS_BYTES


NEAR_THE_LIMIT = 6  # levels: more than there are calls between the check of a body and the place where a handler reads it again


def is_free_form(field):
    return type(field) in (ma.fields.Raw, ma.fields.Field, StepField) or \
        isinstance(field, ma.fields.Dict) and not field.value_field


def free_places(schema):
    """The bodies that have HERE where a request may put what no field describes, by the name of the place."""
    for name, field, body_with in fields_in(schema):
        inner = StepSchema() if isinstance(field, StepField) else getattr(field, 'schema', None)
        if is_free_form(field) and not isinstance(field, StepField):
            yield '.'.join(name), body_with(HERE)
        if inner is not None and inner.unknown == ma.INCLUDE:
            value = {key_of(f): example(f, 1) for f in inner.load_fields.values() if f.required}
            yield '.'.join(name) + '.unknown', body_with([{**value, 'later': HERE}] if getattr(field, 'many', False) else {**value, 'later': HERE})


class TestDepthOfTheBody:
    @pytest.fixture
    async def answers_to(self, api_v2_client, monkeypatch, tmp_path):
        monkeypatch.chdir(tmp_path)

        async def ask(route, text, **headers):
            method, path = route.split()
            async with api_v2_client.request(method, '/api/v2' + re.sub('{.*?}', 'any', path), data=text,
                                             headers={'Content-Type': 'application/json', **headers}) as resp:
                return resp.status
        return ask

    async def test_every_field_of_every_route(self, answers_to):
        """Whatever a field takes, a value with many levels gets an answer of the check or of the login. A field that cannot
        cope with a value of another kind at all is another matter."""
        asked, wrong = 0, {}
        for route, schema in request_schemas().items():
            bodies = {'.'.join(name): body_with(HERE) for name, _, body_with in fields_in(schema)}
            bodies.update(free_places(schema), unknown={'later': HERE})
            for name, body in bodies.items():
                for depth in DEPTHS if len(bodies) < 20 or 'Step' in name else DEPTHS[2:3]:
                    asked += 1
                    status = await answers_to(route, text_with(body, depth))
                    if status not in (400, 401, 422) and status != await answers_to(route, text_with(body, 1)):
                        wrong[route, name, depth] = status
        assert not wrong
        assert asked >= 500

    async def test_every_free_place_of_a_step(self, answers_to):
        asked, taken = 0, set()
        for route, schema in request_schemas().items():
            for name, body in free_places(schema):
                if name.startswith('Step') or name == 'AdversarySchema.atomic_ordering.entry.unknown':
                    for kind in ('list', 'object'):
                        for depth in DEPTHS:
                            for headers in ({}, {HEADER_API_KEY: 'ADMIN123'}):
                                asked += 1
                                assert await answers_to(route, text_with(body, depth, kind), **headers) == 422, (route, name, depth)
                        if await answers_to(route, text_with(body, 2, kind)) == 401:
                            taken.add(name)
        assert asked >= 200
        assert len(taken) == 2  # in the step and in its metadata, but a value is a text or a number

    async def test_every_route_has_an_answer_for_every_body(self, answers_to):
        """Also one that only looks up something. It has no schema for a body and reads the body itself."""
        make_data_folders()
        routes = {'%s %s' % (route.method, route.resource.canonical) for route in make_app(mock.MagicMock()).router.routes()}
        assert len(routes) > len(request_schemas()) + 40
        bodies = {text: text for text in ('{"a": ', b'{"a": "\xff"}', 'null', '1', '"text"', '[]', '{}', '{"a": 1}')}
        bodies.update({(kind, depth): nested(depth, kind) for depth in DEPTHS for kind in ('list', 'object')})
        asked = [(route, name, body) for route in sorted(routes) for name, body in bodies.items()]
        for route, schema in request_schemas().items():
            whole = {key_of(field): example(field, 1) for field in schema.load_fields.values()}
            places = {'unknown': {**whole, 'later': HERE}, 'only unknown': {'later': HERE}, **dict(free_places(schema))}
            asked += [(route, (place, kind, depth), text_with(body, depth, kind)) for place, body in places.items()
                      for depth in DEPTHS for kind in ('list', 'object')]
        answers = {(route, name): await answers_to(route, body, **{HEADER_API_KEY: 'ADMIN123'}) for route, name, body in asked}
        assert len(answers) == len(asked)
        assert {asked: status for asked, status in answers.items() if status >= 500} == {}
        assert {200, 400, 404, 422} <= set(answers.values())

    async def test_every_route_has_an_answer_for_the_last_levels_that_python_reads(self, answers_to):
        """The handler is called from deeper in the server than the check of the body, so what the check could just read can be too
        much for the handler. Where that is depends on the version of Python and on the calls before, so the server is asked."""
        async def answer(route, body, depth, kind='list'):
            return await answers_to(route, text_with(body, depth, kind), **{HEADER_API_KEY: 'ADMIN123'})

        some_route, deep = 'POST /objectives', {'later': HERE}
        read, refused = sys.getrecursionlimit() // 2, DEPTHS[-1]
        assert await answer(some_route, deep, read) != 422 == await answer(some_route, deep, refused)
        while refused - read > 1:
            depth = (read + refused) // 2
            if await answer(some_route, deep, depth) == 422:
                refused = depth
            else:
                read = depth
        answers = {}
        for route, schema in request_schemas().items():
            whole = {key_of(field): example(field, 1) for field in schema.load_fields.values()}
            for place, body in (('unknown', {**whole, **deep}), ('only unknown', deep)):
                for kind in ('list', 'object'):
                    for depth in range(refused - NEAR_THE_LIMIT, refused + NEAR_THE_LIMIT):
                        answers[route, place, kind, depth] = await answer(route, body, depth, kind)
        assert {asked: status for asked, status in answers.items() if status >= 500} == {}
        assert len({route for (route, _, _, depth), status in answers.items() if depth < refused and status != 422}) >= 20

    async def test_a_handler_can_run_out_of_levels_that_the_check_had(self, answers_to, monkeypatch):
        """The same with every body, in every version of Python: here each body can be read once, by the check."""
        make_data_folders()
        loads, reads = json.loads, []

        def load_once(text, **kwargs):
            text = text if isinstance(text, str) else text.decode()
            reads.append(text)
            if text == sent and reads.count(text) > 1:
                raise RecursionError
            return loads(text, **kwargs)

        async def load_body_once(request, **_):
            return load_once(await request.text())

        monkeypatch.setattr(json, 'loads', load_once)
        monkeypatch.setattr('aiohttp.web_request.BaseRequest.json', load_body_once)
        answers = {}
        for route, schema in request_schemas().items():
            whole = {key_of(field): example(field, 1) for field in schema.load_fields.values()}
            needed = {key_of(field): whole[key_of(field)] for field in schema.load_fields.values() if field.required}
            for body in (whole, needed):
                reads, sent = [], json.dumps(body)
                if await answers_to(route, sent) == 401:  # the check has accepted it, and asks who sends it
                    reads = []
                    answers[route] = await answers_to(route, sent, **{HEADER_API_KEY: 'ADMIN123'}), reads.count(sent)
        assert {route: answer for route, answer in answers.items() if answer != (400, 2)} == {}
        assert set(answers) == set(request_schemas()) and len(answers) >= 37

    async def test_deepest_step_is_kept(self):
        for depth, accepted in ((MAX_DEPTH - 1, True), (MAX_DEPTH, False)):  # the step itself is a level
            step = dict(ability_id='1', later=json.loads(nested(depth)))
            for item in (step, copy.deepcopy(step)):
                errors = AdversarySchema().validate(dict(atomic_ordering=[item]))
                assert ('levels' in str(errors)) != accepted
            data = dict(id='deep', name='deep', atomic_ordering=[step])
            if accepted:
                assert b'later' in RestService._to_yaml(Adversary, data)
            else:
                with pytest.raises(ma.ValidationError):
                    RestService._to_yaml(Adversary, data)

    async def test_error_of_a_handler_stays_one(self):
        """Only a body can be told to have too many levels."""
        async def handler(_):
            raise RecursionError
        request = mock.MagicMock(app={'_apispec_request_data_name': 'data'})
        request.__contains__.return_value = True
        with pytest.raises(RecursionError):
            await apispec_request_validation_middleware(request, handler)

    @pytest.mark.parametrize('depth', (2, *DEPTHS))
    async def test_old_address(self, api_v2_client, api_cookies, depth, monkeypatch, tmp_path):
        monkeypatch.chdir(tmp_path)
        (tmp_path / 'data' / 'adversaries').mkdir(parents=True)
        for item in (dict(atomic_ordering=[dict(ability_id='1', later=HERE)]), dict(atomic_ordering=['1'], later=HERE)):
            body = dict(index='adversaries', id='deep', name='deep', description='', **item)
            async with api_v2_client.put('/api/rest', data=text_with(body, depth), cookies=api_cookies) as resp:
                assert resp.status == (200 if depth == 2 else 400), (depth, await resp.text())

    async def test_every_field_of_the_old_address(self, api_v2_client, api_cookies, monkeypatch, tmp_path):
        """Each request that test_replaces_old_api.py knows, with a value of many levels in the place of one of its fields, or in one more."""
        monkeypatch.chdir(tmp_path)
        requests = [case.old for case in CASES.values() if case.old.path == '/api/rest' and case.old.body]
        assert len({(request.method, request.body['index']) for request in requests}) >= 28
        for request in requests:
            for field in {*request.body, 'later'} - {'index'}:
                body = dict(request.body, **{field: HERE})
                async with api_v2_client.request(request.method, '/api/rest', data=text_with(body, DEPTHS[0], 'object'), cookies=api_cookies) as resp:
                    assert (resp.status, 'levels' in await resp.text()) == (400, True), (request.method, body)
