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


class ExfilFilesQuerySchema(schema.Schema):
    """The query of the list of files that agents have sent: `operation_id` limits it to the agents of one operation."""

    operation_id = fields.String(required=False, load_default=None, metadata={
        'description': 'The id of an operation: only the files of its agents are listed.'})


class ExfilFileRequestSchema(schema.Schema):
    """The part of the address that names the file to download, as one of the files that agents have sent."""

    name = fields.String(required=True, metadata={
        'description': 'The names that the list has on the way to the file, with a `/` between them, as in `host-paw/operation/file.txt` '
                       'or `paw/file.txt`.'})
