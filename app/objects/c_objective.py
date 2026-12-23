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

import uuid
from types import MappingProxyType

import marshmallow as ma

from app.objects.interfaces.i_object import FirstClassObjectInterface
from app.objects.secondclass.c_goal import GoalSchema
from app.utility.base_object import BaseObject


class LimitsSchema(ma.Schema):
    """Limits of an operation. A limit this version does not know is refused: ignoring it would mean no limit."""

    max_steps = ma.fields.Integer(strict=True, validate=ma.validate.Range(min=1))
    max_minutes = ma.fields.Integer(strict=True, validate=ma.validate.Range(min=1))


class ObjectiveSchema(ma.Schema):

    class Meta:
        unknown = ma.EXCLUDE

    id = ma.fields.String()
    name = ma.fields.String()
    description = ma.fields.String()
    goals = ma.fields.List(ma.fields.Nested(GoalSchema))
    limits = ma.fields.Nested(LimitsSchema)
    percentage = ma.fields.Float(dump_only=True)
    run_every_step = ma.fields.Boolean(dump_only=True)

    @ma.pre_load
    def remove_properties(self, data, **_):
        data.pop('percentage', None)
        return data

    @ma.post_load
    def build_objective(self, data, **kwargs):
        return None if kwargs.get('partial') is True else Objective(**data)


class Objective(FirstClassObjectInterface, BaseObject):

    schema = ObjectiveSchema()

    # Class default, because objectives restored from an older version have none. None: the limits cannot be read.
    limits = MappingProxyType({})

    @property
    def unique(self):
        return self.hash('%s' % self.id)

    @property
    def percentage(self):
        if len(self.goals) > 0:
            return 100 * (len([g for g in self.goals if g.satisfied() is True])/len(self.goals))
        return 0

    @property
    def run_every_step(self) -> bool:
        """True if the goals never end the operation: it ends when the planner has no more steps, or at a limit."""
        return all(goal.is_endless for goal in self.goals)

    def completed(self, facts=None):
        """Check every goal, so that each one shows its progress. Without goals there is nothing to complete."""
        return bool(self.goals) and all([goal.satisfied(facts) for goal in self.goals])

    def __init__(self, id='', name='', description='', goals=None, limits=None):
        super().__init__()
        self.id = id if id else str(uuid.uuid4())
        self.name = name
        self.description = description
        self.goals = goals if goals else []
        self.limits = limits if limits else {}

    def store(self, ram):
        existing = self.retrieve(ram['objectives'], self.unique)
        if not existing:
            ram['objectives'].append(self)
            return self.retrieve(ram['objectives'], self.unique)
        existing.update('name', self.name)
        existing.update('description', self.description)
        existing.update('goals', self.goals)
        existing.update('limits', self.limits)
        return existing
