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
