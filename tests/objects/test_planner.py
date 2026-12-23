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

from app.objects.c_planner import Planner
from app.objects.secondclass.c_fact import Fact

FORMS = {
    'as the API shows them': [dict(trait='a.b', value='1'), dict(trait='d', value='c')],
    'as earlier versions saved them': [{'a.b': 1}, {'d': 'c'}],
}


def _conditions(planner):
    return [(fact.trait, fact.value) for fact in planner.stopping_conditions]


class TestStoppingConditions:
    @pytest.mark.parametrize('conditions', FORMS.values(), ids=FORMS)
    def test_file_of_a_planner(self, conditions):
        content = dict(id='test', name='test', description='', stopping_conditions=conditions)
        planner = Planner.load(content)
        assert _conditions(planner) == [('a.b', '1'), ('d', 'c')]
        assert content['stopping_conditions'] is conditions
        assert _conditions(Planner.load(Planner.schema.dump(planner))) == _conditions(planner)

    @pytest.mark.parametrize('conditions', [[Fact('a.b', '1'), Fact('d', 'c')], FORMS['as earlier versions saved them']])
    def test_planner_made_by_code(self, conditions):
        assert [(trait, str(value)) for trait, value in _conditions(Planner(name='test', stopping_conditions=conditions))] == [
            ('a.b', '1'), ('d', 'c')]

    @pytest.mark.parametrize('wrong', ['a.b', dict(a=1), [5], [{}], [dict(value='b')], [dict(a=1, b=2)], [dict(trait='a', value='b'), dict(trait=None)]])
    def test_wrong_conditions_are_refused(self, wrong):
        for schema in (Planner.schema, Planner.load_schema):
            with pytest.raises(ma.ValidationError):
                schema.load(dict(name='test', stopping_conditions=wrong))
