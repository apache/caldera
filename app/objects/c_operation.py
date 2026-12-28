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

import asyncio
import json
import logging
import math
import os
import re
import uuid
from collections import defaultdict
from copy import copy, deepcopy
from datetime import datetime, timezone
from enum import Enum
from importlib import import_module
from types import MappingProxyType

import marshmallow as ma

from app.objects.c_adversary import AdversarySchema, DEFAULT_OBJECTIVE_ID
from app.objects.c_agent import Agent, AgentSchema
from app.objects.c_source import Source, SourceSchema
from app.objects.c_planner import PlannerLoadSchema
from app.objects.c_objective import LimitsSchema, ObjectiveSchema
from app.objects.secondclass.c_fact import Fact, FactSchema, OriginType
from app.objects.secondclass.c_goal import Goal
from app.objects.secondclass.c_link import Link
from app.objects.interfaces.i_object import FirstClassObjectInterface
from app.utility.background_task import run_in_background
from app.utility.base_object import BaseObject
from app.utility.base_planning_svc import BasePlanningService
from app.utility.base_service import BaseService

NO_PREVIOUS_STATE = object()
STOPPED = 'The operation was stopped before an agent got this command.'
RESULT_DELAY = 60  # seconds that the result of a command may take after the timeout of the command, when it may be lost


class InvalidOperationStateError(Exception):
    pass


class OperationOutputRequestSchema(ma.Schema):
    enable_agent_output = ma.fields.Boolean(dump_default=False)


class OperationSchema(ma.Schema):
    """An operation as JSON, as the API shows it and as a schedule keeps it for its task. Loading gives an Operation. A request cannot set
    its agents, links, start and objective.
    """

    class Meta:
        unknown = ma.EXCLUDE

    id = ma.fields.String()
    name = ma.fields.String(required=True)
    host_group = ma.fields.List(ma.fields.Nested(AgentSchema()), attribute='agents', dump_only=True)
    adversary = ma.fields.Nested(AdversarySchema())
    jitter = ma.fields.String()
    # PlannerLoadSchema (not PlannerSchema) because operation setup nests a
    # server-side dump of the selected Planner -- including its trusted
    # `module` value -- back into this schema to reconstruct the object.
    planner = ma.fields.Nested(PlannerLoadSchema())
    start = ma.fields.DateTime(format=BaseObject.TIME_FORMAT, dump_only=True)
    state = ma.fields.String()
    obfuscator = ma.fields.String()
    autonomous = ma.fields.Integer()
    chain = ma.fields.Function(lambda obj: [lnk.display for lnk in obj.chain])
    auto_close = ma.fields.Boolean()
    visibility = ma.fields.Integer()
    objective = ma.fields.Nested(ObjectiveSchema())
    progress = ma.fields.Function(lambda obj: obj.progress)
    stopped_because = ma.fields.String(dump_only=True)
    use_learning_parsers = ma.fields.Boolean()
    group = ma.fields.String(load_default='')
    source = ma.fields.Nested(SourceSchema())

    @ma.pre_load()
    def remove_properties(self, data, **_):
        """Drop from data what a request may not set: host_group, start, chain and objective. Returns data."""
        if isinstance(data, dict):
            data.pop('host_group', None)
            data.pop('start', None)
            data.pop('chain', None)
            data.pop('objective', None)
        return data

    @ma.post_load
    def build_operation(self, data, **kwargs):
        return None if kwargs.get('partial') is True else Operation(**data)


class HostSchema(ma.Schema):
    display_name = ma.fields.String(dump_only=True)
    host = ma.fields.String()
    host_ip_addrs = ma.fields.List(ma.fields.String(), allow_none=True)
    platform = ma.fields.String()
    reachable_hosts = ma.fields.List(ma.fields.String(), allow_none=True)


class OperationSchemaAlt(OperationSchema):
    chain = property(lambda: AttributeError)
    host_group = property(lambda: AttributeError)
    source = property(lambda: AttributeError)
    visibility = property(lambda: AttributeError)
    agents = ma.fields.Dict(keys=ma.fields.String(), values=ma.fields.Nested(AgentSchema()))
    hosts = ma.fields.Dict(keys=ma.fields.String(), values=ma.fields.Nested(HostSchema()))


