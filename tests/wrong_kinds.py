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

"""Finds the places in the core schemas where a value of the wrong kind can be put: a list in the place of an object, a text in
the place of a list, an object without its parts, and the same at any depth of an object that is right everywhere else. The tests of
the schemas and of the API share it. The schemas, their fields and the names that only a `pre_load` hook knows are read from the
code."""

import copy
import datetime
import functools
import importlib
import pkgutil
from collections import namedtuple
from types import CodeType

import marshmallow as ma

import app.api.v2.schemas
import app.objects
from app.objects.c_adversary import STEP_PLATFORMS
from app.objects.c_operation import Operation
from app.utility.config_util import MAX_NAME_BYTES

KINDS = dict(null=None, text='text', number=5, flag=True, list=['text'], object={'wrong': 'text'})

# name: the field, None for the whole body. body: what is sent. refused: False if the value may also be taken. path: the way to a
# field that is not one of the body itself.
Place = namedtuple('Place', 'name body refused path', defaults=[()])

STORED = 'stored'  # the id of the objects that the tests of the API have
TOO_LONG = 'a' * (MAX_NAME_BYTES + 1)  # no file or folder can have this name

# Valid values that a field does not tell. If one is no longer valid, the example of its schema is refused, which the tests see.
EXAMPLES = {
    ('AbilitySchema', 'privilege'): 'User',
    ('AgentLinkRequestSchema', 'ability_id'): STORED,
    ('AgentLinkRequestSchema', 'obfuscator'): 'plain-text',
    ('ConfigUpdateSchema', 'prop'): 'ability_refresh',
    ('ConfigUpdateSchema', 'value'): '60',
    ('ExecutorSchema', 'name'): 'sh',
    ('ExecutorSchema', 'platform'): 'linux',
    ('LinkSchema', 'paw'): STORED,
    ('OperationSchema', 'adversary'): dict(adversary_id=STORED),  # The other parts of an object inside another one are made too.
    ('OperationSchema', 'jitter'): '2/8',
    ('OperationSchema', 'obfuscator'): 'plain-text',
    ('OperationSchema', 'planner'): dict(id=STORED),
    ('OperationSchema', 'source'): dict(id=STORED),
    ('OperationSchema', 'state'): Operation.States.RUNNING.value,
    ('StepMetadataSchema', 'executor_facts'): {STEP_PLATFORMS[0]: [dict(trait='trait', value='value')]},
}
# Fields that no valid object has, because the server refuses them: the examples have none, and one more place has a valid value.
REFUSED_FIELDS = {('AbilitySchema', 'access'), ('VisibilitySchema', 'adjustments')}
# Known faults, older than these tests: a valid value in these fields ends in an error that is no refusal. The examples have none.
# An entry has to go when its schema is repaired.
FAULTY_FIELDS = {
    # The next schemas only show an object, no request loads them.
    ('OperationSchemaAlt', 'hosts'), ('PluginChangeResultSchema', 'not_loaded'), ('PluginChangeResultSchema', 'reasons'),
    ('PluginChangeResultSchema', 'saved'),
    ('VisibilitySchema', 'score'),
}


def find_schemas():
    for package in (app.objects, app.api.v2.schemas):
        for module in pkgutil.walk_packages(package.__path__, package.__name__ + '.'):
            importlib.import_module(module.name)
    found = [ma.Schema]
    for schema in found:
        found += [s for s in schema.__subclasses__() if s.__module__.startswith('app.') and s not in found]
    return found[1:]


def get_hook_names(schema):
    """The names in the code of the `pre_load` hooks of a schema that are not names of its fields, like `phases`. A name can be a
    text inside the hook or a constant of its module. A name that the hook gets in another way, for example from an attribute or
    from a function that it calls, is not found."""
    def names(code, constants):
        for constant in (*code.co_consts, *(constants.get(name) for name in code.co_names)):
            if isinstance(constant, CodeType):
                yield from names(constant, constants)
            else:
                yield from (n for n in (constant if isinstance(constant, tuple) else [constant]) if isinstance(n, str) and n.isidentifier())

    hooks = [getattr(type(schema), hook[0]) for hook in schema._hooks.get('pre_load', [])]
    fields = {field.data_key or name for name, field in schema.load_fields.items()}
    return sorted({name for hook in hooks for name in names(hook.__code__, hook.__globals__)} - fields)


def _is_ignored(schema, name):
    """True if a `pre_load` hook takes the field out of the data, whatever its value is: only the server sets it."""
    data = {name: ''}
    try:
        for hook in schema._hooks.get('pre_load', []):
            data = getattr(schema, hook[0])(data)
    except ma.ValidationError:
        return False
    return name not in data


