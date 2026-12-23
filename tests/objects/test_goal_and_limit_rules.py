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

"""Rules for every operator of a goal, and for every field of a command at a limit.

The operators, limits and fields come from the code, so a new one is tested without a change here.
"""

from datetime import datetime, timedelta, timezone
from unittest import mock

import marshmallow as ma
import pytest

from app.objects.c_ability import Ability
from app.objects.c_objective import LimitsSchema, Objective
from app.objects.c_operation import Operation
from app.objects.secondclass.c_executor import Executor
from app.objects.secondclass.c_fact import Fact
from app.objects.secondclass.c_goal import OPERATORS, Goal, GoalSchema
from app.objects.secondclass.c_link import Link, LinkSchema

# One of each kind that a parser, a file or the API can give a fact or a goal.
VALUES = (None, True, 0, 5, -1.5, '', ' ', '5', '5.0', '1e999', 'nan', 'complete', 'Straße\n', '[a(*', '9' * 5000, 9 ** 999, ['a'], {'a': 1})
# Only the clean-up of a step goes on past a limit: this field says that a command is one.
ALLOWED_PAST_A_LIMIT = {'cleanup'}


@pytest.mark.parametrize('operator', OPERATORS)
class TestEveryOperator:

    def test_it_gives_an_answer_for_every_value(self, operator):
        for value in VALUES:
            for fact_value in VALUES:
                goal = Goal(target='a', value=value, count=1, operator=operator)
                assert goal.satisfied([Fact('a', fact_value)]) in (True, False), (fact_value, value)
                assert len(goal.met_by) == int(goal.achieved)

    def test_it_is_met_by_some_facts_only(self, operator):
        """An operator without a meaning would be met by every fact or by none; '*' says that any will do."""
        met = [Goal(target='a', value='5', count=1, operator=operator).satisfied([Fact('a', value)]) for value in ('4', '5', '15')]
        assert any(met) and (operator == '*' or not all(met))
        assert not Goal(target='a', value='5', count=1, operator=operator).satisfied([Fact('b', '5')])

    def test_a_goal_can_have_it(self, operator):
        goal = GoalSchema().load(dict(target='a', value='5', count=1, operator=operator))
        assert GoalSchema().dump(goal)['operator'] == operator


def changed_values(link):
    """For each field of a command, values that it can have beside the one that a new command has."""
    for name, field in LinkSchema().fields.items():
        if isinstance(field, ma.fields.Boolean):
            values = [True, False]
        elif isinstance(field, ma.fields.Integer):
            values = [*link.states.values()] if name == 'status' else [1, -1, 99]
        elif isinstance(field, ma.fields.DateTime):
            values = [datetime.now(timezone.utc)]
        elif isinstance(field, ma.fields.String):
            values = ['own']
        else:
            values = [mock.MagicMock()]
        yield name, values


class TestEveryFieldOfACommand:

    @pytest.fixture
    def operation(self):
        return Operation(name='test')

    @staticmethod
    def make_link():
        executor = Executor('sh', 'linux', command='run')
        return Link(command='cnVu', paw='paw', ability=Ability(ability_id='step', executors=[executor]), executor=executor)

    @pytest.mark.parametrize('limit', LimitsSchema().fields)
    async def test_no_field_gets_a_command_past_a_limit(self, operation, fire_event_mock, limit):
        operation.objective = Objective(name='test', goals=[Goal()], limits={limit: 1})
        assert operation.allows_link(self.make_link()) and not operation.get_refusal(self.make_link())
        operation.start = datetime.now(timezone.utc) - timedelta(minutes=2)
        used = self.make_link()
        used.collect = used.finish = operation.start
        operation.chain.append(used)
        tried = set()
        for name, values in changed_values(self.make_link()):
            for value in values:
                link = self.make_link()
                try:
                    setattr(link, name, value)
                except AttributeError:
                    continue  # Worked out from other fields.
                tried.add(name)
                assert operation.get_refusal(link), (name, value)
                allowed = operation.allows_link(link)
                assert allowed == (name in ALLOWED_PAST_A_LIMIT), (name, value)
                assert allowed or link.refused and link.status == link.states['DISCARD'], (name, value)
        assert len(tried) >= 25 and ALLOWED_PAST_A_LIMIT <= tried
