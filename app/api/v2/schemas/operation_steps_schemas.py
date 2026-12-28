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

from app.objects.c_agent import AgentSchema
from app.objects.c_operation import HostSchema
from app.objects.secondclass.c_fact import FactSchema
from app.objects.secondclass.c_link import DecisionSchema, DetectionSchema
from app.utility.base_object import BaseObject


class OperationHostsSchema(ma.Schema):
    """The answer of GET /api/v2/operations/{id}/hosts: the agents and the hosts of one operation."""

    agents = ma.fields.Dict(keys=ma.fields.String(), values=ma.fields.Nested(AgentSchema(exclude=['links'])), metadata=dict(
        description='The agents of the links by their paw.'))
    hosts = ma.fields.Dict(keys=ma.fields.String(), values=ma.fields.Nested(HostSchema()), metadata=dict(
        description='The hosts of the links by their name.'))


class AttackSchema(ma.Schema):
    """The ATT&CK tactic and technique of an ability, in the steps of an operation."""

    tactic = ma.fields.String(allow_none=True)
    technique_id = ma.fields.String(allow_none=True)
    technique_name = ma.fields.String(allow_none=True)


class DetectionCountsSchema(ma.Schema):
    """How many of the commands that ran are marked as detected, as not detected, or not at all, in one step or in a whole operation."""

    detected = ma.fields.Integer()
    not_detected = ma.fields.Integer()
    unknown = ma.fields.Integer(metadata=dict(description='Commands that nobody has marked, or marked as unknown.'))


class StepsSummarySchema(DetectionCountsSchema):
    """The numbers for a whole operation at the top of its steps: steps, commands that ran, steps without a command, and marks of the defenders."""

    steps = ma.fields.Integer()
    commands_run = ma.fields.Integer(metadata=dict(description='Commands that an agent has taken, `other_runs` included.'))
    steps_skipped = ma.fields.Integer(metadata=dict(description='Steps of which no agent has taken a command.'))


class RunResultSchema(ma.Schema):
    """How a command ended: a word for its state, the status of the link, the exit code, and the reason if it failed or was skipped."""

    state = ma.fields.String(validate=ma.validate.OneOf([
        'waiting', 'queued', 'running', 'worked', 'failed', 'timed_out', 'no_answer', 'agent_lost', 'skipped', 'discarded',
        'too_visible']))
    status = ma.fields.Integer()
    exit_code = ma.fields.String(allow_none=True)
    reason = ma.fields.String(allow_none=True, validate=ma.validate.OneOf([
        'exit_code', 'timeout', 'parser', 'agent_lost', 'stopped_early', 'outside_limits']))


class RunTimesSchema(ma.Schema):
    """When a command was planned, collected by the agent, started on the host and finished. A time that has not come yet is null."""

    planned = ma.fields.DateTime(format=BaseObject.TIME_FORMAT)
    collected = ma.fields.DateTime(format=BaseObject.TIME_FORMAT, allow_none=True)
    started_on_host = ma.fields.DateTime(format=BaseObject.TIME_FORMAT, allow_none=True)
    finished = ma.fields.DateTime(format=BaseObject.TIME_FORMAT, allow_none=True)


class FoundValueSchema(ma.Schema):
    """A fact that a command found, by the name of its trait and its value. UsedValueSchema extends it."""

    name = ma.fields.String()
    value = ma.fields.Raw(allow_none=True)


UsedValueSchema = FoundValueSchema.from_dict({
    'from': ma.fields.String(allow_none=True, validate=ma.validate.OneOf(['profile', 'step', 'start', 'imported', 'user']), metadata=dict(
        description='`profile`: set in this step. `step`: found by the command `link_id`. `start`: given with the fact source. '
                    '`imported`: came into the fact source later. Null if it is not recorded.')),
    'step_id': ma.fields.String(allow_none=True),
    'link_id': ma.fields.String(allow_none=True),
}, name='UsedValueSchema')


class RunCleanupSchema(ma.Schema):
    """How far the cleanup of a command got, and the links that did it."""

    state = ma.fields.String(validate=ma.validate.OneOf([
        'not_needed', 'not_tried', 'waiting', 'done_not_checked', 'failed', 'not_known']))
    link_ids = ma.fields.List(ma.fields.String())


class StepRunSchema(ma.Schema):
    """One command of a step on one agent: how it ended and when, the values it used, the facts it found, its cleanup, and whether defenders saw it."""

    link_id = ma.fields.String()
    paw = ma.fields.String()
    host = ma.fields.String(allow_none=True)
    result = ma.fields.Nested(RunResultSchema)
    times = ma.fields.Nested(RunTimesSchema)
    decision = ma.fields.Nested(DecisionSchema, allow_none=True)
    values = ma.fields.List(ma.fields.Nested(UsedValueSchema))
    found = ma.fields.List(ma.fields.Nested(FoundValueSchema))
    cleanup = ma.fields.Nested(RunCleanupSchema)
    detection = ma.fields.Nested(DetectionSchema, allow_none=True)
    detection_history = ma.fields.List(ma.fields.Nested(DetectionSchema), metadata=dict(description='Earlier marks, newest first.'))


