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

from app.objects.c_ability import Ability
from app.objects.secondclass.c_executor import Executor
from app.objects.secondclass.c_fact import Fact, OriginType
from app.objects.secondclass.c_link import Link
from app.service.interfaces.i_planning_svc import PlanningServiceInterface
from app.utility.base_planning_svc import BasePlanningService


class PlanningService(PlanningServiceInterface, BasePlanningService):
    """The service that planners use to turn abilities into commands for the agents of an operation, in buckets and in order, and to wait for their results."""

    def __init__(self, global_variable_owners=None):
        super().__init__(global_variable_owners=global_variable_owners)
        self.log = self.add_service('planning_svc', self)

    async def exhaust_bucket(self, planner, bucket, operation, agent=None, batch=False, condition_stop=True):
        """Apply all links for specified bucket

        Blocks until all links are completed, either after batch push,
        or separately for every pushed link.

        :param planner: Planner to check for stopping conditions on
        :type planner: LogicalPlanner
        :param bucket: Bucket to pull abilities from
        :type bucket: string
        :param operation: Operation to run links on
        :type operation: Operation
        :param agent: Agent to run links on, defaults to None
        :type agent: Agent, optional
        :param batch: Push all bucket links immediately. Will check if
            operation has been stopped (by user) after all bucket links
            complete. 'False' will push links one at a time, and wait
            for each to complete. Will check if operation has been
            stopped (by user) after each single link is completed.
            Defaults to False
        :type batch: bool, optional
        :param condition_stop: Enable stopping of execution if stopping
            conditions are met. If set to False, the bucket will
            continue execution even if stopping conditions are met.
            defaults to True
        :type condition_stop: bool, optional
        """
        l_ids = []
        while True:
            links = await self.get_links(operation, [bucket], agent)
            if len(links) == 0:
                break
            for s_link in links:
                l_id = await operation.apply(s_link)
                if batch:
                    l_ids.append(l_id)
                else:
                    if await self.wait_for_links_and_monitor(planner, operation, [l_id], condition_stop):
                        return
            if batch:
                if await self.wait_for_links_and_monitor(planner, operation, l_ids, condition_stop):
                    return

    async def wait_for_links_and_monitor(self, planner, operation, link_ids, condition_stop):
        """Wait for link completion, update stopping conditions and
        (optionally) stop bucket execution if stopping conditions are met.

        :param planner: Planner to check for stopping conditions on
        :type planner: LogicalPlanner
        :param operation: Operation running links
        :type operation: Operation
        :param link_ids: Links IDS to wait for
        :type link_ids: list(string)
        :param condition_stop: Check and respect stopping conditions
        :type condition_stop: bool, optional
        :return: True if planner stopping conditions are met
        :rtype: bool
        """
        await operation.wait_for_links_completion(link_ids)
        await self.update_stopping_condition_met(planner, operation)
        return await self._stop_bucket_exhaustion(planner, operation, condition_stop)

    async def default_next_bucket(self, current_bucket, state_machine):
        """Returns next bucket in the state machine

        Determine and return the next bucket as specified in the given
        bucket state machine. If the current bucket is the last in the
        list, the bucket order loops from last bucket to first.

        :param current_bucket: Current bucket execution is on
        :type current_bucket: string
        :param state_machine: A list containing bucket strings
        :type state_machine: list
        :return: Bucket name to execute
        :rtype: string
        """
        idx = (state_machine.index(current_bucket) + 1) % len(state_machine)
        return state_machine[idx]

    async def add_ability_to_bucket(self, ability, bucket):
        """Adds bucket tag to ability

        :param ability: Ability to add bucket to
        :type ability: Ability
        :param bucket: Bucket to add to ability
        :type bucket: string
        """
        await ability.add_bucket(bucket)

    async def execute_planner(self, planner, publish_transitions=True):
        """Execute planner.

        This method will run the planner, progressing from bucket to
        bucket, as specified by the planner.

        Will stop execution for these conditions:
            - All buckets have been executed.
            - Planner stopping conditions have been met.
            - Operation was halted from external/UI input.

        NOTE: Do NOT call wait-for-link-completion functions here. Let
        the planner decide to do that within its bucket functions,
        and/or there are other planning_svc utilities for the bucket
        functions to use to do so.

        :param planner: Planner to run
        :type planner: LogicalPlanner
        :param publish_transitions: flag to publish bucket transitions as
          events to the event service
        :type publish_transitions: bool
        """
        async def _publish_bucket_transition(bucket):
            """ subroutine to publish bucket transitions to event_svc"""
            await self.get_service('event_svc').fire_event(
                exchange='planner', queue='bucket_transition',
                bucket=bucket,
                operation_id=planner.operation.id,
                operation_name=planner.operation.name)

        while planner.next_bucket is not None and not (planner.stopping_condition_met and planner.stopping_conditions) \
                and not await planner.operation.is_finished():
            if publish_transitions:
                await _publish_bucket_transition(planner.next_bucket)
            await getattr(planner, planner.next_bucket)()
            await self.update_stopping_condition_met(planner, planner.operation)
        if publish_transitions:
            await _publish_bucket_transition("(planner completed)")

    async def get_links(self, operation, buckets=None, agent=None, trim=True):
        """Generate links for use in an operation

        For an operation and agent combination, create links (that can
        be executed). When no agent is supplied, links for all agents
        are returned.

        :param operation: Operation to generate links for
        :type operation: Operation
        :param buckets: Buckets containing abilities. If 'None', get all links
            for given operation, agent, and trim setting. If a list of buckets
            is provided, then get links for specified buckets for given
            operation and trim setting. Defaults to None.
        :type buckets: list(string), optional
        :param agent: Agent to generate links for, defaults to None
        :type agent: Agent, optional
        :param trim: call trim_links() on list of links before
            returning, defaults to True
        :type trim: bool, optional
        :return: a list of links sorted by score and atomic ordering; in
            profile order if the profile has steps with their own values
        """
        ao = operation.adversary.ability_ids
        abilities = await self.get_service('data_svc') \
                              .locate('abilities', match=dict(ability_id=tuple(ao)))
        agents = [agent] if agent else operation.agents
        known = set(ability.ability_id for ability in abilities)
        notes = [(step.step_id, step.ability_id, a.paw, 'ability_not_found', 'This ability is not on the server')
                 for step in operation.adversary.steps if step.ability_id not in known for a in agents]
        if buckets:
            # buckets specified - get all links for given buckets,
            # (still in underlying atomic adversary order)
            t = []
            for bucket in buckets:
                t.extend([ab for ab in abilities for b in ab.buckets if b == bucket])
            abilities = t
        if operation.adversary.has_step_objects:
            by_id = {ability.ability_id: ability for ability in abilities}
            abilities = [(by_id[step.ability_id], step) for step in operation.adversary.steps if step.ability_id in by_id]
        agent_links = [await self.generate_and_trim_links(a, operation, abilities, trim, notes) for a in agents]
        links = agent_links[0] if agent else await self._remove_links_of_duplicate_singletons(agent_links)
        kept = set(link.id for link in links)
        notes += [(link.step_id, link.ability.ability_id, link.paw, 'already_done', 'The same command runs elsewhere in this operation')
                  for links_of_agent in agent_links for link in links_of_agent if link.id not in kept]
        if trim:
            self._record_notes(operation, links, notes)
        self.log.debug('Generated %s usable links' % (len(links)))
        links = await self.sort_links(links)
        if operation.adversary.has_step_objects:
            positions = {(step.step_id, step.ability_id): i for i, step in enumerate(operation.adversary.steps)}
            links.sort(key=lambda link: positions[(link.step_id, link.ability.ability_id)])
        return links

    async def get_cleanup_links(self, operation, agent=None):
        """Generate cleanup links

        Generates cleanup links for given operation and agent. If no
        agent is provided, cleanup links will be generated for all
        agents in an operation.

        :param operation: Operation to generate links on
        :type operation: Operation
        :param agent: Agent to generate links on, defaults to None
        :type agent: Agent, optional
        :return: a list of links
        """
        links = []
        if agent:
            links.extend(await self._check_and_generate_cleanup_links(agent, operation))
        else:
            for agent in operation.agents:
                links.extend(await self._check_and_generate_cleanup_links(agent, operation))
        return reversed(links)

    async def generate_and_trim_links(self, agent, operation, abilities, trim=True, notes=None):
        """Generate new links based on abilities

        Creates new links based on given operation, agent, and
        abilities. Optionally, trim links using `trim_links()` to return
        only valid links with completed facts.

        :param operation: Operation to generate links on
        :type operation: Operation
        :param agent: Agent to generate links on
        :type agent: Agent
        :param abilities: Abilities to generate links for, or pairs of an
            ability and the profile step that uses it
        :type abilities: list(Ability) or list(tuple(Ability, Step))
        :param trim: call trim_links() on list of links before
            returning, defaults to True
        :type trim: bool, optional
        :param notes: gets (step id, ability id, paw, code, text) for
            every step that gives no link
        :type notes: list(tuple), optional
        :return: A list of links
        :rtype: list(Links)
        """
        agent_links = []
        on_server = await operation.is_agent_on_server(agent.paw)
        if agent.trusted and on_server:
            agent_links = await self._generate_new_links(operation, agent, abilities, operation.link_status(), notes)
            await self._apply_adjustments(operation, agent_links)
            if trim:
                agent_links = await self.trim_links(operation, agent_links, agent, notes)
        else:
            for ability, step in map(self._split_entry, abilities):
                self._note(notes, step, ability, agent, 'agent_lost',
                           'The agent stopped answering' if on_server else 'The agent was deleted')
        return agent_links

    async def check_stopping_conditions(self, stopping_conditions, operation):
        """Check operation facts against stopping conditions

        Checks whether an operation has collected the at least one of
        the facts required to stop the planner. Operation facts are
        checked against the list of facts provided by the stopping
        conditions. Facts will be validated based on the `unique`
        property, which is a combination of the fact trait and value.

        :param stopping_conditions: List of facts which, if collected,
            should be used to terminate the planner
        :type stopping_conditions: list(Fact)
        :param operation: Operation to check facts on
        :type operation: Operation
        :return: True if all stopping conditions have been met, False
            if all stopping conditions have not been met
        :rtype: bool
        """
        all_facts = await operation.all_facts()
        for sc in stopping_conditions:
            if not await self._stopping_condition_met(all_facts, sc):
                return False
        return True

    async def update_stopping_condition_met(self, planner, operation):
        """Update planner `stopping_condition_met` property

        :param planner: Planner to check stopping conditions and update
        :type planner: LogicalPlanner
        :param operation: Operation to check facts on
        :type operation: Operation
        """
        if planner.stopping_conditions:
            planner.stopping_condition_met = await self.check_stopping_conditions(planner.stopping_conditions,
                                                                                  operation)

    @staticmethod
    async def sort_links(links):
        """Sort links by score and atomic ordering in adversary profile

        :param links: List of links to sort
        :type links: list(Link)
        :return: Sorted links
        :rtype: list(Link)
        """
        return sorted(links, key=lambda k: (-k.score))

    async def _stop_bucket_exhaustion(self, planner, operation, condition_stop):
        """Determine whether to continue running the bucket.

        Returns True if:
            - Operation is finished
            - If `condition_stop` is True, and one of the planner's
            stopping conditions has been met.

        :param planner: Planner to check stopping conditions and update
        :type planner: LogicalPlanner
        :param operation: Operation to wait for links on
        :type operation: Operation
        :param condition_stop: Check and respect stopping conditions
        :type condition_stop: bool
        :return: True if the operation is finished and the stopping
            conditions are met
        :rtype: bool
        """
        if await operation.is_finished() or (condition_stop and planner.stopping_condition_met):
            return True
        return False

    @staticmethod
    async def _stopping_condition_met(facts, stopping_condition):
        """Check if given stopping condition is in the list of facts

        :param facts: List of facts to compare to the stopping condition
        :type facts: list(Fact)
        :param stopping_condition: Single fact to search for in facts
        :type stopping_condition: Fact
        :return: True if the stopping condition is in the facts list
        :rtype: bool
        """
        for f in facts:
            if f.unique == stopping_condition.unique:
                return True
        return False

    async def _check_and_generate_cleanup_links(self, agent, operation):
        """Generate cleanup links if agent is trusted and was not deleted.
        One that has called again since cleans up only what it did after that.

        Links will be generated with a status based on the operation
        link status.

        :param agent: Agent to generate cleanup links for
        :type agent: Agent
        :param operation: Operation to generate cleanup links for
        :type operation: Operation
        :return: Cleanup links for agent
        :rtype: list(Link)
        """
        agent_cleanup_links = []
        on_server = await operation.get_agent_on_server(agent.paw)
        if agent.trusted and on_server:
            agent_cleanup_links = await self._generate_cleanup_links(operation=operation,
                                                                     agent=on_server,
                                                                     link_status=operation.link_status())
        return agent_cleanup_links

    async def _generate_new_links(self, operation, agent, abilities, link_status, notes=None):
        """Generate links with given status

        :param operation: Operation to generate links on
        :type operation: Operation
        :param agent: Agent to generate links on
        :type agent: Agent
        :param abilities: Abilities to generate links for, or pairs of an
            ability and the profile step that uses it
        :type abilities: list(Ability) or list(tuple(Ability, Step))
        :param link_status: Link status, referencing link state dict
        :type link_status: int
        :param notes: See generate_and_trim_links()
        :type notes: list(tuple), optional
        :return: Links for agent
        :rtype: list(Link)
        """
        links = []
        for ability, step in map(self._split_entry, abilities):
            if not await agent.capabilities([ability]):
                self._note(notes, step, ability, agent, *self.explain_incapable(agent, ability))
                continue
            executor = await agent.get_preferred_executor(ability)
            if not executor:
                continue
            error = await self.call_ability_plugin_hooks(ability, executor)
            if error:
                self._note(notes, step, ability, agent, 'no_command', error)
            elif executor.command:
                link = Link.load(dict(command=self.encode_string(executor.test), paw=agent.paw, score=0,
                                      ability=ability, executor=executor, status=link_status,
                                      jitter=self.jitter(operation.jitter), step_id=step.step_id if step else None))
                link.step_facts = self._get_step_facts(step, agent, operation) if step else {}
                links.append(link)
            else:
                self._note(notes, step, ability, agent, 'no_command', 'The ability has no command for %s' % agent.platform)
        return links

    @staticmethod
    def _split_entry(entry):
        """Get the ability and the profile step (None if there is none) from an entry of `abilities`"""
        return entry if isinstance(entry, tuple) else (entry, None)

    @staticmethod
    def explain_incapable(agent, ability):
        """Tell why an agent cannot run an ability

        :param agent: Agent that cannot run the ability
        :type agent: Agent
        :param ability: Ability
        :type ability: Ability
        :return: Code and text for the notes
        :rtype: tuple(string, string)
        """
        if ability.find_executors(agent.executors, agent.platform):
            return 'no_rights', 'Needs %s rights' % ability.privilege
        executors = [executor for executor in ability.executors if executor.platform == agent.platform]
        needed = sorted(set(str(executor.name) for executor in executors)) or \
            sorted(set(executor.platform for executor in ability.executors))
        return 'wrong_platform', 'Needs %s' % (' or '.join(needed) or 'an executor')

    @staticmethod
    def _record_notes(operation, links, notes):
        """Store why steps give no link, and forget it for steps that do

        :param operation: Operation the steps belong to
        :type operation: Operation
        :param links: Links that the steps give
        :type links: list(Link)
        :param notes: See generate_and_trim_links(). The first reason of a
            step for an agent counts
        :type notes: list(tuple)
        """
        given = set((link.step_id, link.ability.ability_id, link.paw) for link in links)
        for step_id, ability_id, paw in given:
            operation.clear_step_note(step_id, ability_id, paw)
        reasons = {}
        for step_id, ability_id, paw, code, text in notes:
            if (step_id, ability_id, paw) not in given:
                reasons.setdefault((step_id, ability_id, paw), (code, text))
        for step, reason in reasons.items():
            operation.note_step(*step, *reason)

    @staticmethod
    def _get_step_facts(step, agent, operation):
        """Get the values of a profile step for an agent

        :param step: Profile step
        :type step: Step
        :param agent: Agent that will run the step
        :type agent: Agent
        :param operation: Operation the step belongs to
        :type operation: Operation
        :return: Every trait that the step sets, with its fact for the
            platform of the agent, or None if there is no such value
        :rtype: dict
        """
        step_facts = {value['trait']: None for values in step.values.values() for value in values}
        for value in step.values.get(agent.platform, []):
            step_facts[value['trait']] = Fact(trait=value['trait'], value=str(value['value']), source=operation.id,
                                              origin_type=OriginType.USER)
        return step_facts

    async def _generate_cleanup_links(self, operation, agent, link_status):
        """Generate cleanup links with given status

        :param operation: Operation to generate cleanup links for
        :type operation: Operation
        :param agent: Agent to generate cleanup links for
        :type agent: Agent
        :param link_status: Link status, referencing link state dict
        :type link_status: int
        :return: Cleanup links for agent
        :rtype: list(Link)
        """
        links = []
        # An operation that goes on after a restart may have some already
        cleanup_commands = {link.command: link for link in operation.chain if link.cleanup and link.paw == agent.paw}
        for link in operation.chain:
            if link.paw != agent.paw or link.refused or link.cleanup or link.was_collected_before(agent):
                continue

            for cleanup in link.executor.cleanup:
                decoded_cmd = agent.replace(self.encode_string(cleanup), file_svc=self.get_service('file_svc'))
                cleanup_command = self.encode_string(await self.fill_in_facts(decoded_cmd, link.used, link.executor.name))
                if cleanup_command in cleanup_commands:
                    cleaner = cleanup_commands[cleanup_command]
                    if link.id not in cleaner.cleans:
                        cleaner.cleans = [*cleaner.cleans, link.id]
                elif cleanup_command:
                    lnk = Link.load(dict(command=cleanup_command, paw=agent.paw, cleanup=1,
                                         ability=link.ability, executor=link.executor, score=0, jitter=2,
                                         status=link_status, step_id=link.step_id))
                    lnk.step_facts = dict(link.step_facts)
                    lnk.apply_id(agent.host)
                    lnk.cleans = [link.id]
                    cleanup_commands[cleanup_command] = lnk
                    links.append(lnk)
        return links

    async def fill_in_facts(self, command: str, facts: list[Fact], executor: str) -> str:
        """Put the values of facts into a command in place of their variables

        :param command: Command, not encoded
        :type command: string
        :param facts: Facts; the first one of a trait counts
        :type facts: list(Fact)
        :param executor: Name of the executor, for which the values are escaped
        :type executor: string
        :return: The command. A variable without a fact stays in it
        :rtype: string
        """
        filled, _, _ = await self._build_single_test_variant(command, facts, executor)
        return filled

    async def call_ability_plugin_hooks(self, ability: Ability, executor: Executor) -> str:
        """Calls any plugin hooks (at runtime) that exist for the ability and executor.

        :param ability: Ability that the executor belongs to
        :type ability: Ability
        :param executor: Executor whose command a plugin may make
        :type executor: Executor
        :return: Why the plugin made no command; empty if nothing went wrong
        :rtype: string
        """
        try:
            if executor.language and executor.language in executor.HOOKS:
                await executor.HOOKS[executor.language](ability, executor)
        except Exception as e:
            self.log.error('The plugin for the language %s could not make a command for the ability %s: %r', executor.language, ability.ability_id, e)
            return 'The plugin for the language %s could not make a command: %s' % (executor.language, self.describe_error(e))
        return ''

    @staticmethod
    async def _apply_adjustments(operation, links):
        """Apply operation source ability adjustments to links. A link that they put above the visibility of the operation is not run.

        :param operation: Operation to use for source adjustments
        :type operation: Operation
        :param links: Links to apply adjustments to
        :type links: list(Link)
        """
        for a_link in links:
            for adjustment in [a for a in operation.source.adjustments if a.ability_id == a_link.ability.ability_id]:
                if await operation.has_fact(trait=adjustment.trait, value=adjustment.value):
                    a_link.visibility.apply(adjustment)
            if a_link.visibility.adjustments and a_link.visibility.score > operation.visibility:
                a_link.status = a_link.states['HIGH_VIZ']
