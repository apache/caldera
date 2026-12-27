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

"""A value that nothing else describes can have only so many levels of lists and objects. The fields for such values come from the schemas."""

import json

import marshmallow as ma
import pytest

from app.objects.c_ability import Ability
from app.objects.c_planner import PlannerLoadSchema, PlannerSchema
from app.objects.secondclass.c_requirement import RequirementSchema
from app.utility.depth_limit import MAX_DEPTH, check_depth
from tests.many_levels import nested
from tests.wrong_kinds import find_schemas

# What takes a value with any names in it -> the value that it keeps.
KEPT_BY = {
    'match of a requirement': lambda value: RequirementSchema().load(dict(module='a', relationship_match=[value])).relationship_match[0],
    'parameters of a planner': lambda value: PlannerSchema().load(dict(params=value)).params,
    'parameters in the file of a planner': lambda value: PlannerLoadSchema().load(dict(params=value)).params,
    'information about an ability': lambda value: Ability(additional_info=value).additional_info,
    'names in the file of an ability': lambda value: Ability(**value).additional_info,
}


def is_free(field: ma.fields.Field) -> bool:
    """True if the field says nothing about what is inside the value."""
    inner = getattr(field, 'inner', field)
    return type(inner) in (ma.fields.Raw, ma.fields.Field) or isinstance(inner, ma.fields.Dict) and not inner.value_field


def find_free_fields() -> dict:
    """Each field for such a value in the schema of an object, by its name."""
    return {'%s.%s' % (schema.__name__, name): (schema, field) for schema in find_schemas() if schema.__module__.startswith('app.objects.')
            for name, field in schema().load_fields.items() if is_free(field)}


class TestDepthLimit:
    def test_the_number_of_levels(self):
        """Written as a number here on purpose: data files, agents and users can count on it, in every version of Python."""
        check_depth(json.loads(nested(20)))
        with pytest.raises(ma.ValidationError, match='20 levels'):
            check_depth(json.loads(nested(21)))

    def test_the_limit(self):
        for kind in ('list', 'object'):
            check_depth(json.loads(nested(MAX_DEPTH, kind)))
            with pytest.raises(ma.ValidationError, match='%d levels' % MAX_DEPTH):
                check_depth(json.loads(nested(MAX_DEPTH + 1, kind)))
        for value in (None, 'text', 1, [], {}):
            check_depth(value)

    def test_a_value_that_python_itself_cannot_go_through(self):
        value = 1
        for _ in range(200000):
            value = [value]
        with pytest.raises(ma.ValidationError):
            check_depth(value)

    @pytest.mark.parametrize('name', KEPT_BY)
    def test_a_value_at_the_limit_is_kept(self, name):
        value = json.loads(nested(MAX_DEPTH, 'object'))
        assert KEPT_BY[name](value) == value
        with pytest.raises(ma.ValidationError, match='%d levels' % MAX_DEPTH):
            KEPT_BY[name](json.loads(nested(MAX_DEPTH + 1, 'object')))

    def test_every_field_that_takes_anything_has_the_limit(self):
        found, without = find_free_fields(), []
        assert len(found) >= 4 and {'PlannerSchema.params', 'RequirementSchema.relationship_match'} <= set(found)
        for name, (schema, field) in found.items():
            value = json.loads(nested(2 * MAX_DEPTH, 'object'))
            try:
                schema(partial=True).load({field.data_key or field.name: [value] if isinstance(field, ma.fields.List) else value})
            except ma.ValidationError as e:
                assert (field.data_key or field.name) in e.messages, name
            else:
                without.append(name)
        assert not without