def _get_wrong_values(field):
    """Values of the wrong kind for a field, also one step inside a list or an object."""
    if isinstance(field, ma.fields.List) or isinstance(field, ma.fields.Nested) and field.many:
        yield from (value for kind, value in KINDS.items() if kind not in ('null', 'list'))
        if isinstance(field, ma.fields.List):
            yield from ([value] for value in _get_wrong_values(field.inner))
    elif isinstance(field, (ma.fields.Nested, ma.fields.Dict)):
        yield from (value for kind, value in KINDS.items() if kind not in ('null', 'object'))
        if getattr(field, 'value_field', None):
            yield from ({'wrong': value} for value in _get_wrong_values(field.value_field))
    elif isinstance(field, (ma.fields.String, ma.fields.Number, ma.fields.Boolean, ma.fields.DateTime)):
        yield from (KINDS['list'], KINDS['object'])


def _get_incomplete_objects(field):
    """Objects without the parts they need, for a field that holds an object or a list of objects: none, an unknown one, and each
    single one. An object may need nothing, so they can be right."""
    inner = field.inner if isinstance(field, ma.fields.List) else field
    if isinstance(inner, ma.fields.Nested):
        parts = [part.data_key or name for name, part in inner.schema.load_fields.items()]
        for value in ({}, KINDS['object'], *({part: 'text'} for part in parts)):
            yield value if inner is field and not field.many else [value]


def get_places(schema):
    """Every place of a schema with each value of the wrong kind."""
    for kind, value in KINDS.items():
        if kind not in ('object', 'list'):  # the next line has the list
            yield Place(None, value, kind != 'null')
        yield Place(None, [value], True)
    yield from (Place(None, value, False) for value in ({}, KINDS['object']))
    for name, field in schema.load_fields.items():
        name = field.data_key or name
        refused = not _is_ignored(schema, name)
        values = list(_get_wrong_values(field))
        yield from (Place(name, {name: value}, refused) for value in values)
        if not values:  # an enumeration, or a field with a function of its own
            yield from (Place(name, {name: value}, False) for kind, value in KINDS.items() if kind != 'null')
        yield from (Place(name, {name: value}, False) for value in _get_incomplete_objects(field))
        if not field.allow_none:
            yield Place(name, {name: None}, False)
    for name in get_hook_names(schema):
        for value in KINDS.values():
            yield from (Place(name, {name: v}, False) for v in (value, [value], {'wrong': value}))


def _get_part_names(schema):
    """The names of the fields that a valid object can have."""
    names = {name: field.data_key or name for name, field in schema.load_fields.items()}
    return [key for name, key in names.items() if (type(schema).__name__, name) not in REFUSED_FIELDS | FAULTY_FIELDS and not _is_ignored(schema, key)]


def _get_field(schema, key):
    return next(field for name, field in schema.load_fields.items() if key == (field.data_key or name))


def make_example(field):
    """A valid value for a field; for a schema an object with every field that it can have."""
    if isinstance(field, ma.Schema):
        return {key: make_example(_get_field(field, key)) for key in _get_part_names(field)}
    known = EXAMPLES.get((type(field.parent).__name__, field.name), field.metadata.get('example'))
    choices = [choice for check in field.validators if isinstance(check, ma.validate.OneOf) for choice in check.choices]
    if known and isinstance(field, ma.fields.Nested):
        return dict(make_example(field.schema), **known)
    if known or choices:
        return copy.deepcopy(known or choices[0])
    if hasattr(field, 'enum'):
        return next(iter(field.enum)).name
    if isinstance(field, ma.fields.Nested):
        return [make_example(field.schema)] if field.many else make_example(field.schema)
    if isinstance(field, ma.fields.List):
        return [make_example(field.inner)]
    if isinstance(field, ma.fields.Dict):
        return {'key': make_example(field.value_field) if field.value_field else 'text'}
    if isinstance(field, ma.fields.Boolean):
        return True
    if isinstance(field, ma.fields.Number):
        return 1
    if isinstance(field, ma.fields.DateTime):
        return datetime.datetime(2021, 1, 1).strftime(field.format)
    return field.name or 'text'  # the names differ, so it is seen when a hook puts one value in the place of another


