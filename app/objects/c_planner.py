import uuid

import marshmallow as ma

from app.objects.interfaces.i_object import FirstClassObjectInterface
from app.utility.base_object import BaseObject
from app.objects.secondclass.c_fact import Fact, FactSchema


class PlannerSchema(ma.Schema):
    planner_id = ma.fields.String(data_key='id')
    name = ma.fields.String()
    module = ma.fields.String()
    params = ma.fields.Dict()
    description = ma.fields.String()
    stopping_conditions = ma.fields.List(ma.fields.Nested(FactSchema()))
    ignore_enforcement_modules = ma.fields.List(ma.fields.String())
    allow_repeatable_abilities = ma.fields.Boolean()
    supports_steps = ma.fields.Boolean(metadata=dict(
        description='The planner can run profiles that have steps with their own values.'))
    plugin = ma.fields.String(load_default=None)

    @ma.pre_load
    def fix_id(self, data, **_):
        if 'planner_id' in data:
            data['id'] = data.pop('planner_id')
        return data

    @ma.post_load()
    def build_planner(self, data, **kwargs):
        return None if kwargs.get('partial') is True else Planner(**data)


class Planner(FirstClassObjectInterface, BaseObject):

    schema = PlannerSchema()
    display_schema = PlannerSchema(exclude=['module', 'ignore_enforcement_modules'])

    supports_steps = False  # Class default for planners restored from a state that an older version saved.

    @property
    def unique(self):
        return self.hash(self.name)

    def __init__(self, name='', planner_id='', module='', params=None, stopping_conditions=None, description=None,
                 ignore_enforcement_modules=(), allow_repeatable_abilities=False, plugin='', supports_steps=False):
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
        existing = self.retrieve(ram['planners'], self.unique)
        if not existing:
            ram['planners'].append(self)
            return self.retrieve(ram['planners'], self.unique)
        else:
            existing.update('stopping_conditions', self.stopping_conditions)
            existing.update('params', self.params)
            existing.update('plugin', self.plugin)
            existing.update('description', self.description)
            existing.update('allow_repeatable_abilities', self.allow_repeatable_abilities)
            existing.update('supports_steps', self.supports_steps)
        return existing

    async def which_plugin(self):
        return self.plugin

    @staticmethod
    def _set_stopping_conditions(conditions):
        if conditions:
            return [Fact.load(dict(trait=trait, value=value)) for sc in conditions for trait, value in sc.items()]
        return []
