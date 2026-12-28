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

import logging
import uuid
from base64 import b64decode
from datetime import datetime, timezone
from importlib import import_module
from types import MappingProxyType

import marshmallow as ma

from app.objects.c_ability import Ability, AbilitySchema
from app.objects.secondclass.c_executor import Executor, ExecutorSchema
from app.objects.secondclass.c_fact import Fact, FactSchema, OriginType
from app.objects.secondclass.c_relationship import RelationshipSchema
from app.objects.secondclass.c_visibility import Visibility, VisibilitySchema
from app.utility.background_task import run_in_background
from app.utility.base_object import BaseObject, ChangeClock
from app.utility.base_parser import PARSER_SIGNALS_FAILURE
from app.utility.base_service import BaseService


NO_STATUS_SET = object()


class DecisionSchema(ma.Schema):
    """Who approved or discarded a link, and when, as JSON. A link shows it, and so do the steps of an operation."""

    state = ma.fields.String(validate=ma.validate.OneOf(['approved', 'discarded']))
    set_by = ma.fields.String()
    set_by_type = ma.fields.String()
    set_at = ma.fields.String()


class DetectionSchema(ma.Schema):
    """A mark that says whether the defenders noticed a command, with a note and evidence, as JSON. The server adds who set it and when."""

    state = ma.fields.String(required=True, validate=ma.validate.OneOf(['detected', 'not_detected', 'unknown']))
    note = ma.fields.String(load_default='', validate=ma.validate.Length(max=2000))
    evidence = ma.fields.List(ma.fields.String(validate=ma.validate.Length(max=500)), load_default=list,
                              validate=ma.validate.Length(max=10))
    set_by = ma.fields.String(dump_only=True)
    set_by_type = ma.fields.String(dump_only=True)
    set_at = ma.fields.String(dump_only=True)


class LinkSchema(ma.Schema):
    """A link as JSON: one command for one agent, with its ability, its state, its result and the facts it used and found. Loading gives a Link."""

    class Meta:
        unknown = ma.EXCLUDE

    id = ma.fields.String(load_default='')
    paw = ma.fields.String()
    command = ma.fields.String()
    plaintext_command = ma.fields.String()
    status = ma.fields.Integer(load_default=-3)
    score = ma.fields.Integer(load_default=0)
    jitter = ma.fields.Integer(load_default=0)
    decide = ma.fields.DateTime(format=BaseObject.TIME_FORMAT)
    pin = ma.fields.Integer(load_default=0)
    pid = ma.fields.String()
    facts = ma.fields.List(ma.fields.Nested(FactSchema()))
    relationships = ma.fields.List(ma.fields.Nested(RelationshipSchema()))
    used = ma.fields.List(ma.fields.Nested(FactSchema()))
    unique = ma.fields.String()
    collect = ma.fields.DateTime(format=BaseObject.TIME_FORMAT, dump_default='')
    finish = ma.fields.String()
    ability = ma.fields.Nested(AbilitySchema())
    executor = ma.fields.Nested(ExecutorSchema())
    cleanup = ma.fields.Integer(load_default=0)
    visibility = ma.fields.Nested(VisibilitySchema())
    host = ma.fields.String(load_default=None)
    output = ma.fields.String()
    deadman = ma.fields.Boolean()
    agent_reported_time = ma.fields.DateTime(format=BaseObject.TIME_FORMAT, load_default=None)
    step_id = ma.fields.String(load_default=None, allow_none=True)
    exit_code = ma.fields.String(dump_only=True)
    fail_reason = ma.fields.String(dump_only=True)
    cleans = ma.fields.List(ma.fields.String(), dump_only=True)
    decision = ma.fields.Nested(DecisionSchema(), dump_only=True)
    detection = ma.fields.Nested(DetectionSchema(), dump_only=True)
    refused = ma.fields.String(dump_only=True)

    @ma.pre_load()
    def fix_ability(self, link, **_):
        """Replace an Ability object in link by its JSON form, because loading only takes plain data. Returns link."""
        if isinstance(link, dict) and isinstance(link.get('ability'), Ability):
            ability = link.pop('ability')
            link['ability'] = ability.schema.dump(ability)
        return link

    @ma.pre_load()
    def fix_executor(self, link, **_):
        """Replace an Executor object in link by its JSON form, because loading only takes plain data. Returns link."""
        if isinstance(link, dict) and isinstance(link.get('executor'), Executor):
            executor = link.pop('executor')
            link['executor'] = executor.schema.dump(executor)
        return link

    @ma.pre_load()
    def remove_properties(self, data, **_):
        """Drop from data the fields that the server sets itself, such as decide, collect, finish, facts and output. Returns data."""
        if isinstance(data, dict):
            data.pop('unique', None)
            data.pop('decide', None)
            data.pop('pid', None)
            data.pop('facts', None)
            data.pop('collect', None)
            data.pop('finish', None)
            data.pop('visibility', None)
            data.pop('output', None)
            data.pop('used.unique', None)
        return data

    @ma.post_load()
    def build_link(self, data, **kwargs):
        return None if kwargs.get('partial') is True else Link(**data)

    @ma.post_dump()
    def prepare_dump(self, data, **_):
        """Leave agent_reported_time and refused out of data if they have no value. Returns data."""
        if data.get('agent_reported_time', None) is None:
            data.pop('agent_reported_time', None)
        if not data.get('refused'):
            data.pop('refused', None)
        return data


