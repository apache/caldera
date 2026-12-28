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

from app.objects.c_adversary import AdversarySchema
from app.objects.c_agent import AgentSchema
from app.objects.c_operation import OperationSchema
from app.objects.c_source import SourceSchema
from app.objects.secondclass.c_link import LinkSchema

KINDS = ('operations', 'agents')

# What an answer leaves out of an object, because it sends these parts by themselves
OPERATION_PARTS = ('chain', 'host_group')
AGENT_PARTS = ('links',)


class ChangesRequestSchema(ma.Schema):
    """The body of a request to `/api/v2/changes`: from when on, for which kinds of objects, and which operation the caller has open."""

    since = ma.fields.String(load_default=None, allow_none=True, validate=ma.validate.Length(max=200), metadata=dict(
        description='The `cursor` of the last answer. Without it the answer is only a new one, to ask with after everything was loaded.'))
    kinds = ma.fields.List(ma.fields.String(validate=ma.validate.OneOf(KINDS)), load_default=list(KINDS),
                           validate=ma.validate.Length(min=1, max=len(KINDS)), metadata=dict(description='What to tell the changes of.'))
    operation = ma.fields.String(load_default=None, allow_none=True, metadata=dict(
        description='The id of an operation, to get the changes of its links and agents too.'))


class ChangedOperationSchema(OperationSchema):
    """An operation in the answer of `/api/v2/changes`. It is shorter than elsewhere, because pages ask for it again and again."""

    class Meta:
        """Leaves out the parts in OPERATION_PARTS, which the answer has as lists of their own."""

        exclude = OPERATION_PARTS

    # These can be long and seldom change. An answer has all of the profile and the fact source once, apart: see ChangesSchema.
    progress = ma.fields.Function(lambda operation: operation.usage, metadata=dict(
        description='As in the operation. The `goals`, with the facts that meet them, are there only for the named operation, and only if '
                    'they have changed. That another step has found such a fact too is no change.'))
    adversary = ma.fields.Nested(AdversarySchema(only=['adversary_id', 'name']), dump_only=True)
    source = ma.fields.Nested(SourceSchema(only=['id', 'name']), dump_only=True)
    changed_at = ma.fields.Integer(dump_only=True, metadata=dict(
        description='Higher after each change of the operation, also one that only `/operations/{id}/steps` shows, such as the reason why '
                    'a step has no command.'))
    links_total = ma.fields.Integer(dump_only=True, metadata=dict(description='The number of links that the operation has now.'))


class ChangedAgentSchema(AgentSchema):
    """An agent in the answer of `/api/v2/changes`, without its links."""

    class Meta:
        """Leaves out the parts in AGENT_PARTS."""

        exclude = AGENT_PARTS


class ChangedIdsSchema(ma.Schema):
    """The ids of all objects of the wanted kinds that the caller can see now, and of the agents in the named operation.

    A page finds out with them what is new to it and what is gone.
    """

    operations = ma.fields.List(ma.fields.String())
    agents = ma.fields.List(ma.fields.String(), metadata=dict(description='The paws of the agents that the caller may see.'))
    host_group = ma.fields.List(ma.fields.String(), metadata=dict(description='The paws of the agents of the named operation.'))


class ChangesSchema(ma.Schema):
    """The answer of `/api/v2/changes`: the objects that have changed since the last answer, and the `cursor` to ask with next."""

    access = ma.fields.List(ma.fields.String(), metadata=dict(
        description='The kinds of access that the caller has now. When they are not the same as before, for example because somebody else has '
                    'logged in, a page starts anew.'))
    cursor = ma.fields.String(metadata=dict(description='To send as `since` with the next request.'))
    reset = ma.fields.Boolean(metadata=dict(
        description='True if `since` was missing or is of an earlier start of the server: load everything again, then go on with `cursor`.'))
    more = ma.fields.Boolean(metadata=dict(description='True if there are more changes than one answer holds: ask again at once.'))
    pause = ma.fields.Integer(metadata=dict(description='Seconds to wait before the next request, because too many callers wait here.'))
    operations = ma.fields.List(ma.fields.Nested(ChangedOperationSchema), metadata=dict(
        description='The operations that have changed, and always the named one. The `progress` of another one is as of its last change: a '
                    'result of a link is no change of the operation.'))
    links = ma.fields.List(ma.fields.Nested(LinkSchema), metadata=dict(description='The links of the named operation that have changed.'))
    host_group = ma.fields.List(ma.fields.Nested(ChangedAgentSchema), metadata=dict(
        description='The agents of the named operation that have changed.'))
    adversaries = ma.fields.List(ma.fields.Nested(AdversarySchema), metadata=dict(
        description='The profile of the named operation, if it has changed. The operation itself only tells which one it has: a caller '
                    'that knows another one loads the operation again.'))
    sources = ma.fields.List(ma.fields.Nested(SourceSchema), metadata=dict(
        description='The same for its fact source. That another step has changed the score of a fact is no change.'))
    agents = ma.fields.List(ma.fields.Nested(ChangedAgentSchema), metadata=dict(
        description='The agents that have changed, of those that the caller may see.'))
    ids = ma.fields.Nested(ChangedIdsSchema, metadata=dict(
        description='Everything that is there now, if that is not the same as at `since`, if `since` is the first one that the caller has got, '
                    'or if the named operation is not among it. '
                    'When `more` is false and the caller does not know one of these, or has not as many links as `links_total`, it '
                    'loads everything again.'))
