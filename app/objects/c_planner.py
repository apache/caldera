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
from typing import Any

import marshmallow as ma

from app.objects.interfaces.i_object import FirstClassObjectInterface
from app.utility.base_object import BaseObject
from app.utility.depth_limit import check_depth
from app.objects.secondclass.c_fact import Fact, FactSchema


class PlannerSchema(ma.Schema):
    """A planner as JSON, as the API shows and takes it. A request cannot set its id and its module; PlannerLoadSchema reads these too."""

    class Meta:
        """Fields that a request may not set, or that nobody knows, are ignored when a planner is loaded."""

        # A dump_only field (module, planner_id) present in a request body is
        # not a load error -- it's simply not writable. This matches
        # AdversarySchema / ObjectiveSchema, which apply the same tolerance
        # to their own dump_only, server-computed fields.
        unknown = ma.EXCLUDE

    planner_id = ma.fields.String(data_key='id', dump_only=True)
    name = ma.fields.String()
    module = ma.fields.String(dump_only=True)
    params = ma.fields.Dict(validate=check_depth)
    description = ma.fields.String()
    stopping_conditions = ma.fields.List(ma.fields.Nested(FactSchema()))
    ignore_enforcement_modules = ma.fields.List(ma.fields.String())
    allow_repeatable_abilities = ma.fields.Boolean()
    supports_steps = ma.fields.Boolean(metadata=dict(
        description='The planner can run profiles that have steps with their own values.'))
    plugin = ma.fields.String(load_default=None)

    @ma.pre_load
    def fix_id(self, data, **_):
        """Rename `planner_id` in data to `id`, the name that the field has as JSON. Returns data."""
        if isinstance(data, dict) and 'planner_id' in data:
            data['id'] = data.pop('planner_id')
        return data

    @ma.post_load()
    def build_planner(self, data, **kwargs):
        return None if kwargs.get('partial') is True else Planner(**data)


class PlannerLoadSchema(PlannerSchema):
    """Rebuilds a Planner from data the server already trusts: its own on-disk
    YAML, or a dump of an existing in-memory Planner nested inside an
    Operation/Schedule. `module` picks the planning algorithm that later gets
    imported and executed, and `planner_id` identifies which on-disk file a
    planner's data belongs to, so PlannerSchema keeps both dump_only to stop
    an API client from setting them directly in a create/update request body.
    This variant restores both as ordinary, loadable fields for that trusted,
    disk-facing round trip, so the values already on disk survive being
    re-read after an update and planners keep loading normally at startup.
    """
    planner_id = ma.fields.String(data_key='id')
    module = ma.fields.String()


class Planner(FirstClassObjectInterface, BaseObject):
    """A way to choose the next steps of an operation: a Python module with the class LogicalPlanner, and the settings for it.

    The data service stores it. Its name tells it from the others.
    """

    schema = PlannerSchema()
    display_schema = PlannerSchema(exclude=['module', 'ignore_enforcement_modules'])
    load_schema = PlannerLoadSchema()

    supports_steps = False  # Class default for planners restored from a state that an older version saved.

    @property
    def unique(self):
        return self.hash(self.name)

    def __init__(self, name='', planner_id='', module='', params=None, stopping_conditions=None, description=None,
                 ignore_enforcement_modules=(), allow_repeatable_abilities=False, plugin='', supports_steps=False):
        """Create a planner: the entry that users choose for an operation, and that names the module with the logic.

        :param name: name that users see; the planner is stored under it
        :param planner_id: ID of the planner; without one it gets a random UUID
        :param module: dotted name of the Python module that has the LogicalPlanner class
        :param params: arguments for the LogicalPlanner, by name
        :param stopping_conditions: facts, or mappings of trait to value, that stop the planning once all of them are found
        :param description: text that users see
        :param ignore_enforcement_modules: names of the requirement modules that are not applied with this planner
        :param allow_repeatable_abilities: setting from the file of the planner; it is stored and shown
        :param plugin: name of the plugin that it comes from
        :param supports_steps: whether it can run profiles that have steps with their own values
        """
        super().__init__()
        self.name = name
        self.planner_id = planner_id if planner_id else str(uuid.uuid4())
        self.module = module
        self.params = params if params else {}
        self.description = description
        self.stopping_conditions = self._set_stopping_conditions(stopping_conditions)
        self.ignore_enforcement_modules = ignore_enforcement_modules
        self.allow_repeatable_abilities = allow_repeatable_abilities
        self.plugin = plugin
        self.supports_steps = supports_steps

    def store(self, ram):
        """Add this planner to the stored ones, or pass its settings on to the stored one with the same name, which keeps its id and module.

        :param ram: the stored objects of the server, as lists by kind
        :return: the stored planner
        """
        existing = self.retrieve(ram['planners'], self.unique)
        if not existing:
            ram['planners'].append(self)
            return self.retrieve(ram['planners'], self.unique)
        else:
            existing.update('stopping_conditions', self.stopping_conditions)
            existing.update('params', self.params)
            existing.update('plugin', self.plugin)
            existing.update('description', self.description)
            existing.update('ignore_enforcement_modules', self.ignore_enforcement_modules)
            existing.update('allow_repeatable_abilities', self.allow_repeatable_abilities)
            existing.update('supports_steps', self.supports_steps)
        return existing

    async def which_plugin(self):
        return self.plugin

    @classmethod
    def convert_file_data(cls, data: Any) -> Any:
        """Reads the conditions also in the forms in which earlier versions saved them: `name: value`, and null for none.
        An entry with nothing but `trait` has today's form: a condition without a value."""
        if not isinstance(data, dict) or 'stopping_conditions' not in data:
            return data
        conditions = [] if data['stopping_conditions'] is None else data['stopping_conditions']
        if isinstance(conditions, list):
            conditions = [dict(trait=next(iter(each)), value=next(iter(each.values())))
                          if isinstance(each, dict) and len(each) == 1 and 'trait' not in each else each for each in conditions]
        return dict(data, stopping_conditions=conditions)

    @staticmethod
    def _set_stopping_conditions(conditions):
        """Takes facts, as the schema gives them, and dictionaries of trait and value."""
        facts = []
        for condition in conditions or []:
            facts += [condition] if isinstance(condition, Fact) else [
                Fact.load(dict(trait=trait, value=value)) for trait, value in condition.items()]
        return facts
