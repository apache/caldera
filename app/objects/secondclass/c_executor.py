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

from app.objects.secondclass.c_parser import ParserSchema
from app.objects.secondclass.c_variation import Variation, VariationSchema


class ExecutorSchema(ma.Schema):
    """The form of an executor in requests, answers and ability files. Only the platform is required."""

    name = ma.fields.String(load_default=None)
    platform = ma.fields.String(required=True)
    command = ma.fields.String(load_default=None)
    code = ma.fields.String(load_default=None)
    language = ma.fields.String(load_default=None)
    build_target = ma.fields.String(load_default=None)
    payloads = ma.fields.List(ma.fields.String())
    uploads = ma.fields.List(ma.fields.String())
    timeout = ma.fields.Int(load_default=60)
    parsers = ma.fields.List(ma.fields.Nested(ParserSchema()))
    cleanup = ma.fields.List(ma.fields.String())
    variations = ma.fields.List(ma.fields.Nested(VariationSchema()))
    additional_info = ma.fields.Dict(keys=ma.fields.String(), values=ma.fields.String())

    @ma.post_load
    def build_executor(self, data, **kwargs):
        """Make an Executor from checked data; marshmallow calls it at the end of a load.

        :param data: the loaded fields
        :param kwargs: 'partial' from the load; if it is True, the data may lack fields and is only checked
        :return: the Executor, or None for partial data
        """
        return None if kwargs.get('partial') is True else Executor(**data)


class Executor(BaseObject):
    """One way to run an ability: the command for a platform and a program such as sh or psh, with its payloads, parsers, cleanup and timeout.

    Each entry of additional_info can also be read as an attribute.
    """

    schema = ExecutorSchema()
    display_schema = ExecutorSchema()

    RESERVED = dict(payload='#{payload}')

    HOOKS = dict()

    @classmethod
    def is_global_variable(cls, variable):
        return variable in cls.RESERVED

    @property
    def test(self):
        """Get command with app property variables replaced"""
        return self.decode_bytes(self.replace_app_props(self.encode_string(self.command)))

    def __init__(self, name, platform, command=None, code=None, language=None, build_target=None,
                 payloads=None, uploads=None, timeout=60, parsers=None, cleanup=None, variations=None,
                 additional_info=None, **kwargs):
        super().__init__()
        self.name = name
        self.platform = platform.lower()

        self.command = command
        self.code = code
        self.language = language
        self.build_target = build_target

        self.payloads = payloads if payloads else []
        self.uploads = uploads if uploads else []

        self.timeout = timeout
        self.parsers = parsers if parsers else []

        if not cleanup:
            self.cleanup = []
        elif isinstance(cleanup, str):
            self.cleanup = [cleanup]
        else:
            self.cleanup = cleanup

        self.variations = get_variations(variations)

        self.additional_info = additional_info or dict()
        self.additional_info.update(**kwargs)

    def __getattr__(self, item):
        try:
            return super().__getattribute__('additional_info')[item]
        except KeyError:
            raise AttributeError(item)

    def replace_cleanup(self, command, payload):
        return command.replace(self.RESERVED['payload'], payload)

    def __eq__(self, other):
        """Overrides the default eq implementation"""
        return isinstance(other, Executor) and self.name == other.name and self.platform == other.platform and \
            self.command == other.command and self.code == other.code and \
            self.language == other.language and self.build_target == other.build_target and \
            self.payloads == other.payloads and self.uploads == other.uploads and \
            self.timeout == other.timeout and self.parsers == other.parsers and \
            self.cleanup == other.cleanup and self.variations == other.variations and \
            self.additional_info == other.additional_info


def get_variations(data):
    variations = []
    if not data:
        return []
    for v in data:
        if isinstance(v, Variation):
            description = v.description
            command = v.command
        else:
            description = v['description']
            command = v['command']
        variations.append(Variation.load(dict(description=description, command=command)))
    return variations
