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

from marshmallow import fields
from marshmallow import schema


class JsonHttpErrorSchema(schema.Schema):
    """The JSON body of an error answer of the API: `error` is a short text, `details` can hold more. The JsonHttp errors are written with it."""

    error = fields.String(required=True)
    details = fields.Dict()

    @classmethod
    def make_dict(cls, error, details=None):
        """The body of an error response. Details that are not a dictionary, e.g. an exception, are shown as a message."""
        obj = {'error': error}

        if details:
            obj['details'] = details if isinstance(details, dict) else {'message': str(details)}

        return obj

    @classmethod
    def serialize(cls, error, details=None):
        mapping = cls.make_dict(error, details)
        return cls().dumps(mapping)
