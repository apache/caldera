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

from app.utility.base_object import BaseObject
from app.utility.rule_set import RuleAction


class RuleSchema(ma.Schema):
    """The form of a rule of a fact source: ALLOW or DENY the facts of a trait whose value fits match, a pattern, an address or a network."""

    action = ma.fields.Enum(RuleAction, required=True)
    trait = ma.fields.String(required=True)
    match = ma.fields.String()

    @ma.post_load
    def build_rule(self, data, **kwargs):
        """Make a Rule from checked data; marshmallow calls it at the end of a load.

        :param data: the loaded fields
        :param kwargs: 'partial' from the load; if it is True, the data may lack fields and is only checked
        :return: the Rule, or None for partial data
        """
        return None if kwargs.get('partial') is True else Rule(**data)


class Rule(BaseObject):

    schema = RuleSchema()

    def __init__(self, action, trait, match='.*'):
        super().__init__()
        self.action = action
        self.trait = trait
        self.match = match
