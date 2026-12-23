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
from app.objects.c_source import Adjustment, Source, SourceSchema
from tests.wrong_kinds import (
    FAULTY_FIELDS, KINDS, REFUSED_FIELDS, find_schemas, get_deep_places, get_hook_names, get_places, get_value, make_example
)

SCHEMAS = {schema.__name__: schema for schema in find_schemas()}
# Known faults, older than these tests: an object without its parts ends in an error that is no refusal. An entry has to go when
# its schema is repaired.
KNOWN_FAULTS = {
    **dict.fromkeys(('InstructionSchema', 'ObfuscatorSchema', 'ResultSchema', 'StepValueSchema'), {}),  # no request loads them so
    **dict.fromkeys(('PlannerSchema', 'PlannerLoadSchema'), dict(stopping_conditions=[dict(trait='text')])),
}


def _find_faults(schema):
    """Load a value of the wrong kind in every place of a schema. It has to end in an error that names the field."""
    for place in get_places(schema):
        if place.body is not None and place.body == KNOWN_FAULTS.get(type(schema).__name__):
            continue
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
        assert sum(1 for schema in SCHEMAS.values() for _ in get_places(schema())) >= 3440
        assert sum(1 for schema in SCHEMAS.values() for _ in get_deep_places(schema())) >= 5231
        assert 'phases' in get_hook_names(AdversarySchema())

    @pytest.mark.parametrize('name', SCHEMAS)
    @pytest.mark.parametrize('partial', [False, True], ids=['whole', 'partial'])
    def test_a_value_of_the_wrong_kind_is_refused(self, name, partial):
        """`partial` is how PUT and PATCH load an object."""
        faults = list(_find_faults(SCHEMAS[name](partial=partial)))
        assert not faults, '%d faults\n%s' % (len(faults), '\n'.join(faults))

    @pytest.mark.parametrize('name', SCHEMAS)
    @pytest.mark.parametrize('partial', [False, True], ids=['whole', 'partial'])
    def test_one_wrong_value_in_a_valid_object_is_refused(self, name, partial):
        """The object is valid except for one field, at any depth: it has no value, one of the wrong kind, or nobody knows the field."""
        schema, faults = SCHEMAS[name](partial=partial), []
        schema.load(make_example(schema))
        for place in get_deep_places(schema):
            case = '%s = %r' % ('.'.join(map(str, place.path)), get_value(place.body, place.path))
            try:
                schema.load(copy.deepcopy(place.body))
            except ma.ValidationError as e:
                if repr(place.name) not in str(e.normalized_messages()):
                    faults.append('%s: the error does not name the field: %s' % (case, e))
            except Exception as e:
                faults.append('%s: %r' % (case, e))
            else:
                if place.refused:
                    faults.append('%s: taken' % case)
        assert not faults, '%d faults\n%s' % (len(faults), '\n'.join(faults))

    @pytest.mark.parametrize('name, field', sorted(REFUSED_FIELDS | FAULTY_FIELDS))
    def test_fields_that_no_example_has_are_still_not_taken(self, name, field):
        schema = SCHEMAS[name]()
        value = make_example(schema.load_fields[field])
        with pytest.raises(ma.ValidationError if (name, field) in REFUSED_FIELDS else Exception) as error:
            schema.load(dict(make_example(schema), **{field: value}))
        assert ((name, field) in REFUSED_FIELDS) == (isinstance(error.value, ma.ValidationError) and field in error.value.messages)

    @pytest.mark.parametrize('name', KNOWN_FAULTS)
    def test_known_faults_are_still_there(self, name):
        errors = []
        for partial in (False, True):
            try:
                SCHEMAS[name](partial=partial).load(copy.deepcopy(KNOWN_FAULTS[name]))
            except Exception as e:
                errors.append(type(e))
        assert set(errors) - {ma.ValidationError}, 'It is repaired: take it out of KNOWN_FAULTS.'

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

    @pytest.mark.parametrize('step', [
        *(value for kind, value in KINDS.items() if kind != 'text'), {}, dict(ability_id=5), dict(ability_id='a', metadata='text')], ids=repr)
    def test_a_wrong_step_in_a_phase_is_refused_by_the_name_that_was_sent(self, step):
        with pytest.raises(ma.ValidationError) as error:
            Adversary.load(dict(id='1', name='test', phases={'1': ['a', step]}))
        assert set(error.value.messages) == {'phases'}

    def test_a_step_id_that_is_used_twice_in_phases_is_refused_by_the_name_that_was_sent(self):
        step = dict(ability_id='a', metadata=dict(step_id='same'))
        with pytest.raises(ma.ValidationError) as error:
            Adversary.load(dict(id='1', name='test', phases={'1': [step], '2': [step]}))
        assert set(error.value.messages) == {'phases'}

    @pytest.mark.parametrize('kind', [list, tuple])
    def test_phases_are_still_read(self, kind):
        step = dict(ability_id='c', metadata=dict(step_id='1'))
        adversary = Adversary.load(dict(id='1', name='test', phases={1: kind(['a', 'b']), 2: kind([step]), 3: kind()}))
        assert adversary.atomic_ordering == ['a', 'b', step]

    @pytest.mark.parametrize('adjustments', [
        *(value for kind, value in KINDS.items() if kind not in ('null', 'object')),
        *({'ability': value} for kind, value in KINDS.items() if kind != 'object'),
        *({'ability': {'trait': value}} for kind, value in KINDS.items() if kind != 'list'),
        *({'ability': {'trait': [dict(value='a', offset=1), value]}} for kind, value in KINDS.items() if kind != 'object')], ids=repr)
    def test_adjustments_have_to_be_an_object_with_lists_of_objects(self, adjustments):
        with pytest.raises(ma.ValidationError) as error:
            Source.load(dict(id='1', name='test', adjustments=adjustments))
        assert set(error.value.messages) == {'adjustments'}

    def test_adjustments_are_still_read(self):
        source = Source.load(dict(id='1', name='test', adjustments={'ability': {'trait': [dict(value='a', offset=1), dict(value='b', offset=2)]}}))
        assert source.adjustments == [Adjustment('ability', 'trait', 'a', 1), Adjustment('ability', 'trait', 'b', 2)]
        assert Source.load(dict(id='1', name='test', adjustments=None)).adjustments == []

    def test_facts_get_the_id_of_their_source(self):
        """Also at both ends of a relationship. Only a part of a source, as PATCH takes it, may have no id."""
        def make():
            return dict(facts=[dict(trait='a')], relationships=[dict(source=dict(trait='b'), target=dict(trait='c')), dict(source=dict(trait='d'))])

        source = Source.load(dict(make(), id='1', name='test'))
        facts = [*source.facts, *(fact for r in source.relationships for fact in (r.source, r.target) if fact.trait)]
        assert [(fact.trait, fact.source, fact.origin_type.name) for fact in facts] == [(trait, '1', 'IMPORTED') for trait in 'abcd']
        assert SourceSchema(partial=True).validate(make()) == {}
        in_tuples = Source.load({name: tuple(value) if isinstance(value, list) else value for name, value in dict(make(), id='1', name='test').items()})
        assert [fact.source for fact in in_tuples.facts] == ['1'] and in_tuples.relationships[0].source.source == '1'
        for name, value in make().items():
            assert SourceSchema().validate({name: value}) == {'id': ['A source with facts or relationships needs an id']}

    def test_a_relationship_without_a_source_is_refused_by_name(self):
        with pytest.raises(ma.ValidationError) as error:
            Source.load(dict(id='1', name='test', relationships=[dict(edge='has')]))
        assert error.value.messages == {'relationships': {0: {'source': ['Missing data for required field.']}}}
