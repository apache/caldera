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

import marshmallow as ma
import pytest
import yaml

from app.objects.c_planner import Planner
from app.objects.secondclass.c_fact import Fact
from app.utility.base_world import BaseWorld
from tests.wrong_kinds import KINDS

SHOWN = [dict(trait='a.b', value='1'), dict(trait='d', value='c')]
SAVED_EARLIER = [{'a.b': 1}, {'d': 'c'}]
READ = [('a.b', '1'), ('d', 'c')]
FORMS = {
    'as the API shows them': (SHOWN, READ),
    'as earlier versions saved them': (SAVED_EARLIER, READ),
    'none, as the API shows it': ([], []),
    'none, as earlier versions saved it': (None, []),
}

# Every field of a file, each with a value of its own.
CONTENT = dict(id='test', name='test', description='text', module='app.planners.atomic', params=dict(a=1), stopping_conditions=SHOWN,
               ignore_enforcement_modules=['module'], allow_repeatable_abilities=True, supports_steps=True)


def _conditions(planner):
    return [(fact.trait, fact.value) for fact in planner.stopping_conditions]


@pytest.fixture
def read_file(data_svc, tmp_path):
    """Read a file with this content as the start of the server does, and get its planner."""
    async def _read_file(content):
        path = tmp_path / 'test.yml'
        path.write_text(yaml.safe_dump(content))
        data_svc.ram['planners'].clear()
        await data_svc.load_yaml_file(Planner, str(path), BaseWorld.Access.RED)
        return data_svc.ram['planners'].pop()
    return _read_file


class TestStoppingConditions:
    @pytest.mark.parametrize('conditions, expected', FORMS.values(), ids=FORMS)
    async def test_file_of_a_planner(self, read_file, conditions, expected):
        """The form of the conditions changes nothing in the other fields."""
        assert set(CONTENT) == {field.data_key or name for name, field in Planner.load_schema.load_fields.items()} - {'plugin'}
        planner = await read_file(dict(CONTENT, stopping_conditions=conditions))
        assert _conditions(planner) == expected
        shown = Planner.load_schema.dump(planner)
        assert {name: shown[name] for name in CONTENT if name != 'stopping_conditions'} == {
            name: value for name, value in CONTENT.items() if name != 'stopping_conditions'}
        assert _conditions(Planner.load(shown)) == expected

    async def test_condition_on_a_name_that_a_fact_uses_too(self, read_file):
        """In the form of earlier versions the name can also be that of a field of a fact."""
        names = [name for name in Fact.schema.fields if name != 'trait']
        assert len(names) >= 12
        planner = await read_file(dict(CONTENT, stopping_conditions=[{name: 'x'} for name in names]))
        assert _conditions(planner) == [(name, 'x') for name in names]

    async def test_file_that_does_not_name_the_conditions(self, read_file):
        assert _conditions(await read_file({name: value for name, value in CONTENT.items() if name != 'stopping_conditions'})) == []

    @pytest.mark.parametrize('content', [value for kind, value in KINDS.items() if kind != 'object'], ids=repr)
    async def test_file_that_has_no_object(self, read_file, content):
        with pytest.raises(ma.ValidationError) as error:
            await read_file(content)
        assert error.value.messages == {'_schema': ['Invalid input type.']}

    @pytest.mark.parametrize('conditions', [[Fact('a.b', '1'), Fact('d', 'c')], SAVED_EARLIER])
    def test_planner_made_by_code(self, conditions):
        assert [(trait, str(value)) for trait, value in _conditions(Planner(name='test', stopping_conditions=conditions))] == READ

    @pytest.mark.parametrize('wrong', [None, SAVED_EARLIER, 'a.b', dict(a=1), [5], [{}], [dict(value='b')], [dict(a=1, b=2)], [dict(trait='a', value='b'), dict(trait=None)]])
    def test_wrong_conditions_are_refused(self, wrong):
        """Only a file may have the forms of earlier versions."""
        for schema in (Planner.schema, Planner.load_schema):
            with pytest.raises(ma.ValidationError):
                schema.load(dict(name='test', stopping_conditions=wrong))