class Link(BaseObject):
    """One command for one agent, with the ability it comes from, its status, its result and the facts it used and found.

    An operation keeps its links in its chain. An agent has links of its own for commands that it gets without an operation.
    """

    schema = LinkSchema()
    display_schema = LinkSchema(exclude=['jitter'])
    load_schema = LinkSchema(exclude=['decide', 'pid', 'facts', 'unique', 'collect', 'finish', 'visibility',
                                      'output', 'used.unique'])

    RESERVED = dict(origin_link_id='#{origin_link_id}')

    # Class defaults, because links restored from a state that an older version saved have none of these.
    step_id = None  # The profile step this link belongs to; None if the step is a plain ability id.
    # Trait to the value that the step gives it, or to None if it only has values for other platforms.
    # Read-only here; the planner gives each link of a step its own dict.
    step_facts = MappingProxyType({})
    refused = ''  # Why the operation did not hand this step to an agent. Class default, for links restored from older versions.
    may_have_run = False  # True if an agent may have got it before a kill of the server, after its last save.

    EVENT_EXCHANGE = 'link'
    EVENT_QUEUE_STATUS_CHANGED = 'status_changed'
    EVENT_QUEUE_DETECTION_CHANGED = 'detection_changed'

    MAX_DETECTIONS = 50

    # Defaults on the class, because links restored from an older saved state do not run the constructor.
    # Values are plain data, so that an older version can still load a state saved by this one.
    exit_code = None
    fail_reason = None  # exit_code, timeout, parser or agent_lost
    cleans = ()  # on a clean-up link: ids of the links it was made for
    decision = None
    added_at = None  # when it was put into the chain of an operation
    detections = ()  # oldest first, the last one counts
    _chained_at = 0  # the moment, as of a change, at which an operation took the link into its chain

    @property
    def raw_command(self):
        return self.decode_bytes(self.command) if self.command else ''

    @property
    def unique(self):
        return self.hash('%s' % self.id)

    @property
    def pin(self):
        return self._pin

    @pin.setter
    def pin(self, p):
        self._pin = p

    @property
    def states(self):
        return dict(HIGH_VIZ=-5,
                    UNTRUSTED=-4,
                    EXECUTE=-3,
                    DISCARD=-2,
                    PAUSE=-1,
                    SUCCESS=0,
                    ERROR=1,
                    TIMEOUT=124)

    @property
    def status(self):
        return self._status

    @property
    def detection(self) -> dict | None:
        """The newest mark that says whether the command was noticed, as a dict with the fields of DetectionSchema; None if there is none."""
        return self.detections[-1] if self.detections else None

    @property
    def outcome(self) -> dict:
        """How the command ended and what was decided about it, for the reports: step_id, exit_code, fail_reason, cleans, decision and detection."""
        return LinkSchema(only=['step_id', 'exit_code', 'fail_reason', 'cleans', 'decision', 'detection']).dump(self)

    @property
    def display(self):
        dump = LinkSchema(exclude=['jitter']).dump(self)
        dump['command'] = self.decode_bytes(dump['command'])
        dump['plaintext_command'] = self.decode_bytes(dump['plaintext_command'])
        return dump

    @status.setter
    def status(self, value):
        previous_status = getattr(self, '_status', NO_STATUS_SET)

        self._status = value

        if previous_status is NO_STATUS_SET:
            return

        if previous_status == value:
            return

        self._emit_status_change_event(
            from_status=previous_status,
            to_status=value
        )

    @classmethod
    def is_global_variable(cls, variable):
        return variable in cls.RESERVED

    def __init__(self, command='', plaintext_command='', paw='', ability=None, executor=None, status=-3, score=0, jitter=0, cleanup=0, id='',
                 pin=0, host=None, deadman=False, used=None, relationships=None, agent_reported_time=None, step_id=None):
        """A command for one agent. It counts as decided now, and gets its result, facts and process id later.

        command is the text to run and plaintext_command the same before obfuscation, both base64. paw and host name the agent.
        ability and executor are where the command comes from. id is '' until apply_id() gives one. step_id is the step of the profile, None without one.
        status is one of `states`; -3 lets the agent collect it. jitter is the pause after it in seconds. score helps a planner to choose. cleanup is 1 for a clean-up command.
        used and relationships are lists of the facts and relationships the command was made from. pin is a process id that a plugin ties to the link, 0 for none.
        deadman marks a command that the agent runs just before it ends. agent_reported_time is when the agent says it ran the command.
        """
        super().__init__()
        self.id = str(id)
        self.command = command
        self.plaintext_command = plaintext_command
        self.command_hash = None
        self.paw = paw
        self.host = host
        self.cleanup = cleanup
        self.ability = ability
        self.executor = executor
        self.status = status
        self.score = score
        self.jitter = jitter
        self.decide = datetime.now(timezone.utc)
        self.pid = None
        self.collect = None
        self.finish = None
        self.facts = []
        self.relationships = relationships if relationships else []
        self.used = used if used else []
        self.visibility = Visibility()
        self._pin = pin
        self.output = False
        self.deadman = deadman
        self.agent_reported_time = agent_reported_time
        if step_id is not None:  # otherwise the class default, as for a restored link
            self.step_id = step_id

    def __eq__(self, other):
        """Links are equal if the same agent runs the same ability with the same facts. Anything in other that is not a Link differs."""
        if isinstance(other, Link):
            return other.paw == self.paw and other.ability.ability_id == self.ability.ability_id \
                   and self.used_the_same(other)
        return False

    def used_the_same(self, other: 'Link') -> bool:
        """Whether both have the same values for each trait, wherever these come from: an agent can find a value that was given before.
        Earlier versions did not save the traits in a fixed order."""
        def by_trait(facts):  # the order of those of one trait counts: the first one is in the command
            """The unique names of facts, sorted by trait. Facts of the same trait keep their order."""
            return [fact.unique for fact in sorted(facts, key=lambda fact: str(fact.trait))]

        return len(self.used) == len(other.used) and by_trait(self.used) == by_trait(other.used)

    async def parse(self, operation, result):
        """Let each parser of the executor read the output of a command that succeeded, and store the facts and relationships it finds.

        A parser can tell that the command failed: the link then gets the status ERROR. A parser that has an error itself is logged and left out.

        :param operation: the operation of the link, or None if the agent got the link without one
        :param result: the output of the command as base64 text
        """
        if self.status != 0:
            return
        for parser in self.executor.parsers:
            source_facts = operation.source.facts if operation else []
            try:
                relationships = await self._parse_link_result(result, parser, source_facts)

                if len(relationships) > 0 and relationships[0] == PARSER_SIGNALS_FAILURE:
                    logging.getLogger('link').debug(f'link {self.id} (ability id={self.ability.ability_id}) encountered '
                                                    f'an error during execution, which was caught during parsing.')
                    self.status = self.states['ERROR']
                    self.fail_reason = 'parser'
                    relationships = []  # we didn't actually get anything out of this, so let's reset
                else:
                    await self.create_relationships(relationships, operation)
                await update_scores(operation, increment=len(relationships), used=self.used, facts=self.facts)
            except Exception as e:
                logging.getLogger('link').warning('error in %s while parsing ability %s: %r', parser.module, self.ability.ability_id, e)

    def apply_id(self, host):
        self.id = str(uuid.uuid4())
        self.host = host
        self.replace_origin_link_id()

    @property
    def chained_at(self) -> int:
        """The moment, as of a change, at which an operation took the link into its chain; 0 if that is not known."""
        return self._chained_at

    def note_chained(self) -> None:
        """Remember the moment at which an operation took this link into its chain; `chained_at` tells it to whoever looks for changes."""
        self._chained_at = ChangeClock.next_moment()

    def can_ignore(self):
        return self.status in [self.states['DISCARD'], self.states['HIGH_VIZ']]

    def is_open(self):
        """True if the agent gets the command with its next beacon."""
        return not self.collect and self.status == self.states['EXECUTE']

    @property
    def given_at(self) -> datetime:
        """When an agent could get the command first: when the operation added it, which takes no commands while it is paused, or
        when it was approved, if that was later. Without either (a link of an older version), when the command was made."""
        moments = [self.added_at] if self.added_at else []
        if self.decision and self.decision['state'] == 'approved':
            moments.append(self.decision['set_at'])
        return self.get_timestamp_from_string(max(moments)) if moments else self.decide

    def is_finished(self):
        return self.status in [self.states['DISCARD'], self.states['SUCCESS'],
                               self.states['ERROR'], self.states['TIMEOUT']]

    def result_state(self, operation_ended: bool) -> str:
        """Tell in one word how far this link got. `finish`, not `status`, says that its result is there."""
        results = {self.states['SUCCESS']: 'worked', self.states['ERROR']: 'failed', self.states['TIMEOUT']: 'timed_out',
                   self.states['UNTRUSTED']: 'agent_lost'}
        if self.finish or (operation_ended and self.status in results):
            return results.get(self.status, 'failed')
        if self.status == self.states['HIGH_VIZ']:
            return 'too_visible'
        if self.status == self.states['DISCARD'] and not self.collect:
            return 'skipped' if self.refused else 'discarded'
        if self.fail_reason == 'agent_lost' or self.status == self.states['UNTRUSTED']:
            return 'agent_lost'
        if self.collect or self.status in results:
            return 'no_answer' if operation_ended else 'running'
        if operation_ended:
            return 'skipped'
        return 'waiting' if self.status == self.states['PAUSE'] else 'queued'

    def set_result(self, status: int, exit_code: int | str | None) -> None:
        """Record how the command ended, and work out fail_reason from it. The caller sets `finish`.

        :param status: one of the numbers in `states`
        :param exit_code: the exit code of the command; None or an empty text if the agent has sent none
        """
        self.status = status
        self.exit_code = str(exit_code) if exit_code not in (None, '') else None
        if status == self.states['TIMEOUT']:
            self.fail_reason = 'timeout'
        elif status != self.states['SUCCESS'] and self.exit_code:
            self.fail_reason = 'exit_code'
        else:
            self.fail_reason = None

    def was_collected_before(self, agent) -> bool:
        """True if a deleted agent had collected this link: an agent that calls again after that is a new one with the same paw."""
        return bool(self.collect) and self.collect < agent.created

    def set_agent_lost(self) -> bool:
        """Record that the agent stopped answering. Returns False if its result arrived before."""
        if self.finish or self.is_finished():
            return False
        self.fail_reason = 'agent_lost'
        return True

    def change_status(self, status: int, requester: tuple[str | None, str | None]) -> None:
        """Set the status somebody asks for, and record who approved or discarded the link. A status that says how the command
        ended is its result, because its agent may never send another one."""
        if status != self.status:
            if status == self.states['DISCARD']:
                self.decision = dict(state='discarded', **self._set_by(requester))
            elif self.status == self.states['PAUSE'] and status == self.states['EXECUTE']:
                self.decision = dict(state='approved', **self._set_by(requester))
        if status in [self.states[name] for name in ('SUCCESS', 'ERROR', 'TIMEOUT', 'UNTRUSTED')]:
            self.set_result(status, self.exit_code)
            self.finish = self.finish or self.get_current_timestamp()  # what an operation waits for
        else:
            self.status = status
            if not self.collect:
                self.finish = None

    def add_detection(self, mark: dict, requester: tuple[str | None, str | None]) -> None:
        """Add a mark that says whether the command was noticed. The newest one counts; not more than MAX_DETECTIONS are kept.

        :param mark: dict with the state, note and evidence of DetectionSchema
        :param requester: who sets it, as (name, type), see AuthService.get_requester()
        """
        self.detections = [*self.detections, dict(mark, **self._set_by(requester))][-self.MAX_DETECTIONS:]

    def is_valid_status(self, status):
        """True if status is one of the numbers in `states`. Only an int counts, so True and 0.0 do not."""
        return type(status) is int and status in self.states.values()  # True and 0.0 are equal to a status, too

    def replace_origin_link_id(self):
        decoded_cmd = self.decode_bytes(self.command)
        self.command = self.encode_string(decoded_cmd.replace(self.RESERVED['origin_link_id'], self.id))

    def _set_by(self, requester):
        """Note who did something and that it was now. requester is a pair of name and type, as AuthService.get_requester() gives it. Returns set_by, set_by_type and set_at."""
        name, requester_type = requester
        return dict(set_by=name, set_by_type=requester_type, set_at=self.get_current_timestamp())

    def _emit_status_change_event(self, from_status, to_status):
        """Tell the listeners of the event service that the status of the link has changed.

        :param from_status: number of the status before
        :param to_status: number of the status now
        :return: the task that sends the event; nobody has to wait for it
        """
        event_svc = BaseService.get_service('event_svc')

        return run_in_background(
            event_svc.fire_event(
                exchange=Link.EVENT_EXCHANGE,
                queue=Link.EVENT_QUEUE_STATUS_CHANGED,
                link=self.id,
                from_status=from_status,
                to_status=to_status
            ),
            'The event about the status of link %s' % self.id
        )

    async def _parse_link_result(self, result, parser, source_facts):
        blob = b64decode(result).decode('utf-8')
        parser_info = dict(module=parser.module, used_facts=self.used, mappers=parser.parserconfigs,
                           source_facts=source_facts)
        p_inst = await self._load_module('Parser', parser_info)
        return p_inst.parse(blob=blob)

    @staticmethod
    async def _load_module(module_type, module_info):
        module = import_module(module_info['module'])
        return getattr(module, module_type)(module_info)

    def is_step_value(self, fact: Fact) -> bool:
        """True if the profile gave this value to the link, so that it was not found on a target."""
        given = self.step_facts.get(fact.trait)
        return given is not None and str(given.value).strip() == str(fact.value).strip()

    async def create_relationships(self, relationships, operation):
        """Store relationships that the output of this link shows, and the facts at both of their ends.

        One that has no edge, or no trait at its source, is not stored itself.

        :param relationships: list of Relationship; each gets its origin and access here
        :param operation: the operation of the link, or None if the agent got the link without one
        """
        for relationship in relationships:
            relationship.origin = operation.id if operation else self.id
            relationship.access = await self._access_of_findings(operation)
            await self.save_fact(operation, relationship.source, relationship.score, relationship.shorthand)
            await self.save_fact(operation, relationship.target, relationship.score, relationship.shorthand)
            if all((relationship.source.trait, relationship.edge)):
                knowledge_svc_handle = BaseService.get_service('knowledge_svc')
                await knowledge_svc_handle.add_relationship(relationship)
                self.relationships.append(relationship)
                self.mark_changed()

    async def _access_of_findings(self, operation):
        """The access of the operation, or of the agent if it got the link directly. The facts and relationships of
        the link keep it, also when the operation or agent is deleted."""
        if operation:
            return operation.access
        if self.access != self.Access.APP:
            return self.access  # of its agent, which was removed; a new agent can have the same paw
        agents = await BaseService.get_service('data_svc').locate('agents', match=dict(paw=self.paw))
        return agents[0].access if agents else self.access

    async def _may_describe(self, fact, operation, access):
        """True if a stored fact may tell what the link has learned about it: everyone who sees the fact also sees the
        operation, or agent, of the link. This is not so for a fact of a shared fact source."""
        if access in (self.Access.APP, fact.access):
            return True
        data_svc = BaseService.get_service('data_svc')
        owners = {owner.access for owner in await data_svc.locate_by_fact_source(fact.source)}
        owners.update(other.access for other in await data_svc.locate('operations')
                      if other.source and other.source.id == fact.source)
        if fact.source == (operation.id if operation else self.id):
            owners.add(access)
        return owners == {access}

    async def save_fact(self, operation, fact, score, relationship):
        """Keep a fact that the output of this link shows, in the link and in the knowledge service.

        A fact that is known already gets this link, its agent and the relationship added, if it may tell them to everybody who sees it.
        A value that the profile step gave to the link, and a fact without a trait or a value, are not kept.

        :param operation: the operation of the link, or None if the agent got the link without one
        :param fact: the Fact that was found; its source is set here
        :param score: the score that a new fact gets; it becomes 0 if a user has turned off this value in the fact source
        :param relationship: the relationship it was found in, as the text of Relationship.shorthand; empty if there is none
        """
        if self.is_step_value(fact):
            return
        knowledge_svc_handle = BaseService.get_service('knowledge_svc')
        access = await self._access_of_findings(operation)
        all_facts = await operation.all_facts() if operation else self.facts
        source = operation.id if operation else self.id
        rl = [relationship] if relationship else []
        if fact.trait and fact.value is not None:  # a value of 0, 0.0, False or '' is a finding, not an absence
            if operation and operation.source:
                if any([(fact.trait, fact.value) == (x.trait, x.value) for x in
                        await _get_facts_for_team(dict(source=operation.source.id), access)]):
                    source = operation.source.id
                elif any(x.unique == fact.unique and x.score <= 0 for x in operation.source.facts):
                    score = 0  # a user has turned this value off, and the fact source is not stored any more
            fact.source = source  # Manual addition to ensure the check works correctly
            if not await knowledge_svc_handle.check_fact_exists(fact, all_facts):
                f_gen = Fact(trait=fact.trait, value=fact.value, source=source, score=score, collected_by=[self.paw],
                             technique_id=self.ability.technique_id, links=[self.id], relationships=rl,
                             origin_type=OriginType.LEARNED)
                f_gen.access = access
                self.facts.append(f_gen)
                self.mark_changed()
                await knowledge_svc_handle.add_fact(f_gen)
            else:
                criteria = dict(trait=fact.trait, value=fact.value, source=fact.source)
                existing_facts = await _get_facts_for_team(criteria, access)
                own_facts = [x for x in existing_facts if await self._may_describe(x, operation, access)]
                existing_fact = (own_facts or existing_facts)[0]
                if own_facts:
                    collected_by = existing_fact.collected_by
                    if existing_fact not in self.used:
                        collected_by = _with(collected_by, self.paw)
                    updates = dict(links=_with(existing_fact.links, self.id), collected_by=collected_by,
                                   relationships=_with(existing_fact.relationships, relationship))
                    await knowledge_svc_handle.update_fact(criteria=_criteria_for(own_facts, criteria), updates=updates)
                existing_local_record = [x for x in self.facts if x.trait == fact.trait and x.value == fact.value]
                if not existing_local_record:
                    self.facts.append(existing_fact)
                    self.mark_changed()
                elif own_facts and existing_local_record[0].access == access:
                    existing_local_record[0].links = existing_fact.links


