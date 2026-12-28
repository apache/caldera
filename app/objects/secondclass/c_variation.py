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


class VariationSchema(ma.Schema):
    """A variation of a command as JSON: a description and the command, both required. Loading gives a Variation."""

    description = ma.fields.String(required=True)
    command = ma.fields.String(required=True)

    @ma.post_load
    def build_variation(self, data, **kwargs):
        """Make a Variation from the checked data. None if kwargs say that only a part of the fields was loaded."""
        return None if kwargs.get('partial') is True else Variation(**data)


class Variation(BaseObject):
    """Another form of the command of an executor, with a description. An Executor has a list of them."""

    schema = VariationSchema()

    @property
    def command(self):
        """The command as it was given: this is what the schema shows and what is saved."""
        return self.decode_bytes(self._command, strip_newlines=False)

    @property
    def raw_command(self):
        return self.decode_bytes(self._command)

    def __init__(self, description, command):
        super().__init__()
        self.description = description
        self._command = self.encode_string(command)
