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
from app.utility.depth_limit import check_depth


class RequirementSchema(ma.Schema):
    """The form of a requirement of an ability: the module that decides whether a command may run, and what it compares (relationship_match)."""

    module = ma.fields.String(required=True)
    relationship_match = ma.fields.List(ma.fields.Dict(validate=check_depth), required=True)

    @ma.post_load()
    def build_requirement(self, data, **kwargs):
        """Make a Requirement from checked data; marshmallow calls it at the end of a load.

        :param data: the loaded fields
        :param kwargs: 'partial' from the load; if it is True, the data may lack fields and is only checked
        :return: the Requirement, or None for partial data
        """
        return None if kwargs.get('partial') is True else Requirement(**data)


class Requirement(BaseObject):

    schema = RequirementSchema()

    @property
    def unique(self):
        return self.module

    def __init__(self, module, relationship_match):
        super().__init__()
        self.module = module
        self.relationship_match = relationship_match
