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
the place of a list, an object without its parts. The tests of the schemas and of the API share it. The schemas, their fields and
the names that only a `pre_load` hook knows are read from the code."""

import importlib
import pkgutil
from collections import namedtuple
from types import CodeType

import marshmallow as ma

import app.api.v2.schemas
import app.objects

KINDS = dict(null=None, text='text', number=5, flag=True, list=['text'], object={'wrong': 'text'})

# name: the field, None for the whole body. body: what is sent. refused: False if the value may also be taken.
Place = namedtuple('Place', 'name body refused')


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
