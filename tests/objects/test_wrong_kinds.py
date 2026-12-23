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

import copy

import marshmallow as ma
import pytest

from app.objects.c_adversary import Adversary, AdversarySchema
from app.objects.c_objective import Objective
from tests.wrong_kinds import KINDS, find_schemas, get_hook_names, get_places

SCHEMAS = {schema.__name__: schema for schema in find_schemas()}


def _find_faults(schema):
    """Load a value of the wrong kind in every place of a schema. It has to end in an error that names the field."""
    for place in get_places(schema):
        try:
            schema.load(copy.deepcopy(place.body))
        except ma.ValidationError as e:
            if place.refused and (place.name or '_schema') not in e.normalized_messages():
                yield '%s: the error does not name the field: %s' % (place.body, e)
        except Exception as e:
            yield '%s: %r' % (place.body, e)
        else:
            if place.refused:
                yield '%s: taken' % place.body


class TestWrongKinds:

    def test_the_schemas_are_found(self):
        """The numbers of the day this test was written; lower them only with a reason."""
        assert len(SCHEMAS) >= 68
        assert sum(bool(schema._hooks.get('pre_load')) for schema in SCHEMAS.values()) >= 14
        assert sum(1 for schema in SCHEMAS.values() for _ in get_places(schema())) >= 2760
        assert 'phases' in get_hook_names(AdversarySchema())

    @pytest.mark.parametrize('name', SCHEMAS)
    @pytest.mark.parametrize('partial', [False, True], ids=['whole', 'partial'])
    def test_a_value_of_the_wrong_kind_is_refused(self, name, partial):
        """`partial` is how PUT and PATCH load an object."""
        faults = list(_find_faults(SCHEMAS[name](partial=partial)))
        assert not faults, '%d faults\n%s' % (len(faults), '\n'.join(faults))

    @pytest.mark.parametrize('goal', [value for kind, value in KINDS.items() if kind != 'object'], ids=repr)
    def test_a_goal_has_to_be_an_object(self, goal):
        with pytest.raises(ma.ValidationError) as error:
            Objective.load(dict(id='1', name='test', goals=[dict(target='a', value='b'), goal]))
        assert set(error.value.messages) == {'goals'}
        assert set(error.value.messages['goals']) == {1}

    @pytest.mark.parametrize('phases', [
        *(value for kind, value in KINDS.items() if kind != 'object'),
        *({'1': ['a'], '2': value} for kind, value in KINDS.items() if kind != 'list')], ids=repr)
    def test_phases_have_to_be_an_object_with_lists(self, phases):
        """A text in the place of a list would become one step per letter."""
        with pytest.raises(ma.ValidationError) as error:
            Adversary.load(dict(id='1', name='test', phases=phases))
        assert set(error.value.messages) == {'phases'}

    def test_phases_are_still_read(self):
        adversary = Adversary.load(dict(id='1', name='test', phases={1: ['a', 'b'], 2: ['c'], 3: []}))
        assert adversary.atomic_ordering == ['a', 'b', 'c']
