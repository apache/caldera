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

from app.objects.secondclass.c_parserconfig import ParserConfig, ParserConfigSchema
from app.utility.base_object import BaseObject


class ParserSchema(ma.Schema):
    """A parser of an executor as JSON: the module that reads the output, and what it makes of it. Loading gives a Parser."""

    module = ma.fields.String(required=True)
    parserconfigs = ma.fields.List(ma.fields.Nested(ParserConfigSchema()), required=True)

    @ma.post_load()
    def build_parser(self, data, **kwargs):
        """Make a Parser from the checked data. None if kwargs say that only a part of the fields was loaded."""
        return None if kwargs.get('partial') is True else Parser(**data)

    @ma.post_dump()
    def prepare_parser(self, data, **_):
        for pc, index in enumerate(data['parserconfigs']):
            if isinstance(pc, ParserConfig):
                data['parserconfigs'][index] = pc.display
        return data


class Parser(BaseObject):

    schema = ParserSchema()

    @property
    def unique(self):
        return self.module

    def __init__(self, module, parserconfigs):
        super().__init__()
        self.module = module
        self.parserconfigs = parserconfigs
