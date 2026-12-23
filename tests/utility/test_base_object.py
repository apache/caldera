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
import functools
import importlib
import inspect
import itertools
import pathlib

import pytest

from app.utility.base_object import BaseObject
from app.utility.base_object import AppConfigGlobalVariableIdentifier
from app.utility.base_world import BaseWorld
from app.utility.config_util import CONTACT_SECRETS


@pytest.fixture
def base_world():
    BaseWorld.apply_config(
        name='main',
        config={
            'app.foo': 'foo',
            'app.bar': 'bar',
            'auth.baz': 'not an app. item'
        }
    )

    yield BaseWorld

    BaseWorld.clear_config()


def test_replace_app_props(base_world):
    base_object = BaseObject()
    command = 'echo #{foo} #{app.foo} #{app.bar} #{app.foo.do.not.replace.me}'
    replaced = base_object.replace_app_props(BaseWorld.encode_string(command))
    expected = 'echo #{foo} foo bar #{app.foo.do.not.replace.me}'
    assert expected == BaseWorld.decode_bytes(replaced)


@pytest.mark.parametrize('name', CONTACT_SECRETS)
def test_replace_app_props_leaves_contact_credentials_alone(base_world, name):
    BaseWorld.set_config(name='main', prop=name, value='configured')
    command = 'echo #{%s} #{app.foo}' % name
    replaced = BaseObject().replace_app_props(BaseWorld.encode_string(command))
    assert BaseWorld.decode_bytes(replaced) == 'echo #{%s} foo' % name


def test_is_global_variable_identifies_variable_starting_with_app(base_world):
    global_variable_owner = AppConfigGlobalVariableIdentifier()
    assert global_variable_owner.is_global_variable('app.foo')
    assert global_variable_owner.is_global_variable('app.bar')


def test_is_global_variable_identifies_variable_ignores_non_config_key(base_world):
    global_variable_owner = AppConfigGlobalVariableIdentifier()

    # Starts with 'app.' but not a configuration key
    assert global_variable_owner.is_global_variable('app.this.does.not.exist') is False


def test_is_global_variable_identifies_variable_ignores_config_keys_not_starting_with_app(base_world):
    global_variable_owner = AppConfigGlobalVariableIdentifier()

    # Is a config item but doesn't start with 'app.'
    assert global_variable_owner.is_global_variable('auth.baz') is False


APP = pathlib.Path(inspect.getfile(BaseObject)).parents[1]


def load(path):
    return importlib.import_module('.'.join(path.relative_to(APP.parent).with_suffix('').parts))


def every_object_class():
    """The classes that can be made without a value for each field."""
    for path in APP.rglob('c_*.py'):
        load(path)
    found, todo = {BaseObject}, [BaseObject]
    while todo:
        new = set(todo.pop().__subclasses__()) - found
        found |= new
        todo += new
    return sorted((cls for cls in found if cls.__module__.startswith('app.') and not inspect.isabstract(cls)), key=str)


def every_matcher():
    """The functions of core that compare an object with criteria, as (object, criteria) -> object or None."""
    found = {}
    for path in APP.rglob('*.py'):
        for owner in [node for node in ast.walk(ast.parse(path.read_text())) if isinstance(node, ast.ClassDef)]:
            for node in owner.body:
                arguments = [argument.arg for argument in node.args.args] if isinstance(node, ast.FunctionDef) else []
                if node.__class__ is ast.FunctionDef and node.name.endswith('match') and arguments[-1:] == ['criteria']:
                    cls = getattr(load(path), owner.name)
                    method = getattr(cls, node.name)
                    found[f'{owner.name}.{node.name}'] = method if len(arguments) == 2 else functools.partial(method, cls.__new__(cls))
    return found


class TestMatch:
    """An object matches if each criterion holds by itself. A value in a tuple may be there twice."""

    WANTED = ['held', 'other', *(wanted for n in range(4) for wanted in itertools.product(('held', 'other'), repeat=n))]

    def test_every_class_and_combination(self):
        classes, matchers = every_object_class(), every_matcher()
        assert len(classes) >= 25 and len(matchers) >= 2, (classes, matchers)
        for cls, match in itertools.product(classes, matchers.values()):
            obj = cls.__new__(cls)  # a comparison needs no more than the fields it is asked about
            obj.one = obj.two = 'held'
            for one, two in itertools.product(self.WANTED, repeat=2):
                holds = ['held' in wanted if isinstance(wanted, tuple) else 'held' == wanted for wanted in (one, two)]
                expected = obj if all(holds) else None
                assert obj.match(dict(one=one, two=two)) is expected, (cls, one, two)
                assert match(obj, dict(one=one, two=two)) is expected, (match, cls, one, two)

    def test_criteria_that_are_left_out_or_unknown(self):
        obj = BaseObject()
        for match in every_matcher().values():
            assert match(obj, None) is obj and match(obj, {}) is obj
            with pytest.raises(AttributeError):
                match(obj, dict(access=(), unknown='x'))
