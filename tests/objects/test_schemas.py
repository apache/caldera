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
import ast
import importlib
import inspect
import itertools
import string
from pathlib import Path

import marshmallow as ma
import pytest


APP_DIR = Path(__file__).resolve().parents[2] / 'app'
WRONG_VALUES = ['BOGUS', 1, 1.5, True, [], {}, ['x'], {'x': 1}, object()]


def _find_schemas():
    """Return every marshmallow schema class defined under app/."""
    schemas = set()
    for path in sorted(APP_DIR.rglob('*.py')):
        if 'Schema' not in path.read_text(encoding='utf-8'):
            continue
        module = importlib.import_module('.'.join(path.relative_to(APP_DIR.parent).with_suffix('').parts))
        schemas.update(obj for obj in vars(module).values()
                       if inspect.isclass(obj) and issubclass(obj, ma.Schema) and obj.__module__ == module.__name__)
    return sorted(schemas, key=lambda schema: (schema.__module__, schema.__name__))


def _find_hooks(schema):
    """Return the names of the methods that marshmallow calls for a schema (@pre_load, @validates and so on)."""
    return sorted(name for name, method in inspect.getmembers(schema, inspect.isfunction)
                  if hasattr(method, '__marshmallow_hook__'))


def _odd_versions(value, parts):
    """Yield each wrong value, and the value with one part changed: in a text each word, which becomes two of the given parts with or
    without a sign between them, and in a list or dictionary, at any depth, each entry."""
    yield from WRONG_VALUES
    if isinstance(value, str):
        words = value.split()
        for place, one, sign, two in itertools.product(range(len(words)), parts, ('', *string.punctuation), parts):
            yield ' '.join([*words[:place], one + sign + two, *words[place + 1:]])
    elif isinstance(value, (dict, list)):
        for key in value if isinstance(value, dict) else range(len(value)):
            for odd in _odd_versions(value[key], parts):
                changed = value.copy()
                changed[key] = odd
                yield changed


def _is_number_or_text(value):
    """Whether an expression gives a number or text: a constant, int(...) and the like, or a choice with such a side."""
    if isinstance(value, ast.IfExp):
        return _is_number_or_text(value.body) or _is_number_or_text(value.orelse)
    if isinstance(value, ast.Call):
        return isinstance(value.func, ast.Name) and value.func.id in ('int', 'float', 'str', 'len', 'sum')
    return isinstance(value, ast.JoinedStr) or isinstance(value, ast.Constant) and not isinstance(value.value, (bool, type(None)))


def _non_boolean_writes(tree, names):
    """Yield (line, name) where a number or text is stored in one of the named attributes, or is the default of an argument with such
    a name."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            written = [(target.attr, node.value) for target in node.targets if isinstance(target, ast.Attribute)]
        elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == 'update'
                and len(node.args) == 2 and isinstance(node.args[0], ast.Constant)):
            written = [(node.args[0].value, node.args[1])]
        elif isinstance(node, ast.arguments):
            positional = node.posonlyargs + node.args
            written = [(argument.arg, default) for argument, default in
                       [*zip(positional[len(positional) - len(node.defaults):], node.defaults), *zip(node.kwonlyargs, node.kw_defaults)]]
        else:
            continue
        for name, value in written:
            if name in names and _is_number_or_text(value):
                yield value.lineno, name


SCHEMAS = _find_schemas()
HOOKS = [(schema, name) for schema in SCHEMAS for name in _find_hooks(schema)]
# fields that hold other fields or schemas run the hooks of those schemas and are left out
PLAIN_FIELDS = [(schema, name) for schema in SCHEMAS for name, field in schema().fields.items()
                if not isinstance(field, (ma.fields.Nested, ma.fields.List, ma.fields.Dict))]
# the fields that a method of the schema checks (@validates)
CHECKED_FIELDS = [(schema, name) for schema, hook in HOOKS
                  for _, options in getattr(schema, hook).__marshmallow_hook__.get('validates', ()) for name in options['field_names']]
# a valid value for each of them that has no example in its description
EXAMPLES = {
    'AdversarySchema.atomic_ordering': ['1', dict(ability_id='1', metadata=dict(
        step_id='1', group='1', executor_facts=dict(linux=[dict(trait='1', value='1')])))],
}


def _ids(value):
    return value.__name__ if inspect.isclass(value) else value


class TestSchemas:

    def test_schemas_hooks_and_fields_are_found(self):
        assert len(SCHEMAS) >= 73 and len(HOOKS) >= 60 and len(PLAIN_FIELDS) >= 331  # as many as on 23 Dec 2026
        assert len(CHECKED_FIELDS) >= 2  # as many as on 24 Dec 2026
        assert set(EXAMPLES) == {f'{schema.__name__}.{name}' for schema, name in CHECKED_FIELDS if 'example' not in schema().fields[name].metadata}

    @pytest.mark.parametrize('schema, hook', HOOKS, ids=_ids)
    def test_hook_accepts_extra_keyword_arguments(self, schema, hook):
        parameters = inspect.signature(getattr(schema, hook)).parameters.values()
        assert any(parameter.kind is parameter.VAR_KEYWORD for parameter in parameters), \
            'marshmallow passes keyword arguments (data_key, partial, unknown) to this method: add **kwargs'

    @pytest.mark.parametrize('schema, name', PLAIN_FIELDS, ids=_ids)
    def test_wrong_value_raises_nothing_but_a_validation_error(self, schema, name, long_number):
        field = schema().fields[name]
        for value in [*WRONG_VALUES, long_number]:
            try:
                field.deserialize(value)
            except ma.ValidationError:
                pass  # accepted values are fine here; any other exception would reach the client as a server error

    @pytest.mark.parametrize('schema, name', CHECKED_FIELDS, ids=_ids)
    def test_a_check_raises_nothing_but_a_validation_error(self, schema, name, long_number):
        field = schema().fields[name]
        example = field.metadata.get('example') or EXAMPLES[f'{schema.__name__}.{name}']
        assert schema().validate({name: example}, partial=True) == {}, 'the odd versions must be close to a valid value'
        for odd in _odd_versions(example, ('', '1', '\u00b2', long_number)):  # \u00b2: a digit, but no number for int()
            schema().validate({name: odd}, partial=True)  # gives the errors back; any other exception would reach the client as a server error

    def test_boolean_fields_are_only_set_to_booleans(self):
        names = {name for schema in SCHEMAS for name, field in schema().fields.items()
                 if isinstance(field, ma.fields.Boolean)}
        assert names
        found = [f'{path.relative_to(APP_DIR.parent)}:{line} {name}' for path in sorted(APP_DIR.rglob('*.py'))
                 for line, name in _non_boolean_writes(ast.parse(path.read_text(encoding='utf-8')), names)]
        assert not found, 'a marshmallow Boolean field shows the stored value unchanged'
