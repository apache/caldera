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

"""An ability whose file has changed is the same as one that is loaded from the changed file for the first time.

The fields come from the schema of an ability, and the values from the types of the fields, so a new field is tested without a
change here. KEPT_FROM_BEFORE names the fields that still have the value from before until the next start without a saved state. The
test of such a field fails when the field is taken over, so that its name goes out of the table."""

import marshmallow as ma
import pytest
import yaml

from app.objects.c_ability import Ability
from app.service.data_svc import DataService
from app.utility.base_world import BaseWorld

NOT_FROM_THE_FILE = {
    'ability_id': 'another id is another ability',
    'access': 'the server gives it to the ability',
    'plugin': 'it comes from the folder of the file',
}
KEPT_FROM_BEFORE = {
    'test_a_changed_field_is_taken_over': {'additional_info'},
    'test_a_field_that_was_taken_out_has_its_default': {'additional_info', 'privilege', 'tactic', 'technique_id', 'technique_name'},
}
FIELDS = [name for name in Ability.schema.load_fields if name not in NOT_FROM_THE_FILE]


def _each_field(test):
    kept = KEPT_FROM_BEFORE[test.__name__]
    assert kept <= set(FIELDS)
    mark = pytest.mark.xfail(raises=AssertionError, strict=True, reason='the ability keeps the value from before')
    return pytest.mark.parametrize('name', [pytest.param(name, marks=mark if name in kept else ()) for name in FIELDS])(test)


def _make_value(field, text, flag):
    """A value that the field accepts, made of the text or, for a flag, the flag."""
    if isinstance(field, ma.fields.Nested):
        return {name: _make_value(part, text, flag) for name, part in field.schema.load_fields.items()}
    if isinstance(field, ma.fields.List):
        return [_make_value(field.inner, text, flag)]
    if isinstance(field, ma.fields.Dict):
        return {text: text}
    if isinstance(field, ma.fields.Boolean):
        return flag
    if isinstance(field, ma.fields.Integer):
        return len(text)
    assert isinstance(field, ma.fields.String), field
    return text


def _make_ability(text, flag):
    return {'id': 'changed', **{name: _make_value(Ability.schema.load_fields[name], text, flag) for name in FIELDS}}


async def _load(tmp_path, *versions):
    """The ability after its file had each of the versions."""
    data_svc, path = DataService(), tmp_path / 'ability.yml'
    for version in versions:
        path.write_text(yaml.safe_dump([version]))
        await data_svc.load_ability_file(str(path), BaseWorld.Access.RED)
    [ability] = data_svc.ram['abilities']
    return ability.display


class TestChangedAbilityFile:

    def test_the_fields_are_those_of_an_ability(self):
        assert len(FIELDS) >= 13 and NOT_FROM_THE_FILE.keys() <= Ability.schema.load_fields.keys()

    @_each_field
    async def test_a_changed_field_is_taken_over(self, tmp_path, name):
        before = _make_ability('first', True)
        after = {**before, name: _make_ability('second one', False)[name]}
        fresh = await _load(tmp_path, after)
        assert fresh != await _load(tmp_path, before)
        assert await _load(tmp_path, before, after) == fresh

    @_each_field
    async def test_a_field_that_was_taken_out_has_its_default(self, tmp_path, name):
        before = _make_ability('first', name != 'delete_payload')
        after = {key: value for key, value in before.items() if key != name}
        assert await _load(tmp_path, before, after) == await _load(tmp_path, after)
