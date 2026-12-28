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
from marshmallow import fields


class ConfigUpdateSchema(ma.Schema):
    prop = fields.String(required=True)
    value = fields.String(required=True)


class AgentConfigUpdateSchema(ma.Schema):
    """The settings for agents that a request can change: times in seconds, names, and lists of ability ids. `deployments` is only shown."""

    sleep_min = fields.Integer()
    sleep_max = fields.Integer()
    watchdog = fields.Integer()
    untrusted_timer = fields.Integer()
    implant_name = fields.String()
    architecture = fields.String()
    bootstrap_abilities = fields.List(fields.String)
    deadman_abilities = fields.List(fields.String)
    deployments = fields.List(fields.String, dump_only=True)