class OtherRunSchema(StepRunSchema):
    """A command that stands in no step of the profile, for example one that a user added. It names its ability itself, and `note` says why it is here."""

    name = ma.fields.String()
    ability_id = ma.fields.String()
    attack = ma.fields.Nested(AttackSchema)
    note = ma.fields.String(metadata=dict(description='Why the command stands in no step.'))


class StepWithoutRunSchema(ma.Schema):
    """An agent that got no command from a step, and the reason as a code and as a text."""

    paw = ma.fields.String()
    host = ma.fields.String(allow_none=True)
    code = ma.fields.String(allow_none=True, validate=ma.validate.OneOf([
        'ability_not_found', 'agent_lost', 'wrong_platform', 'no_rights', 'no_command', 'value_missing', 'value_blocked',
        'condition_not_met', 'already_done', 'stopped_early', 'outside_limits', 'not_yet']))
    text = ma.fields.String()
    recorded = ma.fields.Boolean(metadata=dict(description='False if the server did not record the reason and works it out now.'))
    first_at = ma.fields.DateTime(format=BaseObject.TIME_FORMAT, allow_none=True)
    last_at = ma.fields.DateTime(format=BaseObject.TIME_FORMAT, allow_none=True)


class OperationStepSchema(ma.Schema):
    """A step of the profile as it was when the operation started, with its commands on each agent and the agents that got none."""

    step_id = ma.fields.String(allow_none=True, metadata=dict(description='Null for a step that is a plain ability id.'))
    position = ma.fields.Integer(metadata=dict(description='Place in the profile, from 1.'))
    group = ma.fields.String(allow_none=True)
    ability_id = ma.fields.String()
    name = ma.fields.String(allow_none=True)
    attack = ma.fields.Nested(AttackSchema)
    values = ma.fields.Dict(keys=ma.fields.String(), values=ma.fields.List(ma.fields.Dict()), metadata=dict(
        description='The values that the profile gives this step: platform to a list of `trait` and `value`.'))
    step_known = ma.fields.String(validate=ma.validate.OneOf(['recorded', 'derived', 'ambiguous']), metadata=dict(
        description='How the commands were matched. `derived` and `ambiguous` are for operations of an older version. The '
                    'commands of an `ambiguous` step are in `other_runs`.'))
    detection_counts = ma.fields.Nested(DetectionCountsSchema)
    runs = ma.fields.List(ma.fields.Nested(StepRunSchema))
    not_run = ma.fields.List(ma.fields.Nested(StepWithoutRunSchema))


class SteppedOperationSchema(ma.Schema):
    """The operation that the steps belong to: id, name, state, start and finish."""

    id = ma.fields.String()
    name = ma.fields.String()
    state = ma.fields.String()
    start = ma.fields.DateTime(format=BaseObject.TIME_FORMAT, allow_none=True)
    finish = ma.fields.DateTime(format=BaseObject.TIME_FORMAT, allow_none=True)


class GoalProgressSchema(ma.Schema):
    """A goal of the objective: whether it is achieved, and the facts that met it."""

    target = ma.fields.String()
    achieved = ma.fields.Boolean()
    facts = ma.fields.List(ma.fields.Nested(FactSchema(only=['trait', 'value', 'source', 'links', 'collected_by'])))


class ProgressSchema(ma.Schema):
    """How many steps and minutes of the limits an operation has used, and how far each goal is."""

    steps_used = ma.fields.Integer()
    minutes_used = ma.fields.Integer()
    goals = ma.fields.List(ma.fields.Nested(GoalProgressSchema), metadata=dict(description='In the order of the objective.'))


class OperationStepsSchema(ma.Schema):
    """The answer of GET /api/v2/operations/{id}/steps: an operation with its objective, the results of each step, and the commands that belong to no step."""

    operation = ma.fields.Nested(SteppedOperationSchema)
    objective = ma.fields.Dict(allow_none=True, metadata=dict(
        description='The objective as in the operation, with its `limits`. Each goal also has `found`, the number of facts that '
                    'meet it.'))
    progress = ma.fields.Nested(ProgressSchema, metadata=dict(
        description='As in the operation: how much of the limits is used, and the facts that met each goal.'))
    stopped_because = ma.fields.String(metadata=dict(
        description='As in the operation: the limit or the error that ended it. Empty if there was none.'))
    summary = ma.fields.Nested(StepsSummarySchema)
    steps = ma.fields.List(ma.fields.Nested(OperationStepSchema))
    other_runs = ma.fields.List(ma.fields.Nested(OtherRunSchema))
