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

from datetime import datetime, timezone
from enum import Enum

import marshmallow as ma

from app.utility.base_object import BaseObject

escape_ref = {
    'sh': {
        'special': ['\\', ' ', '$', '#', '^', '&', '*', '|', '`', '>',
                    '<', '"', '\'', '[', ']', '{', '}', '?', '~', '%'],
        'escape_prefix': '\\'
    },
    'psh': {
        'special': ['`', '^', '(', ')', '[', ']', '|', '+', '%',
                    '?', '$', '#', '&', '@', '>', '<', '\'', '"', ' '],
        'escape_prefix': '`'
    },
    'cmd': {
        'special': ['^', '&', '<', '>', '|', ' ', '?', '\'', '"'],
        'escape_prefix': '^'
    }
}


class OriginType(Enum):
    DOMAIN = 0
    SEEDED = 1
    LEARNED = 2
    IMPORTED = 3
    USER = 4


WILDCARD_STRING = '[USER INPUT THIS UNBOUNDED FACT/RELATIONSHIP]'


class OriginTypeField(ma.fields.Enum):
    """The name of an origin type. An empty text is what a fact without an origin type shows."""

    def __init__(self, **kwargs):
        super().__init__(OriginType, allow_none=True, **kwargs)

    def _deserialize(self, value, attr, data, **kwargs):
        return None if value == '' else super()._deserialize(value, attr, data, **kwargs)


class FactSchema(ma.Schema):

    class Meta:
        unknown = ma.EXCLUDE

    unique = ma.fields.String(dump_only=True)
    trait = ma.fields.String(required=True)
    name = ma.fields.String(dump_only=True)
    value = ma.fields.Function(lambda x: x.value, deserialize=lambda x: str(x), allow_none=True)
    created = ma.fields.DateTime(format=BaseObject.TIME_FORMAT, dump_only=True)
    score = ma.fields.Integer()
    source = ma.fields.String(allow_none=True)
    origin_type = OriginTypeField()
    links = ma.fields.List(ma.fields.String())
    relationships = ma.fields.List(ma.fields.String())
    limit_count = ma.fields.Integer()
    collected_by = ma.fields.List(ma.fields.String())
    technique_id = ma.fields.String(allow_none=True)

    @ma.post_load()
    def build_fact(self, data, **kwargs):
        return None if kwargs.get('partial') is True else Fact(**data)


class FactUpdateRequestSchema(ma.Schema):
    criteria = ma.fields.Nested(FactSchema(partial=True), required=True)
    updates = ma.fields.Nested(FactSchema(partial=True), required=True)


class Fact(BaseObject):

    schema = FactSchema()
    load_schema = FactSchema(exclude=['unique'])
    SET_BY_USERS = ('score', 'limit_count', 'technique_id')  # what a fact source says about a fact, beside its trait and value

    @property
    def unique(self):
        return self.hash('%s%s' % (self.trait, self.value))

    @property
    def name(self):
        return self._trait

    @name.setter
    def name(self, value):
        # Keep both values in sync if changed. (backwards compatibility)
        self._trait = value

    @property
    def trait(self):
        return self._trait

    @trait.setter
    def trait(self, value):
        # Keep both values in sync if changed. (backwards compatibility)
        self._trait = value

    def escaped(self, executor):
        if executor not in escape_ref:
            return self.value
        escaped_value = str(self.value)
        for char in escape_ref[executor]['special']:
            escaped_value = escaped_value.replace(char, (escape_ref[executor]['escape_prefix'] + char))
        return escaped_value

    def __eq__(self, other):
        if isinstance(other, Fact):
            return self.unique == other.unique and self.source == other.source
        return False

    def __init__(self, trait, value=None, score=1, source=None, origin_type=None, links=None,
                 relationships=None, limit_count=-1, collected_by=None, technique_id=None):
        super().__init__()
        self.trait = trait
        self.value = value
        self.created = datetime.now(timezone.utc)
        self.score = score
        self.source = source
        self.origin_type = origin_type
        self.links = links or []
        self.relationships = relationships or []
        self.limit_count = limit_count
        self.collected_by = collected_by or []
        self.technique_id = technique_id
