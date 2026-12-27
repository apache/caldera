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

"""An ability is the same as one that is loaded for the first time when a field was taken out of its file. For fields that get
another value see tests/api/v2/test_abilities_of_a_file.py.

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
KEPT_FROM_BEFORE = {'additional_info', 'privilege', 'tactic', 'technique_id', 'technique_name'}
FIELDS = [name for name in Ability.schema.load_fields if name not in NOT_FROM_THE_FILE]
TAKEN_OVER_LATER = pytest.mark.xfail(raises=AssertionError, strict=True, reason='the ability keeps the value from before')


def _make_value(field, flag):
    """A value that the field accepts, for a flag the given one."""
    if isinstance(field, ma.fields.Nested):
        return {name: _make_value(part, flag) for name, part in field.schema.load_fields.items()}
    if isinstance(field, ma.fields.List):
        return [_make_value(field.inner, flag)]
    if isinstance(field, ma.fields.Dict):
        return {'word': 'word'}
    if isinstance(field, ma.fields.Boolean):
        return flag
    if isinstance(field, ma.fields.Integer):
        return 5
    assert isinstance(field, ma.fields.String), field
    return field.name


def _make_ability(flag):
    return {'id': 'changed', **{name: _make_value(Ability.schema.load_fields[name], flag) for name in FIELDS}}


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
        assert len(FIELDS) >= 13 and NOT_FROM_THE_FILE.keys() <= Ability.schema.load_fields.keys() and KEPT_FROM_BEFORE <= set(FIELDS)

    @pytest.mark.parametrize('name', [pytest.param(name, marks=TAKEN_OVER_LATER if name in KEPT_FROM_BEFORE else ()) for name in FIELDS])
    async def test_a_field_that_was_taken_out_has_its_default(self, tmp_path, name):
        before = _make_ability(name != 'delete_payload')
        after = {key: value for key, value in before.items() if key != name}
        fresh = await _load(tmp_path, after)
        assert fresh != await _load(tmp_path, before), 'the field had its default from the start'
        assert await _load(tmp_path, before, after) == fresh
