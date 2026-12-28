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

from app.objects.c_source import AdjustmentSchema
from app.utility.base_object import BaseObject


class VisibilitySchema(ma.Schema):
    """The form in which a link shows its visibility: the score, and the offset of each adjustment."""

    score = ma.fields.Integer()
    adjustments = ma.fields.List(ma.fields.Pluck(AdjustmentSchema, 'offset'))

    @ma.post_load
    def build_visibility(self, data, **_):
        return Visibility(**data)


class Visibility(BaseObject):
    """How easily a defender could notice the command of a link, from 1 to 100. It starts at 50, and the adjustments of the fact source change it."""

    MIN_SCORE = 1
    MAX_SCORE = 100

    schema = VisibilitySchema()

    @property
    def display(self):
        return self.clean(dict(score=self.score))

    @property
    def score(self):
        total_score = self._score + sum([a.offset for a in self.adjustments])
        if total_score > self.MAX_SCORE:
            return self.MAX_SCORE
        elif total_score < self.MIN_SCORE:
            return self.MIN_SCORE
        return total_score

    def __init__(self):
        super().__init__()
        self._score = 50
        self.adjustments = []

    def apply(self, adjustment):
        """Add an adjustment, whose offset counts for the score from now on.

        :param adjustment: an Adjustment of a fact source
        """
        self.adjustments.append(adjustment)
        self.mark_changed()
