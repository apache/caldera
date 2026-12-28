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

from marshmallow import fields, schema


class PayloadQuerySchema(schema.Schema):
    """The query of GET /api/v2/payloads: whether to sort, to leave out plugins and to show paths, and a text that the names must have in them."""

    sort = fields.Boolean(required=False, load_default=False)
    exclude_plugins = fields.Boolean(required=False, load_default=False)
    add_path = fields.Boolean(required=False, load_default=False)
    name = fields.String(required=False, load_default=None, allow_none=True)


class PayloadSchema(schema.Schema):
    payloads = fields.List(fields.String())


class PayloadCreateRequestSchema(schema.Schema):
    file = fields.Raw(required=True, metadata={'type': 'file'})


class PayloadDeleteRequestSchema(schema.Schema):
    name = fields.String(required=True)
