import math

import marshmallow as ma

from app.utility.base_object import BaseObject


class GoalSchema(ma.Schema):

    target = ma.fields.String()
    value = ma.fields.String()
    count = ma.fields.Integer()
    operator = ma.fields.String()
    achieved = ma.fields.Boolean(dump_only=True)

    @ma.pre_load
    def remove_properties(self, data, **_):
        data.pop('achieved', None)
        return data

    @ma.post_load
    def build_goal(self, data, **_):
        return Goal(**data)


class Goal(BaseObject):

    schema = GoalSchema()
    MAX_GOAL_COUNT = 2**20
    NUMBER_OPERATORS = ('<', '>', '<=', '>=')

    @staticmethod
    def parse_operator(operator):
        """Get the check for an operator. It takes the value of the fact first, then the value of the goal."""
        if operator == '<':
            return lambda x, y: x < y
        if operator == '>':
            return lambda x, y: x > y
        if operator == '<=':
            return lambda x, y: x <= y
        if operator == '>=':
            return lambda x, y: x >= y
        if operator == 'in':
            return lambda x, y: y in x
        if operator == '*':
            return lambda x, y: True
        return lambda x, y: x == y

    def satisfied(self, all_facts=None):
        temp_count = 0
        for fact in (all_facts or []):
            if self.target == fact.trait and self._is_met_by(fact.value):
                temp_count += 1
        if temp_count >= self.count:
            self.achieved = True
        return self.achieved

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
        try:
            number = float(str(value))
        except ValueError:
            return None
        return number if math.isfinite(number) else None
