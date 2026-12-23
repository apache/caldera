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

SHOWN = [dict(trait='a.b', value='1'), dict(trait='d', value='c')]
SAVED_EARLIER = [{'a.b': 1}, {'d': 'c'}]
READ = [('a.b', '1'), ('d', 'c')]
FORMS = {
    'as the API shows them': (SHOWN, READ),
    'as earlier versions saved them': (SAVED_EARLIER, READ),
    'none, as the API shows it': ([], []),
    'none, as earlier versions saved it': (None, []),
}


def _conditions(planner):
    return [(fact.trait, fact.value) for fact in planner.stopping_conditions]


class TestStoppingConditions:
    @pytest.mark.parametrize('conditions, expected', FORMS.values(), ids=FORMS)
    def test_file_of_a_planner(self, conditions, expected):
        content = dict(id='test', name='test', description='', stopping_conditions=conditions)
        planner = Planner.load(content)
        assert _conditions(planner) == expected
        assert content['stopping_conditions'] is conditions
        assert _conditions(Planner.load(Planner.schema.dump(planner))) == _conditions(planner)

    @pytest.mark.parametrize('conditions', [[Fact('a.b', '1'), Fact('d', 'c')], SAVED_EARLIER])
    def test_planner_made_by_code(self, conditions):
        assert [(trait, str(value)) for trait, value in _conditions(Planner(name='test', stopping_conditions=conditions))] == READ

    @pytest.mark.parametrize('wrong', ['a.b', dict(a=1), [5], [{}], [dict(value='b')], [dict(a=1, b=2)], [dict(trait='a', value='b'), dict(trait=None)]])
    def test_wrong_conditions_are_refused(self, wrong):
        for schema in (Planner.schema, Planner.load_schema):
            with pytest.raises(ma.ValidationError):
                schema.load(dict(name='test', stopping_conditions=wrong))
