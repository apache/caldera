import asyncio
import json
import logging
import math
import os
import re
import uuid
from collections import defaultdict
from copy import deepcopy
from datetime import datetime, timezone
from enum import Enum
from importlib import import_module

import marshmallow as ma

from app.objects.c_adversary import AdversarySchema, DEFAULT_OBJECTIVE_ID
from app.objects.c_agent import AgentSchema
from app.objects.c_source import SourceSchema
from app.objects.c_planner import PlannerSchema
from app.objects.c_objective import LimitsSchema, ObjectiveSchema
from app.objects.secondclass.c_fact import FactSchema, OriginType
from app.objects.secondclass.c_link import Link
from app.objects.interfaces.i_object import FirstClassObjectInterface
from app.utility.base_object import BaseObject
from app.utility.base_planning_svc import BasePlanningService
from app.utility.base_service import BaseService

NO_PREVIOUS_STATE = object()


class InvalidOperationStateError(Exception):
    pass


class OperationOutputRequestSchema(ma.Schema):
    enable_agent_output = ma.fields.Boolean(dump_default=False)


class OperationSchema(ma.Schema):

    class Meta:
        unknown = ma.EXCLUDE

    id = ma.fields.String()
    name = ma.fields.String(required=True)
    host_group = ma.fields.List(ma.fields.Nested(AgentSchema()), attribute='agents', dump_only=True)
    adversary = ma.fields.Nested(AdversarySchema())
    jitter = ma.fields.String()
    planner = ma.fields.Nested(PlannerSchema())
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
    EVENT_EXCHANGE = 'operation'
    EVENT_QUEUE_STATE_CHANGED = 'state_changed'
    EVENT_QUEUE_COMPLETED = 'completed'

    schema = OperationSchema()

    stopped_because = ''  # The limit or the error that ended the operation. Class default, for restored operations.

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

    @property
    def progress(self) -> dict:
        """What was used of the limits and, for each goal in the order of the objective, the facts that met it."""
        proof = FactSchema(many=True, only=['trait', 'value', 'source', 'links', 'collected_by'])
        return dict(steps_used=self.steps_used, minutes_used=self.minutes_used,
                    goals=[dict(target=goal.target, achieved=goal.achieved, facts=proof.dump(goal.met_by))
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
        existing = self.retrieve(ram['operations'], self.unique)
        if not existing:
            ram['operations'].append(self)
            return self.retrieve(ram['operations'], self.unique)
        existing.update('state', self.state)
        existing.update('autonomous', self.autonomous)
        existing.update('obfuscator', self.obfuscator)
        return existing

    def set_start_details(self):
        self.id = self.id if self.id else str(uuid.uuid4())
        self.start = datetime.now(timezone.utc)

    def add_link(self, link):
        self.chain.append(link)

    def has_link(self, link_id):
        return any(lnk.id == link_id for lnk in self.potential_links + self.chain)

    def update_untrusted_agents(self, agent):
        if not agent.trusted and agent in self.agents:
            self.untrusted_agents.add(agent.paw)

    async def all_facts(self):
        knowledge_svc_handle = BaseService.get_service('knowledge_svc')
        data_svc_handle = BaseService.get_service('data_svc')
        seeded_facts = []
        if self.source:
            seeded_facts = await data_svc_handle.get_facts_from_source(self.source.id)
            seeded_facts = [f for f in seeded_facts if f.score > 0]
        learned_facts = await knowledge_svc_handle.get_facts(criteria=dict(source=self.id))
        learned_facts = [f for f in learned_facts if f.score > 0]
        return seeded_facts + learned_facts

    async def has_fact(self, trait, value):
        for f in await self.all_facts():
            if f.trait == trait and f.value == value:
                return True
        return False

    async def all_relationships(self):
        knowledge_svc_handle = BaseService.get_service('knowledge_svc')
        seeded_relationships = []
        if self.source:
            seeded_relationships = await knowledge_svc_handle.get_relationships(criteria=dict(origin=self.source.id))
        learned_relationships = await knowledge_svc_handle.get_relationships(criteria=dict(origin=self.id))
        return seeded_relationships + learned_relationships

    def ran_ability_id(self, ability_id):
        return ability_id in [link.ability.ability_id for link in self.chain if link.finish]

    async def apply(self, link):
        while self.state != self.states['RUNNING']:
            if self.state == self.states['RUN_ONE_LINK']:
                self.add_link(link)
                self.state = self.states['PAUSED']
                return link.id
            else:
                await asyncio.sleep(15)
        self.add_link(link)
        return link.id

    def limit_reached(self) -> str:
        """Tell which limit of the objective is reached; empty if none is. Limits that cannot be read allow no new steps."""
        limits = self.objective.limits if self.objective else {}
        if limits is None:
            return 'The objective "%s" cannot be read, so its limits are not known.' % self.objective.name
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
        limit is discarded with the reason."""
        reason = '' if link.cleanup else self.limit_reached()
        if reason:
            link.refused = reason
            link.status = link.states['DISCARD']
            self.add_ignored_link(link.id)
        return not reason

    def get_refusal(self, link: Link) -> str:
        """Tell why a link that somebody wants to add is refused; empty if it is not."""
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
            return 'The operation did not start: the limits of the objective "%s" cannot be read.' % objective.name
        return ''

    async def close(self, services):
        if self.state not in self.get_finished_states() and not await self._is_objective_completed():
            self.stopped_because = self.limit_reached()
        for link in self.chain:
            if not link.collect and link.status in (link.states['EXECUTE'], link.states['PAUSE']):
                self.allows_link(link)
        await self._cleanup_operation(services)
        await self._is_objective_completed()  # Facts of the last steps may have come in since.
        await self._save_new_source(services)
        await services.get('event_svc').fire_event(
            exchange=Operation.EVENT_EXCHANGE,
            queue=Operation.EVENT_QUEUE_COMPLETED,
            op=self.id
        )

        if self.state not in [self.states['FINISHED'], self.states['OUT_OF_TIME']]:
            self.state = self.states['FINISHED']
        self.finish = self.get_current_timestamp()

    async def wait_for_completion(self):
        for member in self.agents:
            if not member.trusted:
                for link in await self._unfinished_links_for_agent(member.paw):
                    link.status = link.states['UNTRUSTED']
                continue
            while len(await self._unfinished_links_for_agent(member.paw)) > 0:
                await asyncio.sleep(3)
                if not member.trusted:
                    break

    async def wait_for_links_completion(self, link_ids):
        """
        Wait for started links to be completed
        :param link_ids:
        :return: None
        """
        for link_id in link_ids:
            link = [link for link in self.chain if link.id == link_id][0]
            if link.can_ignore():
                self.add_ignored_link(link.id)
            member = [member for member in self.agents if member.paw == link.paw][0]
            while not (link.finish or link.can_ignore()):
                await asyncio.sleep(5)
                if not member.trusted:
                    break

    async def is_closeable(self):
        return await self.is_finished() or self.auto_close

    async def is_finished(self):
        return self.state in self.get_finished_states() or await self._is_objective_completed() or \
            self.is_ended_by_limit()

    async def _is_objective_completed(self):
        return bool(self.objective and self.objective.completed(await self.all_facts()))

    def link_status(self):
        return -3 if self.autonomous else -1

    def add_ignored_link(self, link_id):
        self.ignored_links.add(link_id)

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

    async def report(self, file_svc, data_svc, output=False):
        try:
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
                if output and step.output:
                    results = self.decode_bytes(file_svc.read_result_file(step.unique))
                    step_report['output'] = json.loads(results.replace('\\r\\n', '').replace('\\n', ''))
                if step.agent_reported_time:
                    step_report['agent_reported_time'] = step.agent_reported_time.strftime(self.TIME_FORMAT)
                agents_steps.setdefault(step.paw, {'steps': []})['steps'].append(step_report)
            report['steps'] = agents_steps
            report['skipped_abilities'] = await self.get_skipped_abilities_by_agent(data_svc)
            return report
        except Exception:
            logging.error('Error generating operation report (%s)' % self.name, exc_info=True)
            raise

    async def event_logs(self, file_svc, data_svc, output=False):
        # Ignore discarded / high visibility links that did not actually run.
        return [await self._convert_link_to_event_log(step, file_svc, data_svc, output=output) for step in self.chain
                if not step.can_ignore()]

    async def cede_control_to_planner(self, services):
        planner = await self._get_planning_module(services)
        await self._execute_planner(planner)
        while not await self.is_closeable():
            await asyncio.sleep(10)
        await self.close(services)

    async def _execute_planner(self, planner):
        """Execute the planner until it is done or a limit ends the operation, even if the planner waits for a step or is
        paused."""
        execution = asyncio.ensure_future(planner.execute())
        try:
            while not execution.done() and not self.is_ended_by_limit():
                await asyncio.wait([execution], timeout=5)
            if execution.done():
                execution.result()  # Raises what the planner raised.
        finally:
            execution.cancel()

    async def run(self, services):
        data_svc = services.get('data_svc')
        start_error = await self.get_start_error(data_svc)
        if start_error:
            logging.error('Operation %s: %s', self.name, start_error)
            self.stopped_because = start_error
            self.state = self.states['FINISHED']
            self.finish = self.get_current_timestamp()
            return
        await self._init_source()
        await self._load_objective(data_svc)
        try:
            await self.cede_control_to_planner(services)
            await self.write_event_logs_to_disk(services.get('file_svc'), data_svc, output=True)
        except Exception as e:
            logging.error(e, exc_info=True)

    async def write_event_logs_to_disk(self, file_svc, data_svc, output=False):
        event_logs = await self.event_logs(file_svc, data_svc, output=output)
        event_logs_dir = await file_svc.create_exfil_sub_directory('%s/event_logs' % self.get_config('reports_dir'))
        file_name = 'operation_%s.json' % self.id
        await self._write_logs_to_disk(event_logs, file_name, event_logs_dir, file_svc)
        logging.debug('Wrote event logs for operation %s to disk at %s/%s' % (self.name, event_logs_dir, file_name))

    async def _write_logs_to_disk(self, logs, file_name, dest_dir, file_svc):
        logs_dumps = json.dumps(logs) + os.linesep
        await file_svc.save_file(file_name, logs_dumps.encode(), dest_dir, encrypt=False)

    async def _load_objective(self, data_svc):
        if not self.objective:  # A resumed operation keeps its own copy, with its progress and its limits.
            self.objective = deepcopy(await self._find_objective(data_svc))

    async def _find_objective(self, data_svc):
        found = await data_svc.locate('objectives', match=dict(id=self.adversary.objective))
        if not found and self.adversary.objective == DEFAULT_OBJECTIVE_ID:
            found = await data_svc.locate('objectives', match=dict(name='default'))
        return found[0] if found else None

    async def _convert_link_to_event_log(self, link, file_svc, data_svc, output=False):
        event_dict = dict(command=self.decode_bytes(link.command),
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
                          attack_metadata=self._get_attack_metadata_for_event_log(link.ability))
        if output and link.output:
            results = self.decode_bytes(file_svc.read_result_file(link.unique))
            event_dict['output'] = json.loads(results.replace('\\r\\n', '').replace('\\n', ''))
        if link.agent_reported_time:
            event_dict['agent_reported_time'] = link.agent_reported_time.strftime(self.TIME_FORMAT)
        return event_dict

    async def _init_source(self):
        # seed knowledge_svc with source facts
        if self.source:
            knowledge_svc_handle = BaseService.get_service('knowledge_svc')
            for f in self.source.facts:
                f.origin_type = OriginType.SEEDED
                f.source = self.source.id
                await knowledge_svc_handle.add_fact(f)
            for r in self.source.relationships:
                r.origin = self.source.id
                r.source = self._resolve_fact(r.source, self.source.facts)
                r.target = self._resolve_fact(r.target, self.source.facts)
                await knowledge_svc_handle.add_relationship(r)

    @staticmethod
    def _resolve_fact(fact, fact_list):
        """Resolve a relationship fact stub (trait-only) against the source's full fact list.

        When relationships in a fact source are defined with only a trait reference (no value),
        the matching fact from the source's fact list is returned so the relationship carries real
        values.  If the fact already has a value, or no match is found, the original is returned.
        """
        if fact.value is None:
            for candidate in fact_list:
                if candidate.trait == fact.trait:
                    return candidate
        return fact

    async def _cleanup_operation(self, services):
        cleanup_count = 0
        for member in self.agents:
            for link in await services.get('planning_svc').get_cleanup_links(self, member):
                self.add_link(link)
                cleanup_count += 1
        if cleanup_count:
            self.state = self.states['CLEANUP']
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
        def fact_to_dict(f):
            if f:
                return dict(trait=f.trait, value=f.value, score=f.score)
        existing = await services.get('data_svc').locate('sources', match=dict(name=self.name))
        source_id = existing[0].id if existing else str(uuid.uuid4())
        data = dict(
            id=source_id,
            name=self.name,
            facts=[fact_to_dict(f) for link in self.chain for f in link.facts],
            relationships=[dict(source=fact_to_dict(r.source), edge=r.edge,
                                target=fact_to_dict(r.target), score=r.score)
                           for link in self.chain for r in link.relationships]
        )
        await services.get('rest_svc').persist_source(dict(access=[self.access]), data)

    async def update_operation_agents(self, services):
        self.agents = await services.get('rest_svc').construct_agents_for_group(self.group)

    async def _unfinished_links_for_agent(self, paw):
        return [link for link in self.chain if link.paw == paw and not link.finish and not link.can_ignore()]

    async def _get_all_possible_abilities_by_agent(self, data_svc):
        abilities = {'all_abilities': [ab for ab_id in self.adversary.atomic_ordering
                                       for ab in await data_svc.locate('abilities', match=dict(ability_id=ab_id))]}
        abilities_by_agent = {a.paw: abilities for a in self.agents}
        for link in self.chain:
            if link.ability.ability_id not in self.adversary.atomic_ordering:
                matching_abilities = await data_svc.locate('abilities', match=dict(ability_id=link.ability.ability_id))
                entry = abilities_by_agent.get(link.paw)
                if entry:
                    entry['all_abilities'].extend(matching_abilities)
        return abilities_by_agent

    def _check_reason_skipped(self, agent, ability, op_facts, state, agent_executors, agent_ran):
        if ability.ability_id in agent_ran:
            return

        valid_executors = ability.find_executors(agent_executors, agent.platform)

        fact_dependency_fulfilled = False
        for executor in valid_executors:
            facts = re.findall(BasePlanningService.re_variable, executor.test) if executor.command else []
            if not facts or all(fact in op_facts for fact in facts):
                fact_dependency_fulfilled = True
        associated_links = set([link.id for link in self.chain if link.paw == agent.paw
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
        elif not fact_dependency_fulfilled:
            return dict(reason='Fact dependency not fulfilled', reason_id=self.Reason.FACT_DEPENDENCY.value,
                        ability_id=ability.ability_id, ability_name=ability.name)
        elif not set(associated_links).isdisjoint(self.ignored_links):
            refused = next((link.refused for link in self.chain if link.id in associated_links and link.refused), '')
            return dict(reason=refused or 'Link ignored - highly visible or discarded link',
                        reason_id=(self.Reason.OUTSIDE_LIMITS if refused else self.Reason.LINK_IGNORED).value,
                        ability_id=ability.ability_id, ability_name=ability.name)
        elif not agent.trusted:
            return dict(reason='Agent not trusted', reason_id=self.Reason.UNTRUSTED.value,
                        ability_id=ability.ability_id, ability_name=ability.name)
        elif state != 'finished':
            return dict(reason='Operation not completed', reason_id=self.Reason.OP_RUNNING.value,
                        ability_id=ability.ability_id, ability_name=ability.name)
        elif self.stopped_because:
            return dict(reason=self.stopped_because, reason_id=self.Reason.OUTSIDE_LIMITS.value,
                        ability_id=ability.ability_id, ability_name=ability.name)
        else:
            return dict(reason='Other', reason_id=self.Reason.OTHER.value,
                        ability_id=ability.ability_id, ability_name=ability.name)

    def _get_operation_metadata_for_event_log(self):
        return dict(operation_name=self.name,
                    operation_start=self.start.strftime(self.TIME_FORMAT),
                    operation_adversary=self.adversary.name)

    def _emit_state_change_event(self, from_state, to_state):
        event_svc = BaseService.get_service('event_svc')

        task = asyncio.get_event_loop().create_task(
            event_svc.fire_event(
                exchange=Operation.EVENT_EXCHANGE,
                queue=Operation.EVENT_QUEUE_STATE_CHANGED,
                op=self.id,
                from_state=from_state,
                to_state=to_state
            )
        )

        return task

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

    @staticmethod
    async def _get_agent_info_for_event_log(agent_paw, data_svc):
        agent_search_results = await data_svc.locate('agents', match=dict(paw=agent_paw))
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
        PLATFORM = 0
        EXECUTOR = 1
        PRIVILEGE = 2
        FACT_DEPENDENCY = 3
        LINK_IGNORED = 4
        UNTRUSTED = 5
        OP_RUNNING = 6
        OTHER = 7
        OUTSIDE_LIMITS = 11  # 8 to 10 are taken by the reasons for profile steps.

    class States(Enum):
        RUNNING = 'running'
        RUN_ONE_LINK = 'run_one_link'
        PAUSED = 'paused'
        OUT_OF_TIME = 'out_of_time'
        FINISHED = 'finished'
        CLEANUP = 'cleanup'