class Operation(FirstClassObjectInterface, BaseObject):
    """One run of an adversary profile against a group of agents: its settings, the links that the agents get, its state and what it found.

    The data service stores it. run() takes it from its start to its end, while a planner adds the links.
    """

    EVENT_EXCHANGE = 'operation'
    EVENT_QUEUE_STATE_CHANGED = 'state_changed'
    EVENT_QUEUE_COMPLETED = 'completed'

    schema = OperationSchema()
    PARTS_APART = ('agents',)
    LOG_FILE = 'operation_%s.json'  # with the id of the operation: the name of the file that gets the log of its commands

    # The id of the fact source that the operation has saved. An operation restored from a data/object_store saved before
    # this attribute existed does not have it.
    saved_source_id = None
    # By paw: the agents that got a link, also one that is not in the list `agents` any more.
    agents_used = MappingProxyType({})

    # Defaults on the class, because operations restored from an older saved state do not run the constructor.
    # Values are plain data, so that an older version can still load a state saved by this one.
    steps_at_start = None  # the steps of the profile as they were when the operation started
    step_notes = None  # why a step gave an agent no command: {step key: {paw: {code, text, first_at, last_at}}}
    stopped_because = ''  # The limit or the error that ended the operation. Class default, for restored operations.
    is_closing = False  # True once close() waits for no command any more. Class default, for restored operations.
    is_deleted = False  # True once the operation is removed from the data service. Class default, for restored operations.
    given_at_start = None  # which facts the copy of the fact source had at the start, once it has got newer ones
    # The fact source was deleted, and its stored relationships too: the operation uses those in its copy until the server starts again.
    # When a fact source with the same id is made again, it uses the facts of that one, but still these relationships.
    has_own_relationships = False
    has_stored_given = False  # the operation has stored the facts and relationships of its fact source. An older version did not note that

    @property
    def unique(self):
        return self.hash('%s' % self.id)

    @property
    def states(self):
        return {state.name: state.value for state in self.States}

    @classmethod
    def get_states(cls):
        return [state.value for state in cls.States]

    @classmethod
    def get_finished_states(cls):
        return [cls.States.OUT_OF_TIME.value, cls.States.FINISHED.value, cls.States.CLEANUP.value]

    @staticmethod
    def is_valid_jitter(jitter: str) -> bool:
        """True if jitter is a text of two whole numbers with a slash between them, such as '2/8': the range in seconds of the pause for each command."""
        return isinstance(jitter, str) and bool(re.fullmatch('[0-9]+/[0-9]+', jitter))

    @property
    def state(self):
        return self._state

    @state.setter
    def state(self, value):
        previous_state = getattr(self, '_state', NO_PREVIOUS_STATE)

        self._state = value

        if previous_state is NO_PREVIOUS_STATE:
            return

        if previous_state == value:
            return

        self._emit_state_change_event(
            from_state=previous_state,
            to_state=value
        )

    @property
    def steps_used(self) -> int:
        """Steps handed to an agent. The same ability on two agents is two steps; clean-up does not count."""
        return len([link for link in self.chain if link.collect and not link.cleanup])

    @property
    def minutes_used(self) -> int:
        """Full minutes since the start. Time in which the operation was paused, or the server was off, counts."""
        if not self.start:
            return 0
        end = self.get_timestamp_from_string(self.finish) if self.finish else datetime.now(timezone.utc)
        seconds = (end.replace(tzinfo=timezone.utc) - self.start.replace(tzinfo=timezone.utc)).total_seconds()
        return max(0, int(seconds // 60))

    def last_change(self) -> int:
        """Also that of the goals of its objective, which it shows with the facts that meet them."""
        return max(super().last_change(), self.objective.last_change() if self.objective else 0)

    @property
    def usage(self) -> dict:
        """What was used of the limits."""
        return dict(steps_used=self.steps_used, minutes_used=self.minutes_used)

    @property
    def progress(self) -> dict:
        """What was used of the limits and, for each goal in the order of the objective, the facts that met it."""
        proof = FactSchema(many=True, only=['trait', 'value', 'source', 'links', 'collected_by'])
        return dict(self.usage, goals=[dict(target=goal.target, achieved=goal.achieved, facts=proof.dump(goal.met_by))
                                       for goal in (self.objective.goals if self.objective else [])])

    def __init__(self, name, adversary=None, agents=None, id='', jitter='2/8', source=None, planner=None,
                 state='running', autonomous=True, obfuscator='plain-text', group=None, auto_close=True, visibility=50,
                 access=None, use_learning_parsers=True):
        super().__init__()
        self.id = str(id) if id else str(uuid.uuid4())
        self.start, self.finish = None, None
        self.base_timeout = 180
        self.link_timeout = 30
        self.name = name
        self.group = group
        self.agents = agents if agents else []
        self.untrusted_agents = set()
        self.adversary = adversary
        self.jitter = jitter
        self.source = source
        self.planner = planner
        self.state = state
        self.autonomous = autonomous
        self.last_ran = None
        self.obfuscator = obfuscator
        self.auto_close = auto_close
        self.visibility = visibility
        self.objective = None
        self.chain, self.potential_links, self.rules = [], [], []
        self.ignored_links = set()
        self.access = access if access else self.Access.APP
        self.use_learning_parsers = use_learning_parsers
        if source:
            self.rules = source.rules

    def store(self, ram):
        """Add this operation to the stored ones, or pass its state, autonomous and obfuscator on to the stored one with the same id.

        A new one gets its own copies of its fact source, adversary, planner and objective first.

        :param ram: the stored objects of the server, as lists by kind
        :return: the stored operation
        """
        existing = self.retrieve(ram['operations'], self.unique)
        if not existing:
            self._take_own_copies()
            ram['operations'].append(self)
            self.mark_changed()  # it is new to everybody, however long ago it was made
            return self.retrieve(ram['operations'], self.unique)
        existing.update('state', self.state)
        existing.update('autonomous', self.autonomous)
        existing.update('obfuscator', self.obfuscator)
        return existing

    def _take_own_copies(self):
        """What the operation was made from can be the stored objects themselves, also in the state that an older version has saved. While
        it works it changes the origin of the facts and the goals that are met; the stored objects do not get these changes. Only the
        score of a fact that helped a command to find something goes up in the stored source too, see update_scores()."""
        self.source, self.rules, self.adversary, self.planner, self.objective = deepcopy(
            (self.source, self.rules, self.adversary, self.planner, self.objective))

    def set_start_details(self):
        self.id = self.id if self.id else str(uuid.uuid4())
        self.start = datetime.now(timezone.utc)

    def add_link(self, link):
        """Put link at the end of the chain, and note the time and its agent. This checks nothing: apply() waits until the operation takes new links."""
        link.added_at = self.get_current_timestamp()
        self.chain.append(link)
        self._remember_agents({link.paw})
        link.note_chained()
        self.mark_changed()

    def has_link(self, link_id):
        return any(lnk.id == link_id for lnk in self.potential_links + self.chain)

    def update_untrusted_agents(self, agent):
        if not agent.trusted and agent in self.agents:
            self.untrusted_agents.add(agent.paw)

    async def all_facts(self):
        """Collect the facts that this operation may use: those of its fact source, then those that are stored for the operation itself.

        Facts with a score of 0 or less, and facts of the other team, are left out. If its fact source is not stored any more, its own copy counts.

        :return: list of Fact
        """
        knowledge_svc_handle = BaseService.get_service('knowledge_svc')
        data_svc_handle = BaseService.get_service('data_svc')
        seeded_facts = []
        if self.source:
            stored = await data_svc_handle.locate('sources', match=dict(id=self.source.id))
            if not any(source.belongs_to_other_team(self.access) for source in stored or [self.source]):
                # a fact source that is not stored any more was deleted, or its plugin is off: the operation has a copy
                seeded_facts = await data_svc_handle.get_facts_from_source(self.source.id) if stored else self.source.facts
            seeded_facts = [f for f in seeded_facts if f.score > 0]
        learned_facts = await knowledge_svc_handle.get_facts(criteria=dict(source=self.id))
        learned_facts = [f for f in await self._without_other_team(self._without_copies(learned_facts), self.id)
                         if f.score > 0]
        return seeded_facts + learned_facts

    async def _without_other_team(self, items, source_id):
        """The facts or relationships that do not belong to the other team, of those found for the id of an operation or
        fact source. What is stored by that id without a team belongs to each object that has the id."""
        owners = await BaseService.get_service('data_svc').locate_by_fact_source(source_id)
        shared = not any(owner.belongs_to_other_team(self.access) for owner in owners)
        return [item for item in items if not item.belongs_to_other_team(self.access) and
                (shared or item.access != self.Access.APP or getattr(item, 'origin', item.source) != source_id)]

    def _without_copies(self, facts):
        """Both teams may have added the same fact without an operation: use the one of the operation's team, else the
        first one."""
        used = {}
        for fact in facts:
            key = (fact.unique, fact.source)
            if key not in used or fact.access == self.access:
                used[key] = fact.access
        return [fact for fact in facts if fact.access == used[(fact.unique, fact.source)]]

    async def has_fact(self, trait, value):
        for f in await self.all_facts():
            if f.trait == trait and f.value == value:
                return True
        return False

    async def all_relationships(self):
        """Collect the relationships that this operation may use: those of its fact source, then those that are stored for the operation itself.

        :return: list of Relationship, without those of the other team
        """
        seeded_relationships = []
        if self.source and (not self.source.belongs_to_other_team(self.access) or  # else it has to be stored, as in all_facts()
                            await BaseService.get_service('data_svc').locate('sources', match=dict(id=self.source.id))):
            seeded_relationships = await self._stored_relationships(self.source.id)
        if self.has_own_relationships:
            seeded_relationships = self._with_missing(self.source.relationships, seeded_relationships)
        return seeded_relationships + await self._stored_relationships(self.id)

    async def _stored_relationships(self, source_id):
        """Get the relationships that were stored for source_id, the id of an operation or a fact source, without those of the other team."""
        found = await BaseService.get_service('knowledge_svc').get_relationships(criteria=dict(origin=source_id))
        return await self._without_other_team(found, source_id)

    @staticmethod
    def _ends(relationships):
        """What tells relationships apart: a list with the source, edge and target of each of them, in the same order."""
        return [(item.source, item.edge, item.target) for item in relationships]

    def _with_missing(self, relationships, others):
        """Join two lists: all of relationships, then those of others whose source, edge and target are not among them yet."""
        known = self._ends(relationships)
        return relationships + [item for item, ends in zip(others, self._ends(others)) if ends not in known]

    async def keep_values_of(self, source: Source, deleted: bool = False) -> None:
        """The stored fact source goes away, so from now on the operation uses its own copy: that gets the values that the operation
        could use until now. What the copy has already stays, with what was learned about it.

        :param source: the stored fact source
        :param deleted: its stored facts and relationships go away too
        """
        def content(facts):
            """What users set in facts, as lists that can be compared: trait, value and the fields in Fact.SET_BY_USERS of each fact."""
            return [[getattr(fact, name) for name in ('trait', 'value', *Fact.SET_BY_USERS)] for fact in facts]

        kept = copy(self.source)  # others may hold the same object
        if content(source.facts) != content(self.source.facts):
            if self.given_at_start is None:
                self.given_at_start = [fact.unique for fact in self.source.facts]
            own = {(fact.trait, fact.value): fact for fact in self.source.facts}
            kept.facts = [deepcopy(own.get((fact.trait, fact.value), fact)) for fact in source.facts]
            for fact, newest in zip(kept.facts, source.facts):
                for name in Fact.SET_BY_USERS:
                    setattr(fact, name, getattr(newest, name))
        # Only the copy has them when the stored ones were deleted before, or when the operation is about to start: then they have no origin yet.
        # Else it uses the stored ones: an operation that has the stored fact source itself does not get what somebody has put into that since.
        relationships = [item for item in self.source.relationships if self.has_own_relationships or
                         not self.has_stored_given and item.origin != source.id]
        stored = [item for item in await self._stored_relationships(source.id) if item.origin == source.id]
        kept.relationships = deepcopy(self._with_missing(relationships, stored))
        self.source = kept
        if deleted:
            self.has_own_relationships = True

    def ran_ability_id(self, ability_id):
        return ability_id in [link.ability.ability_id for link in self.chain if link.finish]

    async def apply(self, link):
        """Add a link as soon as the state of the operation allows it. Returns its id, or None if the operation was stopped or
        deleted, or has ended, or if the agent was deleted and has not called since: the link is not added then."""
        while not self._is_over() and self.state not in (self.states['RUNNING'], self.states['RUN_ONE_LINK']):
            await asyncio.sleep(15)
        if self._is_over() or not await self.is_agent_on_server(link.paw):
            return None
        self.add_link(link)
        if self.state == self.states['RUN_ONE_LINK']:
            self.state = self.states['PAUSED']
        return link.id

    async def is_agent_on_server(self, paw: str) -> bool:
        """False if the agent was deleted and has not called since. The operation may still have it in its list."""
        return bool(await self.get_agent_on_server(paw))

    async def get_agent_on_server(self, paw: str) -> Agent | None:
        """The agent as the server has it now. If it was deleted and has called since, that is a new one."""
        match = dict(paw=paw)
        for agent in self.agents:
            if agent.paw == paw:
                match['access'] = agent.access  # A program of the other team can call itself the same.
        return next(iter(await BaseService.get_service('data_svc').locate('agents', match=match)), None)

    def discard_cleanup(self, paws: set) -> None:
        """Drop the planned cleanup of agents that are deleted, so that nobody gets it or waits for it."""
        for link in self.chain:
            if link.cleanup and link.paw in paws and not link.collect:
                link.status = link.states['DISCARD']

    def limit_reached(self) -> str:
        """Tell which limit of the objective is reached; empty if none is. Limits that cannot be read allow no new steps."""
        limits = self.objective.limits if self.objective else {}
        if limits is None:
            return 'No new steps: the objective "%s" %s.' % (self.objective.name, self.objective.why_blocked)
        if limits:
            if self.minutes_used >= limits.get('max_minutes', math.inf):
                return 'The time limit of the objective is reached: %s min.' % limits['max_minutes']
            if self.steps_used >= limits.get('max_steps', math.inf):
                return 'The step limit of the objective is reached: %s.' % limits['max_steps']
        return ''

    def is_ended_by_limit(self) -> bool:
        """True if a limit is reached and there is nothing left to wait for. Steps that agents already have may finish,
        unless the time is up."""
        limits = self.objective.limits if self.objective else None
        if not limits or not self.limit_reached():
            return False
        trusted = [agent.paw for agent in self.agents if agent.trusted]
        time_is_up = self.minutes_used >= limits.get('max_minutes', math.inf)
        return time_is_up or not any(link.collect and not link.finish and not link.can_ignore() and link.paw in trusted
                                     for link in self.chain)

    def allows_link(self, link: Link) -> bool:
        """Decide if a link may be handed to its agent now, whoever added it. Clean-up may always run; a step beyond a
        limit, or one that no agent got before the operation was stopped, is discarded with the reason."""
        stopped = STOPPED if self.state in self.get_finished_states() and not self.is_closing else ''
        reason = '' if link.cleanup else stopped or self.limit_reached()
        if reason:
            link.refused = '' if link.may_have_run else reason  # Without a reason it still gets its clean-up.
            link.status = link.states['DISCARD']
            self.add_ignored_link(link.id)
        return not reason

    def get_refusal(self, link: Link) -> str:
        """Tell why a link that somebody wants to add is refused; empty if it is not."""
        if self._is_over():
            return 'This operation was stopped or deleted, or it has ended, so no command can be added.'
        if link.cleanup and self.objective and self.objective.limits:
            return 'This operation has limits, so only the operation itself can add clean-up steps.'
        return self.limit_reached()

    async def get_start_error(self, data_svc) -> str:
        """Tell why the operation cannot start with its own objective or, without one, with that of its adversary; empty if
        it can."""
        if self.objective and self.chain:
            return ''  # It goes on after a restart: limit_reached() decides about new steps, and it still cleans up.
        objective = self.objective or await self._find_objective(data_svc)
        if not objective:
            return 'The operation did not start: the objective %s of the adversary "%s" does not exist.' % (
                self.adversary.objective, self.adversary.name)
        if LimitsSchema().validate(objective.limits):
            return 'The operation did not start: the objective "%s" %s.' % (objective.name, objective.why_blocked)
        return ''

    async def close(self, services):
        """Clean up and save what the operation has found. An operation that was deleted, also while it waits here, waits for
        nothing, cleans up and saves nothing any more: no agent gets a command of it, and what a user deletes does not come back."""
        if self.state not in self.get_finished_states() and not await self._is_objective_completed():
            self.stopped_because = self.stopped_because or self.limit_reached()
        await self._wait_for_running_commands()
        self.is_closing = True
        if not self.is_deleted:
            await self._cleanup_operation(services)
        await self._is_objective_completed()  # Facts of the last steps may have come in since.
        if self.is_deleted:
            return
        await self._save_new_source(services)
        await services.get('event_svc').fire_event(
            exchange=Operation.EVENT_EXCHANGE,
            queue=Operation.EVENT_QUEUE_COMPLETED,
            op=self.id
        )

        if self.state not in [self.states['FINISHED'], self.states['OUT_OF_TIME']]:
            self.state = self.states['FINISHED']
        self.finish = self.get_current_timestamp()

    async def _wait_for_running_commands(self):
        """Wait until no agent runs a command any more, so that no clean-up comes before the end of the command it is for, and
        the answers are in what the operation saves at its end. Commands that may not be handed out any more are discarded."""
        begin = datetime.now(timezone.utc)
        self._discard_refused_links()
        while not self.is_deleted and any(self._may_still_answer(agent, begin) for agent in self.agents if agent.trusted):
            await asyncio.sleep(3)
            self._discard_refused_links()

    def _discard_refused_links(self):
        """Discard the links that no agent has collected yet and that the operation may not hand out any more. allows_link() decides that and keeps the reason."""
        for link in self.chain:
            if not link.collect and link.status in (link.states['EXECUTE'], link.states['PAUSE']):
                self.allows_link(link)

    def _may_still_answer(self, agent: Agent, begin: datetime) -> bool:
        """True if the agent runs a command, or gets one with its next call, and there is still time for the answer. An answer
        can be lost, so each command has only its own timeout, the longest time between two calls and RESULT_DELAY. That counts
        from the moment the agent got it or, as long as it did not, from the later of `begin` and the moment it could. An agent
        that got several commands starts them one after the other, with the pause of each (its jitter) in between."""
        def _to_seconds(moment):  # whole seconds: a date has an upper limit, a timeout or a jitter has none
            """Turn moment, a datetime in UTC, into whole seconds since 1970."""
            return int(moment.replace(tzinfo=timezone.utc).timestamp())

        def _get_start(link):
            """The second from which the time of link counts: when the agent got it, else the later of `begin` and the moment it could get it."""
            return _to_seconds(link.collect) if link.collect else max(_to_seconds(begin), _to_seconds(link.given_at))

        now, next_start = _to_seconds(datetime.now(timezone.utc)), 0
        links = [link for link in self.chain if link.paw == agent.paw and (link.collect or link.is_open())]
        for link in sorted(links, key=_get_start):
            start = max(next_start, _get_start(link))
            next_start = start + int(link.jitter or 0)
            seconds = int(link.executor.timeout or 0) + int(agent.sleep_max) + RESULT_DELAY
            if not (link.cleanup or link.finish or link.can_ignore()) and now < start + seconds:
                return True
        return False

    async def wait_for_completion(self):
        """Wait for the clean-up commands. The others had their time before, see _wait_for_running_commands(), so an answer that is
        lost is not awaited again."""
        for member in self.agents:
            if not self._awaits_agent(member.paw):
                for link in await self._unfinished_links_for_agent(member.paw):
                    if link.set_agent_lost():
                        link.status = link.states['UNTRUSTED']
                continue
            while not self.is_deleted and any(link.cleanup for link in await self._unfinished_links_for_agent(member.paw)):
                await asyncio.sleep(3)
                if not self._awaits_agent(member.paw):
                    for link in await self._unfinished_links_for_agent(member.paw):
                        link.set_agent_lost()
                    break

    async def wait_for_links_completion(self, link_ids):
        """
        Wait for started links to be completed. An id that is not in the chain, because apply() did not add the link, is not
        awaited. A planner that asks for the same link again and again does not keep the server busy: that takes a moment too.
        :param link_ids:
        :return: None
        """
        is_missing = False
        for link_id in link_ids:
            link = next((link for link in self.chain if link.id == link_id), None)
            if not link:
                is_missing = True
                continue
            if link.can_ignore():
                self.add_ignored_link(link.id)
            while not (link.finish or link.can_ignore()):
                await asyncio.sleep(5)
                if not self._awaits_agent(link.paw):
                    link.set_agent_lost()
                    break
        if is_missing:
            await asyncio.sleep(5)

    def _awaits_agent(self, paw):
        """False if the agent lost its trust, or if the operation does not have it any more. The list can change while the
        operation waits: a deleted agent that calls again is a new object."""
        return any(agent.trusted for agent in self.agents if agent.paw == paw)

    async def is_closeable(self):
        """True if the operation can be closed once its planner is done: it is finished, or it may close by itself (auto_close)."""
        return await self.is_finished() or self.auto_close

    async def is_finished(self):
        """True if the operation takes no more steps: it was stopped or deleted, has ended, has reached its objective, or a limit ends it."""
        return self._is_over() or await self._is_objective_completed() or self.is_ended_by_limit()

    def _is_over(self) -> bool:
        """True if the operation was stopped or deleted, or has ended: it waits for nothing then, and takes no new command."""
        return self.is_deleted or self.state in self.get_finished_states()

    async def _has_only_cleanup_left(self):
        """True if the operation gives no further steps. One that a limit ends waits for nobody, so it is not among these."""
        return self.state in self.get_finished_states() or await self._is_objective_completed()

    async def _is_objective_completed(self):
        """Check the goals of the objective against all facts of the operation, which also updates the progress of each goal. False without an objective or goals."""
        return bool(self.objective and self.objective.completed(await self.all_facts()))

    def link_status(self):
        return -3 if self.autonomous else -1

    def add_ignored_link(self, link_id):
        self.ignored_links.add(link_id)

    def note_step(self, step_id: str | None, ability_id: str, paw: str, code: str, text: str) -> None:
        """Record why a step of the profile gave an agent no command. The latest reason counts."""
        if self.step_notes is None:
            self.step_notes = {}
        notes = self.step_notes.setdefault(self._step_key(step_id, ability_id), {})
        now = self.get_current_timestamp()
        first_at = notes[paw]['first_at'] if paw in notes and notes[paw]['code'] == code else now
        notes[paw] = dict(code=code, text=text, first_at=first_at, last_at=now)
        self.mark_changed()

    def clear_step_note(self, step_id: str | None, ability_id: str, paw: str) -> None:
        """Forget the reason, because the step now has a command for the agent."""
        if self.step_notes and self.step_notes.get(self._step_key(step_id, ability_id), {}).pop(paw, None):
            self.mark_changed()

    async def active_agents(self):
        active = []
        for agent in self.agents:
            if agent.last_seen > self.start:
                active.append(agent)
        return active

    async def get_active_agent_by_paw(self, paw):
        return [a for a in await self.active_agents() if a.paw == paw]

    async def get_skipped_abilities_by_agent(self, data_svc):
        abilities_by_agent = await self._get_all_possible_abilities_by_agent(data_svc)
        skipped_abilities = []
        for agent in self.agents:
            agent_skipped = defaultdict(dict)
            agent_executors = agent.executors
            agent_ran = set([link.ability.ability_id for link in self.chain if link.paw == agent.paw and link.finish])
            for ab in abilities_by_agent[agent.paw]['all_abilities']:
                skipped = self._check_reason_skipped(agent=agent, ability=ab, agent_executors=agent_executors,
                                                     op_facts=[f.trait for f in await self.all_facts()],
                                                     state=self.state, agent_ran=agent_ran)
                if skipped:
                    if agent_skipped[skipped['ability_id']]:
                        if agent_skipped[skipped['ability_id']]['reason_id'] > skipped['reason_id']:
                            agent_skipped[skipped['ability_id']] = skipped
                    else:
                        agent_skipped[skipped['ability_id']] = skipped
            skipped_abilities.append({agent.paw: list(agent_skipped.values())})
        return skipped_abilities

    async def get_skipped_steps_by_agent(self, data_svc: BaseService) -> list[dict[str, list[dict]]]:
        """List, for every agent, the profile steps that did not run, with the reason."""
        op_traits = set(f.trait for f in await self.all_facts())
        skipped_steps = []
        for agent in self.agents:
            skipped = []
            for step in self.adversary.steps:
                links = [link for link in self.chain if link.paw == agent.paw and not link.cleanup and
                         link.step_id == step.step_id and (step.step_id or link.ability.ability_id == step.ability_id)]
                if any(link.finish for link in links):
                    continue
                abilities = await data_svc.locate('abilities', match=dict(ability_id=step.ability_id))
                reason = self._check_reason_step_skipped(agent, step, abilities[0], links, op_traits) if abilities else \
                    dict(reason='Ability not found', reason_id=self.Reason.ABILITY.value, ability_id=step.ability_id,
                         ability_name='')
                skipped.append(dict(step_id=step.step_id, **reason))
            skipped_steps.append({agent.paw: skipped})
        return skipped_steps

    async def report(self, file_svc, data_svc, output=False):
        """Describe the whole operation: its settings, facts and progress, the commands of each agent, and what was skipped and why.

        :param file_svc: reads the outputs of the commands
        :param data_svc: gives the abilities, and the objective if the operation has none yet
        :param output: True to add the output of each command
        :return: dict that can be saved as JSON; `steps` has the commands by the paw of the agent
        :raises Exception: whatever went wrong, after it was logged
        """
        try:
            if not self.objective:  # it is set when the operation starts to run
                await self._load_objective(data_svc)
            report = dict(name=self.name, host_group=[a.display for a in self.agents],
                          start=self.start.strftime(self.TIME_FORMAT),
                          steps=[], finish=self.finish, planner=self.planner.name, adversary=self.adversary.display,
                          jitter=self.jitter, objectives=self.objective.display if self.objective else {},
                          progress=self.progress, stopped_because=self.stopped_because,
                          facts=[f.display for f in await self.all_facts()])
            agents_steps = {a.paw: {'steps': []} for a in self.agents}
            for step in self.chain:
                step_report = dict(link_id=step.id,
                                   ability_id=step.ability.ability_id,
                                   command=self.decode_bytes(step.command),
                                   plaintext_command=self.decode_bytes(step.plaintext_command),
                                   delegated=step.decide.strftime(self.TIME_FORMAT),
                                   run=step.finish,
                                   status=step.status,
                                   platform=step.executor.platform,
                                   executor=step.executor.name,
                                   pid=step.pid,
                                   description=step.ability.description,
                                   name=step.ability.name,
                                   attack=dict(tactic=step.ability.tactic,
                                               technique_name=step.ability.technique_name,
                                               technique_id=step.ability.technique_id))
                step_report.update(step.outcome)
                if output and step.output:
                    step_report['output'] = self._read_output(step, file_svc)
                if step.agent_reported_time:
                    step_report['agent_reported_time'] = step.agent_reported_time.strftime(self.TIME_FORMAT)
                agents_steps.setdefault(step.paw, {'steps': []})['steps'].append(step_report)
            report['steps'] = agents_steps
            report['skipped_abilities'] = await self.get_skipped_abilities_by_agent(data_svc)
            report['skipped_steps'] = await self.get_skipped_steps_by_agent(data_svc)
            return report
        except Exception:
            logging.error('Error generating operation report (%s)' % self.name, exc_info=True)
            raise

    async def steps_report(self, data_svc: BaseService) -> dict:
        """The steps of the profile, each with the commands it led to and why the other agents got none."""
        recorded = self.steps_at_start is not None
        steps = [dict(step, step_known='recorded' if recorded else 'derived', runs=[], not_run=[])
                 for step in (self.steps_at_start if recorded else await self._describe_steps(data_svc))]
        links = [link for link in self.chain if not link.cleanup]
        cleanup_links = [link for link in self.chain if link.cleanup]
        cleaners = defaultdict(list)
        for cleanup in cleanup_links:
            for link_id in cleanup.cleans:
                cleaners[link_id].append(cleanup)
        # An older version did not record what a clean-up link cleans
        unclear = set(cleanup.paw for cleanup in cleanup_links if not cleanup.cleans)
        places = self._place_links(links, steps, recorded)
        given = self.given_at_start
        if given is None:
            given = set(fact.unique for fact in self.source.facts) if self.source else set()
        other_runs = []
        for link in links:
            run = dict(self._describe_run(link, places, given),
                       cleanup=self._describe_cleanup(link, cleaners.get(link.id, []), link.paw in unclear))
            if len(places[link.id]) == 1:
                places[link.id][0]['runs'].append(run)
                continue
            for step in places[link.id]:
                step['step_known'] = 'ambiguous'
            note = 'The profile uses this ability more than once. Which step this was is not recorded' if places[link.id] \
                else 'Not from a step of the profile'
            other_runs.append(dict(run, name=link.ability.name, ability_id=link.ability.ability_id, note=note,
                                   attack=self._get_attack_metadata_for_event_log(link.ability)))
        guesses = {} if recorded else await self._guess_reasons(data_svc)
        for step in steps:
            step['detection_counts'] = self._count_detections(step['runs'])
            if step['step_known'] != 'ambiguous':
                paws = set(run['paw'] for run in step['runs'])
                step['not_run'] = [self._describe_missing_run(step, agent, guesses) for agent in self.agents
                                   if agent.paw not in paws]
        runs = [run for step in steps for run in step['runs']] + other_runs
        skipped = [step for step in steps if step['step_known'] != 'ambiguous' and not any(map(self._has_started, step['runs']))]
        return dict(operation=dict(id=self.id, name=self.name, state=self.state, start=self._to_text(self.start),
                                   finish=self.finish),
                    objective=await self._describe_objective(), progress=self.progress, stopped_because=self.stopped_because,
                    summary=dict(steps=len(steps), commands_run=len(list(filter(self._has_started, runs))),
                                 steps_skipped=len(skipped), **self._count_detections(runs)),
                    steps=steps, other_runs=other_runs)

    async def event_logs(self, file_svc, data_svc, output=False):
        # Ignore discarded / high visibility links that did not actually run.
        return [await self._convert_link_to_event_log(step, file_svc, data_svc, output=output) for step in self.chain
                if not step.can_ignore()]

    async def hold(self) -> int:
        """Let no command run until a user lets the operation go on, or approves the command. An operation that has only its
        cleanup left does not wait for the first, so it asks for approval of each cleanup command. Its other commands that no
        agent has fetched are discarded: it has ended, and an agent may have run them.

        :return: The number of commands that were discarded
        """
        for link in self.chain:
            if link.is_open():
                link.status, link.may_have_run = link.states['PAUSE'], True
        if self.is_ended_by_limit() and not await self._has_only_cleanup_left():
            self.stopped_because, self.state = self.limit_reached(), self.states['CLEANUP']
        if not await self.is_finished():
            self.state = self.states['PAUSED']
            return 0
        self.autonomous = False
        discarded = [link for link in self.chain if link.status == link.states['PAUSE'] and not (link.cleanup or link.collect)]
        for link in discarded:
            link.status = link.states['DISCARD']
            self.add_ignored_link(link.id)
        return len(discarded)

    async def cede_control_to_planner(self, services):
        """Let the planner run, then close the operation. An error of the planner ends it like a limit does: it says why, waits
        for a user if it does not close by itself, and cleans up."""
        if self.state not in self.get_finished_states():
            self.stopped_because = ''  # The planner tries again after a restart.
        planner = None
        try:
            planner = await self._get_planning_module(services)
            await self._execute_planner(planner)
        except (Exception, asyncio.CancelledError) as e:
            if asyncio.current_task().cancelling():
                raise  # The operation is cancelled, not something that the planner waited for.
            logging.error('Operation %s: the planner %s failed: %r', self.name, self.planner.name, e, exc_info=True)
            if self.state not in self.get_finished_states():
                self.stopped_because = 'The planner %s failed: %s' % (self.planner.name, self.describe_error(e))
        await self._note_steps_left_out(planner)
        while not await self.is_closeable():
            await asyncio.sleep(10)
        await self.close(services)

    async def _execute_planner(self, planner):
        """Execute the planner until it is done, the operation is stopped or deleted, or a limit ends it, even if the planner waits
        for a step or is paused."""
        execution = asyncio.ensure_future(planner.execute())
        try:
            while not (execution.done() or self._is_over() or self.is_ended_by_limit()):
                await asyncio.wait([execution], timeout=5)
            if execution.done():
                execution.result()  # Raises what the planner raised.
        finally:
            execution.cancel()

    async def run(self, services):
        """Take the operation from its start to its end: load its facts and objective, let the planner work, clean up, close it and save its event log.

        It also goes on with an operation that the server has restored. An error is logged and does not reach the caller. If the operation has not
        ended yet, the error ends it, and `stopped_because` tells why.

        :param services: the services of the server by name
        """
        data_svc = services.get('data_svc')
        try:
            start_error = await self.get_start_error(data_svc)
            if start_error:
                logging.error('Operation %s: %s', self.name, start_error)
                self.stopped_because = start_error
                self.state = self.states['FINISHED']
                self.finish = self.get_current_timestamp()
                await services.get('app_svc').save_state()
                return
            await self._init_source()
            await self._load_objective(data_svc)
            if self.steps_at_start is None and not self.chain:
                self.steps_at_start = await self._describe_steps(data_svc)
            if await self._has_only_cleanup_left():
                await self._wait_for_open_links(cleanup=False)
                if not self.is_deleted:
                    await self._plan_cleanup(services)  # the server may have stopped before all of it was planned
            await self._wait_for_open_links()
            await self.cede_control_to_planner(services)
            await services.get('app_svc').save_state()
            if not self.is_deleted:
                await self.write_event_logs_to_disk(services.get('file_svc'), data_svc, output=True)
        except Exception as e:
            logging.error(e, exc_info=True)
            if not self.finish:  # Nothing goes on with this operation any more.
                self.stopped_because = self.stopped_because or 'The operation failed: %s' % self.describe_error(e)
                self.state = self.states['FINISHED']
                self.finish = self.get_current_timestamp()
                await services.get('app_svc').save_state()

    async def _describe_steps(self, data_svc):
        """The steps of the profile with the names of their abilities, which can be changed or deleted later."""
        abilities = {ability.ability_id: ability for ability in
                     await data_svc.locate('abilities', match=dict(ability_id=tuple(self.adversary.ability_ids)))}
        steps = []
        for step in self.adversary.steps:
            ability = abilities.get(step.ability_id)
            steps.append(dict(step_id=step.step_id, position=step.position, group=step.group, ability_id=step.ability_id,
                              name=ability.name if ability else None,
                              attack=self._get_attack_metadata_for_event_log(ability) if ability else
                              dict(tactic=None, technique_name=None, technique_id=None),
                              values=deepcopy(step.values)))
        return steps

    def _place_links(self, links, steps, recorded):
        """Get the steps that each link may come from, by link id. A link of an older version does not name its step."""
        by_key, by_ability = {}, defaultdict(list)
        for step in steps:
            by_key[self._step_key(step['step_id'], step['ability_id'])] = [step]
            by_ability[step['ability_id']].append(step)
        return {link.id: by_key.get(self._step_key(link.step_id, link.ability.ability_id), []) if recorded or link.step_id
                else by_ability.get(link.ability.ability_id, []) for link in links}

    def _describe_run(self, link, places, given):
        """One command on one agent, as the steps report shows it."""
        state = link.result_state(self._has_ended())
        why_skipped = 'outside_limits' if link.refused not in ('', STOPPED) else 'stopped_early'
        return dict(link_id=link.id, paw=link.paw, host=link.host,
                    result=dict(state=state, status=link.status, exit_code=link.exit_code,
                                reason=link.fail_reason or (why_skipped if state == 'skipped' else None)),
                    times=dict(planned=self._to_text(link.decide), collected=self._to_text(link.collect),
                               started_on_host=self._to_text(link.agent_reported_time), finished=link.finish),
                    decision=link.decision,
                    values=[self._describe_value(fact, link, places, given) for fact in link.used],
                    found=[dict(name=fact.trait, value=fact.value) for fact in link.facts],
                    detection=link.detection,
                    detection_history=list(reversed(link.detections[:-1])))

    def _describe_value(self, fact, link, places, given):
        """A value that a command used, and where it came from (None if that is not recorded).

        A command gets the facts of the stored source. An operation has its own copy of that source and marks
        only the facts of the copy as seeded, so the origin alone does not tell that a value was given at the start.
        """
        origins = {OriginType.SEEDED: 'start', OriginType.IMPORTED: 'imported', OriginType.USER: 'user', OriginType.LEARNED: 'step'}
        if link.is_step_value(fact):
            origin = 'profile'
        elif fact.source != self.id and fact.unique in given:
            origin = 'start'
        else:
            origin = origins.get(fact.origin_type)
        value = {'name': fact.trait, 'value': fact.value, 'from': origin}
        if origin == 'step':
            found_by = fact.links[0] if fact.links else None
            steps = places.get(found_by, [])
            value.update(step_id=steps[0]['step_id'] if len(steps) == 1 else None, link_id=found_by)
        return value

    def _describe_cleanup(self, link, cleaners, is_unclear):
        """How far the clean-up of a command got. The server does not check that it worked."""
        states = set(cleanup.result_state(self._has_ended()) for cleanup in cleaners)
        if link.refused or (not cleaners and not any(link.executor.cleanup)):
            state = 'not_needed'
        elif not cleaners and is_unclear:
            state = 'not_known'
        elif not cleaners:
            state = 'not_tried' if self._has_ended() else 'waiting'
        elif states & {'failed', 'timed_out'}:
            state = 'failed'
        elif states == {'worked'}:
            state = 'done_not_checked'
        elif states & {'running', 'queued', 'waiting'}:
            state = 'waiting'
        else:
            state = 'not_known' if states & {'no_answer', 'agent_lost'} else 'not_tried'
        return dict(state=state, link_ids=[cleanup.id for cleanup in cleaners])

    def _describe_missing_run(self, step, agent, guesses):
        """Why a step gave an agent no command. `recorded` is false if the reason is worked out now."""
        key = self._step_key(step['step_id'], step['ability_id'])
        entry = dict(paw=agent.paw, host=agent.host, recorded=True, first_at=None, last_at=None)
        note = (self.step_notes or {}).get(key, {}).get(agent.paw)
        if note:
            return dict(entry, **note)
        if (agent.paw, key) in guesses:
            code, text = guesses[(agent.paw, key)]
            return dict(entry, code=code, text=text, recorded=False)
        if self._has_ended():
            return dict(entry, code='stopped_early', text='The operation ended before this step', recorded=False)
        return dict(entry, code='not_yet', text='No command yet')

    async def _guess_reasons(self, data_svc):
        """For operations of an older version, which did not record why a step gave an agent no command."""
        codes = {self.Reason.PLATFORM: 'wrong_platform', self.Reason.EXECUTOR: 'wrong_platform',
                 self.Reason.PRIVILEGE: 'no_rights', self.Reason.FACT_DEPENDENCY: 'value_missing',
                 self.Reason.STEP_VALUE: 'value_missing', self.Reason.UNTRUSTED: 'agent_lost',
                 self.Reason.ABILITY: 'ability_not_found', self.Reason.SINGLETON: 'already_done',
                 self.Reason.OUTSIDE_LIMITS: 'outside_limits'}
        unknown = {self.Reason.OTHER.value: 'The reason is not recorded'}
        return {(paw, self._step_key(entry['step_id'], entry['ability_id'])):
                (codes.get(self.Reason(entry['reason_id'])), unknown.get(entry['reason_id'], entry['reason']))
                for skipped in await self.get_skipped_steps_by_agent(data_svc) for paw, entries in skipped.items()
                for entry in entries if entry['reason_id'] != self.Reason.OP_RUNNING.value}

    async def _describe_objective(self):
        """The objective, with the number of facts that meet each goal."""
        if not self.objective:
            return None
        objective, facts = self.objective.display, await self.all_facts()
        for goal, entry in zip(self.objective.goals, objective['goals']):
            entry['found'] = len([fact for fact in facts if self._meets(goal, fact)])
        return objective

    @staticmethod
    def _meets(goal, fact):
        """Tell if one fact meets a goal. A text and a number cannot be compared, so such a fact does not."""
        try:
            return Goal(goal.target, goal.value, 1, goal.operator).satisfied([fact])
        except TypeError:
            return False

    def _has_ended(self):
        """True if the operation is finished or ran out of time, so that nothing more can come of its links."""
        return self.state in [self.states['FINISHED'], self.states['OUT_OF_TIME']]

    @staticmethod
    def _has_started(run):
        """True if an agent collected the command of run, an entry made by _describe_run(), or if the command has a result."""
        return bool(run['times']['collected'] or run['times']['finished'])

    def _count_detections(self, runs):
        """Count the marks of the commands that started. No mark counts as unknown, never as not detected."""
        states = [run['detection']['state'] if run['detection'] else 'unknown' for run in runs if self._has_started(run)]
        return {state: states.count(state) for state in ('detected', 'not_detected', 'unknown')}

    def _to_text(self, moment):
        """Write moment, a datetime, in the time format of the reports. None stays None."""
        return moment.strftime(self.TIME_FORMAT) if moment else None

    async def _note_steps_left_out(self, planner):
        """Record why the planner ended, for each step and agent that has neither a command nor another reason."""
        code = 'stopped_early'
        if self.stopped_because and self.state not in self.get_finished_states():
            text = self.stopped_because
        elif getattr(planner, 'stopping_conditions', None) and getattr(planner, 'stopping_condition_met', False):
            text = 'A stop condition of the planner was met'
        elif self.state in self.get_finished_states():
            text = 'The operation was ended'
        elif self.objective and self.objective.completed(await self.all_facts()):
            text = 'The goals of the objective were reached'
        elif self.limit_reached():
            code, text = 'outside_limits', self.limit_reached()
        else:
            text = 'The planner ended before this step'
        tried = set((self._step_key(link.step_id, link.ability.ability_id), link.paw) for link in self.chain if not link.cleanup)
        for step in self.adversary.steps:
            key = self._step_key(step.step_id, step.ability_id)
            for agent in self.agents:
                if (key, agent.paw) not in tried and agent.paw not in (self.step_notes or {}).get(key, {}):
                    self.note_step(step.step_id, step.ability_id, agent.paw, code, text)

    @staticmethod
    def _step_key(step_id, ability_id):
        """One text for each step. The words keep a step id apart from an ability id with the same text."""
        return 'step:%s' % step_id if step_id else 'ability:%s' % ability_id

    async def _wait_for_open_links(self, cleanup=True):
        """Wait for the commands that the operation had already given or planned when the server stopped. A planner plans a
        command again as long as it has not ended. The result of one that ended while there was no server can be lost. So this
        command counts as timed out when its agent was deleted, or has called again, and has sent no result for a while. One that does not
        call any more loses its trust, and nothing of it is awaited then. An operation that was paused also waits for the
        user, because one without a command left would start its cleanup. An operation that has ended does not wait for an
        agent that was deleted. One that runs does, because its planner would plan the command again. With cleanup=False it
        does not wait for cleanup commands."""
        open_links = [link for link in self.chain if not link.finish and (cleanup or not link.cleanup)]
        cut_off = {link.id for link in open_links if link.is_finished()}  # the server stopped while it read their output
        waited = dict.fromkeys((link.id for link in open_links), 0)
        last_calls = {agent.paw: agent.last_seen for agent in self.agents}
        only_cleanup_left = await self._has_only_cleanup_left()
        while not self.is_deleted and (await self._has_only_cleanup_left() if only_cleanup_left else not await self.is_finished()):
            stored = {agent.paw: agent for agent in await BaseService.get_service('data_svc').locate('agents')}
            trusted = {agent.paw for agent in self.agents if agent.trusted}
            if only_cleanup_left:  # the operation still trusts an agent that was deleted, also when it is back as a new one
                trusted &= {paw for paw, agent in stored.items() if agent.trusted}
            open_links = [link for link in open_links if not (link.finish or link.can_ignore()) and link.paw in trusted and
                          (link.cleanup or not self.is_ended_by_limit())]
            if not open_links and not (self.chain and self.state == self.states['PAUSED']):
                return
            for link in open_links:
                if not link.collect or (link.is_finished() and link.id not in cut_off):
                    continue  # The agent has not got it yet, or its output is being read.
                longest = int(link.executor.timeout or 0) + RESULT_DELAY
                if link.cleanup:  # The cleanup has a time limit of its own, also when one of its commands may take longer.
                    longest = min(longest, self.base_timeout + self.link_timeout)
                if waited[link.id] >= longest:
                    logging.warning('Operation %s: agent %s has sent no result for link %s since the server started.', self.name, link.paw, link.id)
                    link.set_result(link.states['TIMEOUT'], link.exit_code)
                    link.finish = self.get_current_timestamp()
                elif link.id in cut_off or link.paw not in stored or \
                        stored[link.paw].last_seen > last_calls.setdefault(link.paw, stored[link.paw].last_seen):
                    waited[link.id] += 5
            await asyncio.sleep(5)

    async def write_event_logs_to_disk(self, file_svc, data_svc, output=False):
        """Save the event log of the operation as JSON, in the folder event_logs of the setting `reports_dir`. LOG_FILE is the name of the file.

        :param file_svc: writes the file, and reads the outputs of the commands
        :param data_svc: is passed on to event_logs()
        :param output: True to add the output of each command
        """
        event_logs = await self.event_logs(file_svc, data_svc, output=output)
        event_logs_dir = await file_svc.create_exfil_sub_directory('%s/event_logs' % self.get_config('reports_dir'))
        file_name = self.LOG_FILE % self.id
        await self._write_logs_to_disk(event_logs, file_name, event_logs_dir, file_svc)
        logging.debug('Wrote event logs for operation %s to disk at %s/%s' % (self.name, event_logs_dir, file_name))

    async def _write_logs_to_disk(self, logs, file_name, dest_dir, file_svc):
        logs_dumps = json.dumps(logs) + os.linesep
        await file_svc.save_file(file_name, logs_dumps.encode(), dest_dir, encrypt=False)

    async def _load_objective(self, data_svc):
        """Give the operation its own copy of the objective of its adversary. One that it has already, as after a restart, stays.

        :param data_svc: data service that holds the objectives
        """
        if not self.objective:  # A resumed operation keeps its own copy, with its progress and its limits.
            self.objective = deepcopy(await self._find_objective(data_svc))
            if self.objective:
                self.objective.mark_changed()  # it is new here, however long the server knows the one it is a copy of

    async def _find_objective(self, data_svc):
        """Look up the objective that the adversary names. If the default objective is not stored by its id, the one named 'default' counts.

        :param data_svc: data service that holds the objectives
        :return: the stored objective, or None if there is none
        """
        found = await data_svc.locate('objectives', match=dict(id=self.adversary.objective))
        if not found and self.adversary.objective == DEFAULT_OBJECTIVE_ID:
            found = await data_svc.locate('objectives', match=dict(name='default'))
        return found[0] if found else None

    async def _convert_link_to_event_log(self, link, file_svc, data_svc, output=False):
        """Describe one link for the event log, with its times, its result, its agent, ability, operation and ATT&CK technique.

        :param link: link of this operation
        :param file_svc: file service that reads the output of the link
        :param data_svc: data service that holds the agents
        :param output: True adds the output of the command, if there is one
        :return: dictionary of values that can be written as JSON
        """
        event_dict = dict(link_id=link.id,
                          command=self.decode_bytes(link.command),
                          plaintext_command=self.decode_bytes(link.plaintext_command),
                          delegated_timestamp=link.decide.strftime(self.TIME_FORMAT),
                          collected_timestamp=link.collect.strftime(self.TIME_FORMAT) if link.collect else None,
                          finished_timestamp=link.finish,
                          status=link.status,
                          platform=link.executor.platform,
                          executor=link.executor.name,
                          pid=link.pid,
                          agent_metadata=await self._get_agent_info_for_event_log(link.paw, data_svc),
                          ability_metadata=self._get_ability_metadata_for_event_log(link.ability),
                          operation_metadata=self._get_operation_metadata_for_event_log(),
                          attack_metadata=self._get_attack_metadata_for_event_log(link.ability),
                          **link.outcome)
        if output and link.output:
            event_dict['output'] = self._read_output(link, file_svc)
        if link.agent_reported_time:
            event_dict['agent_reported_time'] = link.agent_reported_time.strftime(self.TIME_FORMAT)
        return event_dict

    def _read_output(self, link, file_svc):
        """The saved output of a link, each text on one line. It is empty if its file is gone."""
        try:
            results = json.loads(self.decode_bytes(file_svc.read_result_file(link.unique)))
        except FileNotFoundError as e:
            logging.warning('Operation %s: the output of link %s is shown as empty: %s', self.name, link.id, e)
            return dict(stdout='', stderr='', exit_code='')
        if not isinstance(results, dict):
            return results
        return {name: value.replace('\r\n', '').replace('\n', '') if isinstance(value, str) else value
                for name, value in results.items()}

    async def _init_source(self):
        """Put the facts and relationships of the operation's fact source into the knowledge service, and mark the facts given at the start as seeded.

        Does nothing without a source, if the stored source belongs to the other team, or if a start before has stored them already.
        If the source was deleted meanwhile, what the operation has of it gets the access of the operation.
        """
        # seed knowledge_svc with source facts
        if self.source:
            knowledge_svc_handle = BaseService.get_service('knowledge_svc')
            stored = await BaseService.get_service('data_svc').locate('sources', match=dict(id=self.source.id))
            if any(source.belongs_to_other_team(self.access) for source in stored):
                return  # what is stored by this id belongs to the other team, see all_facts()
            if not stored:
                # the fact source was deleted: what is left of it belongs to the operation
                for item in (*self.source.facts, *self.source.relationships):
                    item.access = self.access
            if self.has_stored_given and not self.has_own_relationships:
                return  # they are in the store since the first start, as the users have left them
            for f in self.source.facts:
                if self.given_at_start is None or f.unique in self.given_at_start:
                    f.origin_type = OriginType.SEEDED
                f.source = self.source.id
                await knowledge_svc_handle.add_fact(f)
            for r in self.source.relationships:
                r.origin = self.source.id
                r.source = self._resolve_fact(r.source, self.source.facts)
                r.target = self._resolve_fact(r.target, self.source.facts)
                await knowledge_svc_handle.add_relationship(r)
            self.has_stored_given, self.has_own_relationships = True, False

    @staticmethod
    def _resolve_fact(fact, fact_list):
        """Resolve a relationship fact stub (trait-only) against the source's full fact list.

        When relationships in a fact source are defined with only a trait reference (no value),
        the matching fact from the source's fact list is returned so the relationship carries real
        values.  If the fact already has a value, or no match is found, the original is returned.  An operation
        saved before 5.4.0 may have a relationship without a target.
        """
        if fact is not None and fact.value is None:
            for candidate in fact_list:
                if candidate.trait == fact.trait:
                    return candidate
        return fact

    async def _plan_cleanup(self, services):
        """-> The number of cleanup commands that have not ended"""
        for member in self.agents:
            for link in await services.get('planning_svc').get_cleanup_links(self, member):
                self.add_link(link)
        cleanup_count = sum(1 for link in self.chain if link.cleanup and not (link.finish or link.can_ignore()))
        if cleanup_count:
            self.state = self.states['CLEANUP']
        return cleanup_count

    async def _cleanup_operation(self, services):
        """Plan the clean-up commands and wait until they have ended. If that takes too long, the state becomes 'out_of_time'.

        :param services: services of the server by name; planning_svc makes the clean-up links
        """
        cleanup_count = await self._plan_cleanup(services)
        if cleanup_count:
            logging.debug(f'Starting cleanup for operation {self.id}')
            await self._safely_handle_cleanup(cleanup_count)
            logging.debug(f'Completed cleanup for operation {self.id}')

    async def _safely_handle_cleanup(self, cleanup_link_count):
        try:
            await asyncio.wait_for(self.wait_for_completion(),
                                   timeout=self.base_timeout + self.link_timeout * cleanup_link_count)
        except asyncio.TimeoutError:
            logging.warning(f"[OPERATION] - unable to close {self.name} cleanly due to timeout. Forcibly terminating.")
            self.state = self.states['OUT_OF_TIME']

    async def _get_planning_module(self, services):
        planning_module = import_module(self.planner.module)
        return planning_module.LogicalPlanner(self, services.get('planning_svc'), **self.planner.params,
                                              stopping_conditions=self.planner.stopping_conditions)

    async def _save_new_source(self, services):
        """Save the facts and relationships that the links found as a fact source with the name of the operation, for use in later operations.

        The source that this operation saved before is updated; without one, or if it was deleted, a new id is made and kept in saved_source_id.
        Relationships with a value that a step of the profile gave are left out.

        :param services: services of the server by name; uses data_svc and rest_svc
        """
        def fact_to_dict(f):
            if f:
                return dict(trait=f.trait, value=f.value, score=f.score)
        # update the source that this operation has saved earlier, if it is still there; other sources of the same name
        # are left alone
        saved = await services.get('data_svc').locate('sources', match=dict(id=self.saved_source_id))
        if not saved:
            self.saved_source_id = str(uuid.uuid4())
        data = dict(
            id=self.saved_source_id,
            name=self.name,
            facts=[fact_to_dict(f) for link in self.chain for f in link.facts],
            relationships=[dict(source=fact_to_dict(r.source), edge=r.edge,
                                target=fact_to_dict(r.target), score=r.score)
                           for link in self.chain for r in link.relationships
                           if not any(fact and link.is_step_value(fact) for fact in (r.source, r.target))]
        )
        access = saved[0].access if saved else self.access
        await services.get('rest_svc').persist_source(dict(access=[access]), data)

    def _remember_agents(self, paws):
        """Keep the agents whose paw is in paws in agents_used, so that their details stay known when they leave the operation."""
        self.agents_used = {**self.agents_used, **{agent.paw: agent for agent in self.agents if agent.paw in paws}}

    async def update_operation_agents(self, services):
        """Take the agents of the group from the server. An agent that is not among them any more stays as long as the
        operation waits for one of its commands."""
        self._remember_agents({link.paw for link in self.chain})  # An older version did not do it with each link.
        known = self.agents
        agents = await services.get('rest_svc').construct_agents_for_group(self.group, access=self.access)
        paws = {agent.paw for agent in agents}
        self.agents = agents + [agent for agent in known if agent.paw not in paws and agent.trusted and
                                await self._unfinished_links_for_agent(agent.paw)]
        for agent in self.agents:
            if not any(agent is other for other in known):
                agent.mark_changed()  # it is new here, however long the server knows it

    async def _unfinished_links_for_agent(self, paw):
        return [link for link in self.chain if link.paw == paw and not link.finish and not link.can_ignore()]

    async def _get_all_possible_abilities_by_agent(self, data_svc):
        """Collect the abilities that each agent of the operation could have run: those of the profile, and those of its links that came from elsewhere.

        :param data_svc: data service that holds the abilities
        :return: {paw: {'all_abilities': list of abilities}}; an ability can be in a list more than once
        """
        abilities = [ab for ab_id in self.adversary.ability_ids
                     for ab in await data_svc.locate('abilities', match=dict(ability_id=ab_id))]
        abilities_by_agent = {a.paw: {'all_abilities': list(abilities)} for a in self.agents}
        for link in self.chain:
            if link.ability.ability_id not in self.adversary.ability_ids:
                matching_abilities = await data_svc.locate('abilities', match=dict(ability_id=link.ability.ability_id))
                entry = abilities_by_agent.get(link.paw)
                if entry:
                    entry['all_abilities'].extend(matching_abilities)
        return abilities_by_agent

    def _find_note(self, agent, ability, step=None):
        """The recorded reason why the step or, without one, a step with this ability gave the agent no command."""
        if not self.step_notes:
            return None
        steps = [step] if step else [step for step in self.adversary.steps if step.ability_id == ability.ability_id]
        notes = [self.step_notes.get(self._step_key(step.step_id, step.ability_id), {}).get(agent.paw) for step in steps]
        return next(filter(None, notes), None)

    def _check_reason_skipped(self, agent, ability, op_facts, state, agent_executors, agent_ran, links=None, step=None):
        """Find out why an agent has no result for an ability. Of several reasons, the first in the order of the checks counts.

        :param agent: agent of the operation
        :param ability: ability that the agent was to run
        :param op_facts: names of the facts (traits) that commands can use
        :param state: state of the operation, for example 'finished'
        :param agent_executors: names of the executors that the agent has
        :param agent_ran: ids of the abilities that the agent has finished
        :param links: links to look for the ability in; None for all of the operation
        :param step: step of the profile whose recorded reason counts; None for any step with this ability
        :return: dictionary with reason, reason_id (see Reason), ability_id and ability_name; None if the agent ran the ability
        """
        if ability.ability_id in agent_ran:
            return
        note = self._find_note(agent, ability, step)

        valid_executors = ability.find_executors(agent_executors, agent.platform)

        fact_dependency_fulfilled = False
        for executor in valid_executors:
            facts = re.findall(BasePlanningService.re_variable, executor.test) if executor.command else []
            if not facts or all(fact in op_facts for fact in facts):
                fact_dependency_fulfilled = True
        associated_links = set([link.id for link in (self.chain if links is None else links) if link.paw == agent.paw
                                and link.ability.ability_id == ability.ability_id])

        if agent.platform == 'unknown':
            return dict(reason='Platform not available', reason_id=self.Reason.PLATFORM.value,
                        ability_id=ability.ability_id, ability_name=ability.name)
        elif not valid_executors:
            return dict(reason='Mismatched ability platform and executor', reason_id=self.Reason.EXECUTOR.value,
                        ability_id=ability.ability_id, ability_name=ability.name)
        elif not agent.privileged_to_run(ability):
            return dict(reason='Ability privilege not fulfilled', reason_id=self.Reason.PRIVILEGE.value,
                        ability_id=ability.ability_id, ability_name=ability.name)
        elif not fact_dependency_fulfilled and (not note or note['code'] in ('value_missing', 'value_blocked')):
            return dict(reason='Fact dependency not fulfilled', reason_id=self.Reason.FACT_DEPENDENCY.value,
                        ability_id=ability.ability_id, ability_name=ability.name)
        elif not set(associated_links).isdisjoint(self.ignored_links):
            refused = next((link.refused for link in self.chain if link.id in associated_links and link.refused), '')
            return dict(reason=refused or 'Link ignored - highly visible or discarded link',
                        reason_id=(self.Reason.OUTSIDE_LIMITS if refused not in ('', STOPPED) else self.Reason.LINK_IGNORED).value,
                        ability_id=ability.ability_id, ability_name=ability.name)
        elif not agent.trusted:
            return dict(reason='Agent not trusted', reason_id=self.Reason.UNTRUSTED.value,
                        ability_id=ability.ability_id, ability_name=ability.name)
        elif state != 'finished':
            return dict(reason='Operation not completed', reason_id=self.Reason.OP_RUNNING.value,
                        ability_id=ability.ability_id, ability_name=ability.name)
        elif note and note['code'] != 'outside_limits':
            return dict(reason=note['text'], reason_id=self.Reason.OTHER.value,
                        ability_id=ability.ability_id, ability_name=ability.name)
        elif self.stopped_because:
            return dict(reason=self.stopped_because, reason_id=self.Reason.OUTSIDE_LIMITS.value,
                        ability_id=ability.ability_id, ability_name=ability.name)
        else:
            return dict(reason='Other', reason_id=self.Reason.OTHER.value,
                        ability_id=ability.ability_id, ability_name=ability.name)

    def _check_reason_step_skipped(self, agent, step, ability, links, op_traits):
        """Find out why an agent has no result for a step of the profile. Adds to _check_reason_skipped() the reasons that only a step can have.

        These are a step without a value for the platform of the agent, and a singleton ability that has run already.

        :param agent: agent of the operation
        :param step: step of the profile, with its values by platform
        :param ability: ability of the step
        :param links: links that the agent got for this step
        :param op_traits: set with the names of all facts of the operation
        :return: dictionary with reason, reason_id (see Reason), ability_id and ability_name
        """
        given = set(value['trait'] for value in step.values.get(agent.platform, []))
        other = set(value['trait'] for values in step.values.values() for value in values) - given
        variables = [variable for executor in ability.find_executors(agent.executors, agent.platform) if executor.command
                     for variable in re.findall(BasePlanningService.re_variable, executor.test)]
        # Variables with a limit, #{trait[filters(...)]}, and the ones that Caldera fills in are not missing.
        reserved = [*Agent.RESERVED.values(), *Link.RESERVED.values()]
        known = [variable for variable in variables
                 if variable.split('[')[0] in (op_traits - other) | given or variable.startswith(('app.', 'payload:')) or
                 '#{%s}' % variable in reserved]
        reason = self._check_reason_skipped(agent=agent, ability=ability, op_facts=known, state=self.state,
                                            agent_executors=agent.executors, agent_ran=(), links=links, step=step)
        missing = sorted(other.intersection(variable.split('[')[0] for variable in variables))
        if reason['reason_id'] == self.Reason.FACT_DEPENDENCY.value and missing:
            reason.update(reason='The step has no value for %s on %s' % (', '.join(missing), agent.platform),
                          reason_id=self.Reason.STEP_VALUE.value)
        elif reason['reason_id'] in (self.Reason.OP_RUNNING.value, self.Reason.OTHER.value) and \
                self._singleton_ran(ability, step.values.get(agent.platform, [])):
            reason.update(reason='Singleton ability - the command already ran once in this operation',
                          reason_id=self.Reason.SINGLETON.value)
        return reason

    def _singleton_ran(self, ability, values):
        """True if a link ran this singleton ability with nothing that differs from the given step values."""
        given = {value['trait']: str(value['value']) for value in values}
        return ability.singleton and any(
            link.ability.ability_id == ability.ability_id and link.status == link.states['SUCCESS'] and link.finish and
            not link.cleanup and all(str(fact.value) == given.get(fact.trait, str(fact.value)) for fact in link.used)
            for link in self.chain)

    def _get_operation_metadata_for_event_log(self):
        return dict(operation_name=self.name,
                    operation_start=self.start.strftime(self.TIME_FORMAT),
                    operation_adversary=self.adversary.name)

    def _emit_state_change_event(self, from_state, to_state):
        """Tell the listeners of the event service that the state of the operation has changed.

        :param from_state: state before
        :param to_state: state now
        :return: the task that sends the event; nobody has to wait for it
        """
        event_svc = BaseService.get_service('event_svc')

        return run_in_background(
            event_svc.fire_event(
                exchange=Operation.EVENT_EXCHANGE,
                queue=Operation.EVENT_QUEUE_STATE_CHANGED,
                op=self.id,
                from_state=from_state,
                to_state=to_state
            ),
            'The event about the state of operation %s' % self.id
        )

    @staticmethod
    def _get_ability_metadata_for_event_log(ability):
        return dict(ability_id=ability.ability_id,
                    ability_name=ability.name,
                    ability_description=ability.description)

    @staticmethod
    def _get_attack_metadata_for_event_log(ability):
        return dict(tactic=ability.tactic,
                    technique_name=ability.technique_name,
                    technique_id=ability.technique_id)

    async def _get_agent_info_for_event_log(self, agent_paw, data_svc):
        """Describe the agent of a link for the event log.

        :param agent_paw: paw of the agent
        :param data_svc: data service that holds the agents; for a deleted one the copy in the operation is used
        :return: dictionary with the details of the agent, empty if neither of them knows it
        """
        agent_search_results = await data_svc.locate('agents', match=dict(paw=agent_paw))
        if not agent_search_results:
            # The agent was deleted: the operation keeps its own copy of it, with the details it recorded.
            agent_search_results = [agent for agent in self.agents if agent.paw == agent_paw]
        if not agent_search_results:
            return {}
        else:
            # We expect only one agent per paw.
            agent = agent_search_results[0]
            return dict(paw=agent.paw,
                        group=agent.group,
                        architecture=agent.architecture,
                        username=agent.username,
                        location=agent.location,
                        pid=agent.pid,
                        ppid=agent.ppid,
                        privilege=agent.privilege,
                        host=agent.host,
                        contact=agent.contact,
                        created=agent.created.strftime(BaseObject.TIME_FORMAT))

    class Reason(Enum):
        """Why an agent did not run an ability or a step of the profile. The reports show the number as `reason_id`."""

        PLATFORM = 0
        EXECUTOR = 1
        PRIVILEGE = 2
        FACT_DEPENDENCY = 3
        LINK_IGNORED = 4
        UNTRUSTED = 5
        OP_RUNNING = 6
        OTHER = 7
        ABILITY = 8
        STEP_VALUE = 9
        SINGLETON = 10
        OUTSIDE_LIMITS = 11  # 8 to 10 are taken by the reasons for profile steps.

    class States(Enum):
        RUNNING = 'running'
        RUN_ONE_LINK = 'run_one_link'
        PAUSED = 'paused'
        OUT_OF_TIME = 'out_of_time'
        FINISHED = 'finished'
        CLEANUP = 'cleanup'
