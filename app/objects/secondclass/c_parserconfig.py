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


class ParserConfigSchema(ma.Schema):
    """What a parser makes of the output of a command: the traits `source` and `target` of the facts, and the `edge` between them. Loading makes a ParserConfig."""

    source = ma.fields.String(required=True)
    edge = ma.fields.String(load_default=None)
    target = ma.fields.String(load_default=None)
    custom_parser_vals = ma.fields.Dict(keys=ma.fields.String(), values=ma.fields.String())

    @ma.pre_load
    def check_edge_target(self, in_data, **_):
        """Before loading, check that a target comes with an edge.

        :param in_data: the fields as they were given
        :return: the same data
        :raises marshmallow.ValidationError: it has a target, but its edge is None
        """
        if isinstance(in_data, dict) and all(k in in_data for k in ['edge', 'target']) \
                and (in_data['edge'] is None) and (in_data['target'] is not None):
            raise ma.ValidationError('Target provided without an edge.', 'edge')
        return in_data

    @ma.post_load()
    def build_parserconfig(self, data, **kwargs):
        """After loading, make a ParserConfig of data. With partial=True in kwargs the result is None."""
        return None if kwargs.get('partial') is True else ParserConfig(**data)

    @ma.pre_dump()
    def remove_nones(self, data, **_):
        data.source = data.source or ''
        data.edge = data.edge or ''
        data.target = data.target or ''
        data.custom_parser_vals = data.custom_parser_vals or {}
        return data


class ParserConfig(BaseObject):

    schema = ParserConfigSchema()

    def __init__(self, source, edge=None, target=None, custom_parser_vals=None):
        super().__init__()
        self.source = source
        self.edge = edge
        self.target = target
        self.custom_parser_vals = custom_parser_vals
