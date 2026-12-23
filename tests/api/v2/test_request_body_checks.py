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
"""The check of a request body: how its time grows with the body.

The bodies come from the request schemas of the v2 routes, so a new route, list or check is tested without a change here.
"""

import enum
import gc
import time
from unittest import mock

import marshmallow as ma
import pytest

from app.api.v2 import make_app
from app.objects.c_adversary import AdversarySchema, StepField, StepSchema

ENTRIES = 1000

# Lists and dictionaries that cannot have many entries. An entry has to go when its list can.
WITHOUT_MANY_ENTRIES = {
    'StepMetadataSchema.executor_facts': 'takes one entry for each of the three systems',
    'PlannerLoadSchema.stopping_conditions': 'a planner with stopping conditions cannot be loaded',
}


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


def lists_of_any_length():
    """Every list and dictionary that a body can hold, once: in the outermost body, so that the checks of all schemas
    around it run too."""
    found = {}
    for schema in request_schemas().values():
        for name, field, body_with in fields_in(schema):
            limited = any(isinstance(v, ma.validate.Length) and v.max for v in field.validators)
            if isinstance(field, (ma.fields.List, ma.fields.Dict)) and not limited:
                depth = str(body_with('here')).count('{')
                if depth > found.get(name, (0,))[0]:
                    found[name] = depth, schema, field, body_with
    return {'.'.join(name): place[1:] for name, place in sorted(found.items())}


LISTS = lists_of_any_length()


def body_with_entries(field, body_with, count):
    values = [example(field, number) for number in range(1, count + 1)]
    if isinstance(field, ma.fields.Dict):
        return body_with({key: value for entry in values for key, value in entry.items()})
    return body_with([entry for value in values for entry in value])


def seconds_for(schema, field, body_with, count):
    body = body_with_entries(field, body_with, count)
    gc.collect()
    gc.disable()
    try:
        start = time.process_time()
        schema.load(body)
        return time.process_time() - start
    finally:
        gc.enable()


class TestTimeGrowsWithTheBody:
    def test_the_lists_are_found(self):
        assert len(LISTS) >= 45
        assert {'AdversarySchema.atomic_ordering', 'StepMetadataSchema.executor_facts', 'ObjectiveSchema.goals'} <= set(LISTS)

    @pytest.mark.parametrize('name', WITHOUT_MANY_ENTRIES)
    def test_exceptions_are_still_needed(self, name):
        with pytest.raises((AttributeError, ma.ValidationError)):
            seconds_for(*LISTS[name], ENTRIES)

    @pytest.mark.parametrize('name', sorted(set(LISTS) - set(WITHOUT_MANY_ENTRIES)))
    def test_four_times_the_entries_do_not_take_sixteen_times_as_long(self, name):
        short, long = [], []
        for _ in range(6):  # the shortest of a few runs, because a busy computer only makes a run longer
            short.append(seconds_for(*LISTS[name], ENTRIES))
            long.append(seconds_for(*LISTS[name], 4 * ENTRIES))
            if min(long) < 7 * min(short):
                break
        assert min(long) < 7 * min(short)

    @pytest.mark.parametrize('ids, named', [('abcd', []), ('abab', ['a', 'b']), ('ccca', ['c'])])
    def test_repeated_step_ids_are_named_once(self, ids, named):
        steps = [dict(ability_id='1', metadata=dict(step_id=step_id)) for step_id in ids]
        errors = AdversarySchema().validate(dict(atomic_ordering=['1', '1', *steps]))
        assert errors == (dict(atomic_ordering=['These step ids are used more than once: %s.' % ', '.join(named)]) if named else {})
