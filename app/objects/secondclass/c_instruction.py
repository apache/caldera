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


class InstructionSchema(ma.Schema):
    id = ma.fields.String()
    sleep = ma.fields.Int()
    command = ma.fields.String()
    executor = ma.fields.String()
    timeout = ma.fields.Int()
    payloads = ma.fields.List(ma.fields.String())
    deadman = ma.fields.Boolean()
    uploads = ma.fields.List(ma.fields.Dict(keys=ma.fields.String(), values=ma.fields.String()))
    delete_payload = ma.fields.Bool(load_default=None)

    @ma.post_load
    def build_instruction(self, data, **_):
        return Instruction(**data)


class Instruction(BaseObject):

    schema = InstructionSchema()

    @property
    def display(self):
        return self.clean(dict(id=self.id, sleep=self.sleep, command=self.command, executor=self.executor,
                               timeout=self.timeout, payloads=self.payloads, uploads=self.uploads, deadman=self.deadman,
                               delete_payload=self.delete_payload))

    def __init__(self, id, command, executor, payloads=None, uploads=None, sleep=0, timeout=60, deadman=False, delete_payload=True):
        super().__init__()
        self.id = id
        self.sleep = sleep
        self.command = command
        self.executor = executor
        self.timeout = timeout
        self.payloads = payloads if payloads else []
        self.uploads = uploads if uploads else []
        self.deadman = deadman
        self.delete_payload = delete_payload
