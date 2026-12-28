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

from collections import namedtuple
import contextlib
import uuid

import marshmallow as ma

from app.objects.interfaces.i_object import FirstClassObjectInterface
from app.objects.secondclass.c_fact import FactSchema, OriginType
from app.objects.secondclass.c_rule import RuleSchema
from app.objects.secondclass.c_relationship import RelationshipSchema
from app.utility.base_object import BaseObject


class AdjustmentSchema(ma.Schema):
    """One adjustment of a fact source: the ability ability_id gets offset added to its visibility while the operation has a fact with this trait and value."""

    ability_id = ma.fields.String()
    trait = ma.fields.String()
    value = ma.fields.String()
    offset = ma.fields.Integer()

    @ma.validates_schema
    def check_all_fields(self, data, **_):
        """A request may leave out fields of a source, but not of an adjustment in it."""
        missing = [name for name in self.declared_fields if name not in data]  # all of them, also where only one is used
        if missing:
            raise ma.ValidationError({name: [self.declared_fields[name].error_messages['required']] for name in missing})

    @ma.post_load()
    def build_adjustment(self, data, **_):
        return Adjustment(**data)


Adjustment = namedtuple('Adjustment', 'ability_id trait value offset')


class SourceSchema(ma.Schema):
    """The form of a fact source in requests, answers and source files. Loading gives a Source, whose facts and relationships are marked as coming from it."""

    id = ma.fields.String()
    name = ma.fields.String()
    facts = ma.fields.List(ma.fields.Nested(FactSchema))
    rules = ma.fields.List(ma.fields.Nested(RuleSchema))
    adjustments = ma.fields.List(ma.fields.Nested(AdjustmentSchema))
    relationships = ma.fields.List(ma.fields.Nested(RelationshipSchema))
    plugin = ma.fields.String(load_default=None)

    @ma.pre_load
    def fix_adjustments(self, in_data, partial=None, **_):
        """Adjustments come as a list, as a source shows them, or as in a source file: ability id, trait, list of changes."""
        if not isinstance(in_data, dict):
            return in_data
        adjustments = in_data.get('adjustments')
        if isinstance(adjustments, dict):
            try:
                in_data['adjustments'] = [
                    dict(ability_id=ability_id, trait=trait, value=change.get('value'), offset=change.get('offset'))
                    for ability_id, traits in adjustments.items() for trait, changes in traits.items() for change in changes]
            except (AttributeError, TypeError) as e:
                raise ma.ValidationError('adjustments must be an object that has, for each ability id and trait, a list of objects '
                                         'with a value and an offset', 'adjustments', in_data) from e
        elif adjustments is None:
            in_data['adjustments'] = []
        self._fix_loaded_object_origins(in_data, partial)
        return in_data

    @ma.post_load()
    def build_source(self, data, **kwargs):
        """Make a Source from checked data; marshmallow calls it at the end of a load.

        :param data: the loaded fields
        :param kwargs: 'partial' from the load; if it is True, the data may lack fields and is only checked
        :return: the Source, which remembers the facts it was loaded with, or None for partial data
        """
        if kwargs.get('partial') is True:
            return None
        source = Source(**data)
        source.loaded_facts = [fact.dump_loadable_fields() for fact in source.facts]
        return source

    @staticmethod
    def _fix_loaded_object_origins(input_data, partial=None):
        """
        Sort through input_data's facts and relationships, and patch them to include origin and references. What is not an
        object stays as it is: its field refuses it. Facts without an id to refer to are refused, if the id is not a part that may be missing.
        :param input_data: A 'source' dictionary
        :param partial: True if input_data is a part of a source, as PUT and PATCH take it, or the names of what may be missing
        :return: input_data with updated facts/relationships (patched in place)
        """
        def get_objects(name):
            """Return the dictionaries in the list input_data[name]; an empty list if the field is missing or no list."""
            value = input_data.get(name)
            return [y for y in value if isinstance(y, dict)] if isinstance(value, (list, tuple)) else []

        ends = [y.get(end) for y in get_objects('relationships') for end in ('source', 'target')]
        facts = get_objects('facts') + [fact for fact in ends if isinstance(fact, dict)]
        if facts and 'id' not in input_data and partial is not True and 'id' not in (partial or ()):
            raise ma.ValidationError('A source with facts or relationships needs an id', 'id', input_data)
        for fact in facts:
            fact['origin_type'] = OriginType.IMPORTED.name
            if 'id' in input_data:
                fact['source'] = input_data['id']


class Source(FirstClassObjectInterface, BaseObject):
    """A fact source: the facts, relationships, rules and adjustments with which an operation starts."""

    schema = SourceSchema()
    display_schema = SourceSchema()

    # The facts as they were loaded, None if that is not known. Class default, because sources restored from an older version
    # have none.
    loaded_facts = None

    @property
    def unique(self):
        return self.hash('%s' % self.id)

    def __init__(self, name='', id='', facts=(), relationships=(), rules=(), adjustments=(), plugin=''):
        super().__init__()
        self.id = id if id else str(uuid.uuid4())
        self.name = name
        self.facts = facts
        self.rules = rules
        self.adjustments = adjustments
        self.relationships = relationships
        self.plugin = plugin

    @contextlib.contextmanager
    def taking_next_facts(self):
        """Somebody sends the facts of this source: the ones that are stored in here count, also if they are those of the file.
        If none are stored, because the change is refused or cannot be saved, the source is as it was."""
        loaded_facts, self.loaded_facts = self.loaded_facts, None
        try:
            yield
        finally:
            if self.loaded_facts is None:
                self.loaded_facts = loaded_facts

    def store(self, ram):
        """Store the source, or update the stored one. Operations change the score of its facts, so the facts stay as they are
        when the same ones are loaded again, at a restart or with another name."""
        existing = self.retrieve(ram['sources'], self.unique)
        if not existing:
            ram['sources'].append(self)
            return self.retrieve(ram['sources'], self.unique)
        existing.update('name', self.name)
        if self.loaded_facts is None or self.loaded_facts != existing.loaded_facts:
            existing.update('facts', self.facts)
            existing.loaded_facts = self.loaded_facts
        existing.update('rules', self.rules)
        existing.update('relationships', self.relationships)
        existing.update('adjustments', self.adjustments)
        existing.update('plugin', self.plugin)
        return existing
