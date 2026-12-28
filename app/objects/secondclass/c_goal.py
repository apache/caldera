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

import math
import unicodedata

import marshmallow as ma

from app.utility.base_object import BaseObject

# How a goal compares the value of a fact (x) with its own value (y). The examples in the manual say '=' for equal.
OPERATORS = {
    '==': lambda x, y: x == y,
    '=': lambda x, y: x == y,
    '<': lambda x, y: x < y,
    '>': lambda x, y: x > y,
    '<=': lambda x, y: x <= y,
    '>=': lambda x, y: x >= y,
    'in': lambda x, y: y in x,
    '*': lambda x, y: True,
}


def check_name(name):
    """Used for the trait of a new goal: refuse a name with a line break or another control character with marshmallow.ValidationError."""
    if any(unicodedata.category(character) in ('Cc', 'Zl', 'Zp') for character in name):
        raise ma.ValidationError('A name has one line and no control characters.')


class GoalSchema(ma.Schema):
    """The fields of a goal of an objective in requests and answers. Loading makes a Goal."""

    target = ma.fields.String(validate=check_name)
    value = ma.fields.String()
    count = ma.fields.Integer()
    operator = ma.fields.String(validate=ma.validate.OneOf(
        tuple(OPERATORS), error='Unknown operator "{input}". Use one of these, in quotes in a file: {choices}'))
    achieved = ma.fields.Boolean(dump_only=True)

    @ma.pre_load
    def remove_properties(self, data, **_):
        """Drop `achieved` from data, the raw goal, because only the server sets it. So a goal can be sent back as it was shown. Returns data."""
        if isinstance(data, dict):
            data.pop('achieved', None)
        return data

    @ma.post_load
    def build_goal(self, data, **_):
        return Goal(**data)


class StoredGoalSchema(GoalSchema):
    """Reads the goals in data files too, where a name may be of a version that took any text."""

    target = ma.fields.String()


class Goal(BaseObject):
    """A condition of an objective: at least `count` facts with the trait `target` and a value that fits `operator` and `value`."""

    schema = GoalSchema()
    MAX_GOAL_COUNT = 2**20
    NUMBER_OPERATORS = ('<', '>', '<=', '>=')

    met_by = ()  # The facts that met this goal. Class default, because restored goals may not have it.

    @staticmethod
    def parse_operator(operator):
        """Get the check for an operator. It takes the value of the fact first, then the value of the goal.

        New goals with an unknown operator are refused. A running operation that an older version saved can still have
        one: it keeps its meaning there, which is equal."""
        return OPERATORS.get(operator, OPERATORS['=='])

    def satisfied(self, all_facts=None):
        """Tell whether the goal is met, and note it with the facts that meet it. A goal that was met once stays met.

        :param all_facts: the facts to look at; without them the last answer counts
        :return: True if the goal is met
        """
        met_by = [fact for fact in (all_facts or []) if self.target == fact.trait and self._is_met_by(fact.value)]
        is_met = len(met_by) >= self.count
        # This is asked again and again, so only another result is set: to set an attribute is a change of the goal. The facts
        # are compared as objects: after a restart the known ones are equal, but only those of now get later finders
        is_other_result = is_met != self.achieved or [*map(id, met_by)] != [*map(id, self.met_by)]
        if (is_met or all_facts is not None and not self.achieved) and is_other_result:
            self.achieved, self.met_by = is_met, met_by
        return self.achieved

    @property
    def is_endless(self) -> bool:
        """True for the goal of the default objective, which is there to never be met."""
        return self.target == 'exhaustion' and self.count >= self.MAX_GOAL_COUNT

    def __init__(self, target='exhaustion', value='complete', count=None, operator='=='):
        super().__init__()
        self.target = target
        self.value = value
        self.count = count if count is not None else self.MAX_GOAL_COUNT
        self.achieved = False
        self.operator = operator

    def _is_met_by(self, fact_value):
        """Check one fact value: '> 5' is met by a value above 5. Only numbers can be above or below each other."""
        if self.operator in self.NUMBER_OPERATORS:
            fact_value, goal_value = self._to_number(fact_value), self._to_number(self.value)
            if fact_value is None or goal_value is None:
                return False
        elif fact_value is None:
            return self.operator == '*'
        else:
            fact_value, goal_value = str(fact_value), str(self.value)
        return self.parse_operator(self.operator)(fact_value, goal_value)

    @staticmethod
    def _to_number(value):
        """Read value, of any type, as a number for a comparison. None if it is not one, or if it is infinite or NaN."""
        try:
            number = float(str(value))
        except ValueError:
            return None
        return number if math.isfinite(number) else None
