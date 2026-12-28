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

import logging
import uuid
from types import MappingProxyType

import marshmallow as ma

from app.objects.interfaces.i_object import FirstClassObjectInterface
from app.objects.secondclass.c_goal import GoalSchema, StoredGoalSchema
from app.utility.base_object import BaseObject


class LimitsSchema(ma.Schema):
    """Limits of an operation. A limit this version does not know is refused: ignoring it would mean no limit."""

    max_steps = ma.fields.Integer(strict=True, validate=ma.validate.Range(min=1))
    max_minutes = ma.fields.Integer(strict=True, validate=ma.validate.Range(min=1))


class ObjectiveSchema(ma.Schema):
    """An objective as JSON: its goals and its limits. percentage and run_every_step are only shown. Loading gives an Objective."""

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
        """Drop `percentage` from data, because it is only shown. Returns data."""
        if isinstance(data, dict):
            data.pop('percentage', None)
        return data

    @ma.post_load
    def build_objective(self, data, **kwargs):
        return None if kwargs.get('partial') is True else Objective(**data)


class StoredObjectiveSchema(ObjectiveSchema):
    """Reads the data files. Wider than ObjectiveSchema, so that objectives saved by an earlier version still load."""

    goals = ma.fields.List(ma.fields.Nested(StoredGoalSchema))


class Objective(FirstClassObjectInterface, BaseObject):
    """What an operation is to reach, and its limits. An objective that is shared by all teams has no limits, because each
    team can change it: one that is stored with limits is blocked."""

    schema = ObjectiveSchema()
    load_schema = StoredObjectiveSchema()
    NO_SHARED_LIMITS = 'is shared by all teams and cannot have limits: save it without them, or make an objective of your own'

    # Class defaults, because objectives restored from an older version have none. Limits of None block the objective: no
    # operation starts with it or takes new steps.
    limits = MappingProxyType({})
    why_blocked = 'cannot be read'
    plugin = ''  # The plugin whose file it comes from, known from the folder of the file.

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

    def last_change(self) -> int:
        """Also that of a fact that meets a goal, because the progress of an operation shows it."""
        return max([super().last_change(), *(fact._changed_at for goal in self.goals for fact in goal.met_by)])

    def completed(self, facts=None):
        """Check every goal, so that each one shows its progress. Without goals there is nothing to complete."""
        return bool(self.goals) and all([goal.satisfied(facts) for goal in self.goals])

    def __init__(self, id='', name='', description='', goals=None, limits=None):
        """Make an objective. All arguments may be left out.

        :param id: Unique id; an empty one is replaced by a new UUID
        :param name: Name that the pages show
        :param description: What the objective is about
        :param goals: List of Goal objects that an operation is to reach
        :param limits: Limits of an operation by name, `max_steps` and `max_minutes`; empty means that there are none
        """
        super().__init__()
        self.id = id if id else str(uuid.uuid4())
        self.name = name
        self.description = description
        self.goals = goals if goals else []
        self.limits = limits if limits else {}

    def takes_limits(self, limits: dict | None) -> bool:
        """True if this objective can have these limits. One that all teams share can have none, so there it is only true for None or an empty dict."""
        return not limits or self.access != self.Access.APP

    def block(self, why: str) -> None:
        """Take the limits away and mark the objective as blocked: no operation starts with it or takes new steps.

        :param why: the reason, as the end of a sentence that starts with the name of the objective, such as 'cannot be read'
        """
        self.limits, self.why_blocked = None, why

    def store(self, ram):
        """Add this objective to the stored ones, or pass its values on to the stored one with the same id.

        One that all teams share is blocked if it has limits, and the log says so.

        :param ram: the stored objects of the server, as lists by kind
        :return: the stored objective
        """
        existing = self.retrieve(ram['objectives'], self.unique)
        if not existing:
            ram['objectives'].append(self)
            self._block_shared_limits()
            return self.retrieve(ram['objectives'], self.unique)
        existing.update('name', self.name)
        existing.update('description', self.description)
        existing.update('goals', self.goals)
        existing.update('limits', self.limits)
        existing.update('plugin', self.plugin)
        existing._block_shared_limits()
        return existing

    def _block_shared_limits(self):
        """Block this objective, with a warning in the log, if it is shared by all teams and has limits."""
        if not self.takes_limits(self.limits):
            self.block(self.NO_SHARED_LIMITS)
            logging.warning('Operations with the objective %s will not start: it %s.', self.id, self.why_blocked)