def _find_objects(field, value, path=()):
    """Every object in a valid value, at any depth: the way to it and its schema."""
    if isinstance(field, ma.fields.Nested) and not field.many:
        field = field.schema
    if isinstance(field, ma.Schema):
        yield path, field
        for key in _get_part_names(field):
            yield from _find_objects(_get_field(field, key), value[key], (*path, key))
    elif isinstance(field, (ma.fields.List, ma.fields.Nested)):
        yield from _find_objects(field.inner if isinstance(field, ma.fields.List) else field.schema, value[0], (*path, 0))
    elif isinstance(field, ma.fields.Dict) and field.value_field:
        key = next(iter(value))
        yield from _find_objects(field.value_field, value[key], (*path, key))


def get_value(body, path):
    return functools.reduce(lambda part, key: part[key], path, body)


def _put(body, path, value):
    """A copy of a body with another value at the end of a path."""
    body = copy.deepcopy(body)
    get_value(body, path[:-1])[path[-1]] = value
    return body


def _is_replaced(objects, body, path):
    """True if a `pre_load` hook of an object on the way takes the value away or puts another one in its place."""
    for start, schema in objects:
        if path[:len(start)] == start:
            data = copy.deepcopy(get_value(body, start))
            try:
                for hook in schema._hooks.get('pre_load', []):
                    data = getattr(schema, hook[0])(data)
            except Exception:  # The load of the whole object shows whether it is a refusal.
                continue
            try:
                if get_value(data, path[len(start):]) != get_value(body, path):
                    return True
            except (KeyError, IndexError):
                return True
    return False


def get_deep_places(schema):
    """Every field at any depth of an object that is valid everywhere else, one at a time: without a value, and with each value of
    the wrong kind. And every object at any depth with a field that nobody knows, and with one that the server refuses."""
    example = make_example(schema)
    objects = list(_find_objects(schema, example))

    def make_place(path, value, refused):
        return Place(path[-1], _put(example, path, value), refused, path)

    for start, part in objects:
        inside = any(_is_replaced(objects, example, start[:end]) for end in range(1, len(start) + 1))
        yield make_place((*start, 'unknown'), 'text', part.unknown == ma.RAISE and not inside)
        for name, field in part.load_fields.items():
            path = (*start, field.data_key or name)
            if (type(part).__name__, name) in REFUSED_FIELDS:
                yield make_place(path, make_example(field), False)
            if path[-1] in _get_part_names(part):
                refused = not inside and not _is_replaced(objects, example, path)
                yield make_place(path, None, refused and not field.allow_none and not _is_replaced(objects, _put(example, path, None), path))
                yield from (make_place(path, value, refused) for value in _get_wrong_values(field))


def get_missing_fields(schema):
    """An object that is valid, except that one field is not there, at any depth."""
    example = make_example(schema)
    for start, part in _find_objects(schema, example):
        for name in _get_part_names(part):
            body = copy.deepcopy(example)
            del get_value(body, start)[name]
            yield Place(name, body, False, (*start, name))


def get_every_place(schema, value):
    """An object that is valid, except that one field has this value: each field at any depth, also one that only the server sets, that only
    a hook knows or that nobody knows."""
    example = make_example(schema)
    for start, part in _find_objects(schema, example):
        for name in (*(field.data_key or name for name, field in part.fields.items()), *get_hook_names(part), 'unknown'):
            yield Place(name, _put(example, (*start, name), value), False, (*start, name))


def get_unknown_values(schema):
    """An object that is valid, except for one text or one number at any depth: it is of the right kind, but nobody knows it, a text that
    JSON can write and UTF-8 cannot, or one that is too long for the name of a file."""
    example = make_example(schema)

    def find(value, path=()):
        items = value.items() if isinstance(value, dict) else enumerate(value) if isinstance(value, list) else ()
        for key, inner in items:
            yield from find(inner, (*path, key))
        if type(value) in (str, int) and path:
            for unknown in ('unknown text', 'half a pair \ud800', TOO_LONG) if isinstance(value, str) else (7777,):
                yield path, unknown

    for path, value in find(example):
        yield Place(path[-1], _put(example, path, value), False, path)


def get_longer_lists(example):
    """For every list in an object, at any depth: the way to it, and the objects in which it has one entry more. The new entry differs from
    the first one in one of its texts, or not at all: which of these a list takes, only the server knows."""
    def find(value, path=()):
        yield path, value
        for key, inner in value.items() if isinstance(value, dict) else enumerate(value) if isinstance(value, list) else ():
            yield from find(inner, (*path, key))

    for path, entries in find(example):
        if isinstance(entries, list) and entries:
            others = [_put([entries[0]], (0, *way), text + ' 2')[0] for way, text in find(entries[0]) if isinstance(text, str)]
            yield path, [_put(example, path, [*entries, other]) for other in (*others, entries[0])]