async def _get_facts_for_team(criteria, access):
    """The facts that match, without those that the other team has added."""
    facts = await BaseService.get_service('knowledge_svc').get_facts(criteria=criteria)
    return [fact for fact in facts if not fact.belongs_to_other_team(access)]


def _with(items, item):
    """The items and this one. A new list, because facts restored from a saved state can hold the same list."""
    return items if item in items else [*items, item]


def _criteria_for(facts, criteria):
    """The criteria, narrowed to these facts of those that match."""
    return dict(criteria, _knowledge_id=tuple(fact._knowledge_id for fact in facts))


async def update_scores(operation, increment, used, facts):
    """Raise the score of the facts that a command used, by what it helped to find. The knowledge service gets the new scores too.

    :param operation: the operation whose facts are searched, or None to search `facts`
    :param increment: the number that is added to a score
    :param used: the facts that the command used
    :param facts: list of Fact that is searched without an operation
    """
    knowledge_svc_handle = BaseService.get_service('knowledge_svc')
    for uf in used:
        all_facts = await operation.all_facts() if operation else facts
        for found_fact in all_facts:
            if found_fact.unique == uf.unique:
                found_fact.score += increment
                criteria = dict(trait=found_fact.trait, value=found_fact.value, source=found_fact.source)
                own_facts = await _get_facts_for_team(criteria, operation.access if operation else found_fact.access)
                await knowledge_svc_handle.update_fact(_criteria_for(own_facts, criteria), dict(score=found_fact.score))
                break
