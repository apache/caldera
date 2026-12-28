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


class ResultSchema(ma.Schema):
    id = ma.fields.String()
    output = ma.fields.String()
    stderr = ma.fields.String()
    exit_code = ma.fields.String()
    pid = ma.fields.String()
    status = ma.fields.String()
    agent_reported_time = ma.fields.DateTime(format=BaseObject.TIME_FORMAT, load_default=None)

    @ma.post_load
    def build_result(self, data, **_):
        return Result(**data)

    @ma.post_dump()
    def prepare_dump(self, data, **_):
        if data.get('agent_reported_time', None) is None:
            data.pop('agent_reported_time', None)
        return data


class Result(BaseObject):
    """What an agent sends about one command: the id of its link, the output and errors as base64, the exit code, the status and the process id.

    The contact service reads it from a beacon and puts it into the link.
    """

    schema = ResultSchema()

    def __init__(self, id, output, stderr='', exit_code='', pid=0, status=0, agent_reported_time=None):
        super().__init__()
        self.id = id
        self.output = output
        self.stderr = stderr
        self.exit_code = exit_code
        self.pid = pid
        self.status = status
        self.agent_reported_time = agent_reported_time

    @classmethod
    def read(cls, sent: dict) -> 'Result':
        """Read a result as an agent sends it. A field counts as not sent if nobody knows it, or if it has no text and no number."""
        return cls(**{'output': '', **{name: value for name, value in sent.items()
                                       if name in cls.schema.fields and isinstance(value, (str, int, float))}})
