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

import copy
import uuid

from marshmallow.schema import SchemaMeta
from typing import Any

from app.api.v2.managers.base_api_manager import BaseApiManager
from app.api.v2.responses import JsonHttpNotFound, JsonHttpForbidden, JsonHttpBadRequest
from app.objects.c_adversary import Adversary, AdversarySchema
from app.objects.c_objective import LimitsSchema
from app.objects.c_operation import Operation, OperationSchema
from app.objects.c_planner import Planner, PlannerSchema
from app.objects.c_source import Source, SourceSchema
from app.objects.c_ability import AbilitySchema, MANUAL_COMMAND
from app.objects.c_agent import Agent, AgentSchema
from app.objects.secondclass.c_executor import Executor, ExecutorSchema
from app.objects.secondclass.c_link import Link, LinkSchema
from app.utility.background_task import run_in_background
from app.utility.base_world import BaseWorld
from app.utility.object_files import can_be_file_name

DEFAULT_PLANNER = 'atomic'  # the name of the planner of an operation that names none
DEFAULT_SOURCE = 'basic'  # and of its fact source
NO_ADVERSARY = 'ad-hoc'  # the id that stands for an empty profile
LINK_ORIGIN = ('paw', 'host', 'decide', 'executor.platform')  # the fields of a link that tell of its agent and host


class OperationApiManager(BaseApiManager):
    """Does the work behind the requests for operations: finds those that a caller may access, creates, checks and changes them, and handles their links.

    ScheduleApiManager extends it, because a schedule holds an operation.
    """

    def __init__(self, services):
        super().__init__(data_svc=services['data_svc'], file_svc=services['file_svc'])
        self.services = services
        self.knowledge_svc = services['knowledge_svc']

    async def get_operation_report(self, operation_id: str, access: dict, output: bool):
        operation = await self.get_operation_object(operation_id, access)
        report = await operation.report(file_svc=self._file_svc, data_svc=self._data_svc, output=output)
        return report

    async def get_operation_event_logs(self, operation_id: str, access: dict, output: bool):
        operation = await self.get_operation_object(operation_id, access)
        event_logs = await operation.event_logs(file_svc=self._file_svc, data_svc=self._data_svc, output=output)
        return event_logs

    async def get_operation_steps(self, operation_id: str, access: dict) -> dict:
        """Get what became of each step of an operation.

        :param operation_id: id of the operation
        :param access: search for objects of the caller, with its access values under 'access'
        :return: dictionary in the form of OperationStepsSchema, see Operation.steps_report()
        :raises JsonHttpNotFound: there is no operation with this id
        :raises JsonHttpForbidden: the caller may not access it
        """
        operation = await self.get_operation_object(operation_id, access)
        return await operation.steps_report(self._data_svc)

    async def create_object_from_schema(self, schema: SchemaMeta, data: dict,
                                        access: BaseWorld.Access, existing_operation: Operation = None):
        """Create an operation, store it and start it in the background.

        :param schema: not used, OperationSchema reads the data
        :param data: fields of the operation; planner, adversary and source are given by their ids
        :param access: access values of the caller under 'access'; they decide the team of the operation
        :param existing_operation: operation to check the new state against; without it the rules for a new one count
        :return: the stored Operation
        :raises JsonHttpBadRequest: the id is in use or cannot be in a file name, or the operation cannot start with these values
        """
        if data.get('id') and await self._data_svc.is_fact_source_id(data['id'], self._get_allowed_from_access(access)):
            raise JsonHttpBadRequest(f'The id is in use already, choose another one for the operation: {data["id"]}')
        if data.get('id') and not can_be_file_name(Operation.LOG_FILE % data['id']):
            raise JsonHttpBadRequest(f'The id cannot be in the name of a file, for example because it is too long: {data["id"]}')
        if data.get('state'):
            await self.validate_operation_state(data, existing_operation)
        self.validate_run_settings(data)
        operation = await self.setup_operation(data, access)
        start_error = await operation.get_start_error(self._data_svc)
        if start_error:
            raise JsonHttpBadRequest(start_error)
        operation.set_start_details()
        operation.store(self._data_svc.ram)
        run_in_background(operation.run(self.services), 'The operation %s' % operation.name)
        return operation

    async def delete_operation(self, operation_id: str, access: dict) -> None:
        """Delete an operation and what belongs only to it: the results of its commands, its facts, and the file and the fact source that have its id."""
        if not self.find_object('operations', {'id': operation_id, **access}):
            raise JsonHttpNotFound(f'Operation not found: {operation_id}')
        await self.services['rest_svc'].delete_operation(dict(id=operation_id), access)

    async def find_and_update_object(self, ram_key: str, data: dict, search: dict = None):
        for obj in self.find_objects(ram_key, search):
            new_obj = await self.update_object(obj, data)
            return new_obj

    async def update_object(self, obj: Any, data: dict):
        """Change a stored operation that has not finished. A planner in the data is ignored, and of the objective only the limits count.

        :param obj: the Operation to change
        :param data: the new values by field; planner and objective are taken out of it
        :return: the stored Operation
        :raises JsonHttpBadRequest: the operation has finished, or a value cannot be used
        :raises JsonHttpForbidden: a limit would be raised
        """
        await self.validate_operation_state(data, obj)
        self.validate_run_settings(data)
        # An operation's planner is fixed at creation time and isn't part of
        # what this PATCH is meant to change (see setup_operation, which
        # always re-derives it server-side rather than trusting a client
        # value) -- so drop whatever the client sent for it and let the
        # generic merge below backfill the operation's existing planner.
        data.pop('planner', None)
        objective = data.pop('objective', None)
        if isinstance(objective, dict) and 'limits' in objective:
            self.tighten_limits(obj, objective['limits'])
        return super().update_object(obj, data)

    def tighten_limits(self, operation: Operation, limits: dict) -> None:
        """Limits of a started operation can be added or lowered, never raised. A limit that is not given stays."""
        if not operation.objective:
            raise JsonHttpBadRequest('This operation has no objective yet.')
        current = operation.objective.limits
        if limits == current:
            return
        if current is None:
            raise JsonHttpBadRequest('The objective of this operation cannot be read, so its limits cannot be changed.')
        errors = LimitsSchema().validate(limits)
        if errors:
            raise JsonHttpBadRequest('The limits cannot be read.', details=errors)
        raised = [name for name, value in limits.items() if value > current.get(name, value)]
        if raised:
            raise JsonHttpForbidden('Limits of a started operation cannot be raised: %s.' % ', '.join(raised))
        operation.objective = copy.copy(operation.objective)  # A plugin may have given it the stored one.
        operation.objective.limits = {**current, **limits}

    async def get_operation_links(self, operation_id: str, access: dict):
        operation = await self.get_operation_object(operation_id, access)
        links = [link.display for link in operation.chain]
        return links

    async def get_operation_link(self, operation_id: str, link_id: str, access: dict):
        operation = await self.get_operation_object(operation_id, access)
        link = self.search_operation_for_link(operation, link_id)
        return link.display

    async def get_operation_link_result(self, operation_id: str, link_id: str, access: dict):
        operation = await self.get_operation_object(operation_id, access)
        link = self.search_operation_for_link(operation, link_id)
        try:
            result = self.services['file_svc'].read_result_file('%s' % link_id)
            return dict(link=link.display, result=result)
        except FileNotFoundError:
            return dict(link=link.display, result='')

    async def set_operation_link_detection(self, operation_id: str, link_id: str, mark: dict, access: dict,
                                           requester: tuple) -> dict:
        """Record whether defenders saw the command of a link, and fire the event detection_changed in the background.

        :param operation_id: id of the operation
        :param link_id: id of a link in its chain
        :param mark: dictionary with state, note and evidence, as DetectionSchema loads it
        :param access: access values of the caller under 'access'
        :param requester: name and type of the caller, see AuthService.get_requester()
        :return: the link as a dictionary
        :raises JsonHttpNotFound: there is no such operation or link
        :raises JsonHttpForbidden: the caller may not access the operation
        :raises JsonHttpBadRequest: no agent has collected the command yet
        """
        operation = await self.get_operation_object(operation_id, access)
        link = self.search_operation_for_link(operation, link_id)
        if not (link.collect or link.finish):
            raise JsonHttpBadRequest(f'Cannot mark link {link_id}: no agent has collected this command yet.')
        link.add_detection(mark, requester)
        # Not awaited: the mark is set, also if the event cannot be delivered.
        run_in_background(
            self.services['event_svc'].fire_event(exchange=Link.EVENT_EXCHANGE,
                                                  queue=Link.EVENT_QUEUE_DETECTION_CHANGED,
                                                  link=link.id, state=mark['state'], set_by=requester[0]),
            'The event about the detection of link %s' % link.id)
        return link.display

    async def update_operation_link(self, operation_id: str, link_id: str, link_data: dict, access: BaseWorld.Access,
                                    requester: tuple = (None, None)):
        """Change the command or the status of a link that has not finished.

        :param operation_id: id of the operation
        :param link_id: id of a link in its chain
        :param link_data: may have `command` as plain text, `ability` for the new command, and `status`; other fields are ignored
        :param access: access values of the caller under 'access'
        :param requester: name and type of the caller, recorded when the status approves or discards the link
        :return: the link as a dictionary
        :raises JsonHttpNotFound: there is no such operation or link
        :raises JsonHttpForbidden: the caller may not access it, it has finished, or an agent has collected its command already
        :raises JsonHttpBadRequest: the status is unknown or the command is empty
        """
        operation = await self.get_operation_object(operation_id, access)
        link = self.search_operation_for_link(operation, link_id)
        if link.access not in access['access']:
            raise JsonHttpForbidden(f'Cannot update link {link_id} due to insufficient permissions.')
        if link.is_finished() or link.can_ignore():
            raise JsonHttpForbidden(f'Cannot update a finished link: {link_id}')
        link_status = link_data.get('status')
        if link_status is not None and not link.is_valid_status(link_status):
            raise JsonHttpBadRequest(f'Cannot update link {link_id} due to invalid link status.')
        command = self._read_new_command(link, link_data)
        if command:
            self._change_command(link, command, self.build_ability(link_data['ability'], link.executor) if link_data.get('ability') else None)
        if link_status is not None:  # 0 is a status: success
            link.change_status(link_status, requester)
            if link.can_ignore():
                operation.add_ignored_link(link.id)
        return link.display

    async def create_potential_link(self, operation_id: str, data: dict, access: BaseWorld.Access):
        """Add a command by hand. With an ability it is a step that a planner could give too, so it is refused for the same
        reasons, and the obfuscator of the operation changes its command; only conditions and the choice of the values are left to the
        user: values stand in the command, or in the facts of `used`, as in a step that a planner gave. Without an ability it is a
        command that the user typed."""
        self.validate_link_data(data)
        planning_svc = self.services['planning_svc']
        is_step = self._is_step(data.get('ability'))
        operation = await self.get_operation_object(operation_id, access)
        agent = await self.get_agent(operation, data)
        if data['executor']['name'] not in agent.executors:
            raise JsonHttpBadRequest(f'Agent {agent.paw} missing specified executor')
        if not is_step:
            data['executor']['platform'] = agent.platform
        executor = self.build_executor(data=data.pop('executor', {}), agent=agent)
        ability = self.build_ability(data=data.pop('ability', {}), executor=executor)
        if is_step and not await agent.capabilities([ability]):
            _, reason = planning_svc.explain_incapable(agent, ability)
            raise JsonHttpBadRequest(f'Agent {agent.paw} cannot run this step: {reason}')
        if await planning_svc.call_ability_plugin_hooks(ability, executor):
            raise JsonHttpBadRequest(f"The plugin for the language '{executor.language}' could not make a command. "
                                     'Check the code and the build target; the log of the server says more.')
        self._require_command(executor.command)
        encoded_command = self._encode_string(agent.replace(self._encode_string(executor.test), file_svc=self.services['file_svc']))
        link = Link.load(dict(command=encoded_command, paw=agent.paw, ability=ability, executor=executor,
                              status=operation.link_status(), score=data.get('score', 0), jitter=data.get('jitter', 0),
                              cleanup=data.get('cleanup', 0), pin=data.get('pin', 0),
                              host=agent.host, deadman=data.get('deadman', False), used=data.get('used', []),
                              relationships=data.get('relationships', [])))
        if is_step:
            link.command = self._encode_string(await planning_svc.fill_in_facts(link.raw_command, link.used, executor.name))
        link.apply_id(agent.host)
        link.plaintext_command = link.command
        if is_step:
            self._require_values(link.command)
            await self._hide_command(operation, agent, link)
        refusal = operation.get_refusal(link)
        if refusal:
            raise JsonHttpForbidden(refusal)
        if await operation.apply(link) is None:
            raise JsonHttpForbidden(operation.get_refusal(link) or f'Agent {agent.paw} was deleted.')
        return link.display

    async def get_potential_links(self, operation_id: str, access: dict, paw: str = None):
        operation = await self.get_operation_object(operation_id, access)
        if operation.finish:
            return []
        if paw:
            agents = [a for a in operation.agents if a.paw == paw]
            if not agents:
                raise JsonHttpNotFound(f'Agent not found: {paw}')
        else:
            agents = operation.agents
        potential_abilities = await self.services['rest_svc'].build_potential_abilities(operation)
        operation.potential_links = await self.services['rest_svc'].build_potential_links(operation, agents,
                                                                                          potential_abilities)
        potential_links = [potential_link.display for potential_link in operation.potential_links]
        return potential_links

    async def get_operation_object(self, operation_id: str, access: dict):
        try:
            operation = (await self._data_svc.locate('operations', {'id': operation_id}))[0]
        except IndexError:
            raise JsonHttpNotFound(f'Operation not found: {operation_id}')
        if operation.match(access):
            return operation
        raise JsonHttpForbidden(f'Cannot view operation due to insufficient permissions: {operation_id}')

    async def get_operation_hosts(self, operation_id: str, access: dict) -> dict:
        """The agents and hosts of an operation as in the summary, but the agents without their links."""
        operation = await self.get_operation_object(operation_id, access)
        described = dict(id=operation.id, chain=LinkSchema(many=True, only=LINK_ORIGIN).dump(operation.chain))
        agents = {paw: {name: value for name, value in agent.items() if name != 'links'}
                  for paw, agent in self.get_agents(described).items()}
        return dict(agents=agents, hosts=await self.get_hosts(described, access))

    async def setup_operation(self, data: dict, access: BaseWorld.Access, existing: Operation = None):
        """Applies default settings to an operation if data is missing. An existing operation keeps its own copy of a planner,
        adversary or fact source that data names by the same id and that is not stored any more."""
        allowed = self._get_allowed_from_access(access)
        planner_id = self._pop_part_id(data, 'planner', 'id')
        data['planner'] = await self._construct_and_dump_planner(planner_id, allowed, existing and existing.planner)
        adversary_id = self._pop_part_id(data, 'adversary', 'adversary_id', 'id', none=NO_ADVERSARY)
        data['adversary'] = await self._construct_and_dump_adversary(adversary_id, allowed, existing and existing.adversary)
        fact_source_id = self._pop_part_id(data, 'source', 'id')
        data['source'] = await self._construct_and_dump_source(fact_source_id, allowed, existing and existing.source)
        operation = OperationSchema().load(data)
        start_error = operation.adversary.start_error(operation.planner)
        if start_error:
            raise JsonHttpBadRequest(start_error)
        operation.access = allowed
        await operation.update_operation_agents(self.services)
        return operation

    @staticmethod
    def _pop_part_id(data: dict, part: str, *id_fields: str, none: str = '') -> str:
        """The id of the planner, adversary or fact source of an operation, empty if none is given. One that is given in another way,
        such as by its name, is refused, not ignored.

        :param id_fields: The fields of the part that can have the id. The first one is in the documentation
        :param none: The id that stands for none
        """
        given = data.pop(part, {})
        part_id = next((given[field] for field in id_fields if given.get(field)), '')
        beside = data.get(f'{part}_id')
        if not part_id and (any(value not in (None, '', [], {}) for value in given.values()) or beside not in (None, '', none)):
            raise JsonHttpBadRequest(f'Give the id of the {part} as "{part}": {{"{id_fields[0]}": "..."}}')
        return part_id

    async def _construct_and_dump_planner(self, planner_id: str, access: BaseWorld.Access, own: Planner = None):
        """Find the planner for an operation and describe it as the operation schema loads it.

        :param planner_id: id of the planner, empty for the default one
        :param access: the team of the operation; planners of this team and those without a team can be used
        :param own: the planner that the operation has already, used if it has this id and is not stored any more
        :return: the planner as a dictionary
        :raises JsonHttpBadRequest: there is no such planner
        """
        usable = (access, self.Access.APP)
        match = dict(planner_id=planner_id) if planner_id else dict(name=DEFAULT_PLANNER)
        planner = await self.services['data_svc'].locate('planners', match=dict(match, access=usable))
        if not planner and own and own.planner_id == planner_id:
            planner = [own]
        if not planner:
            raise JsonHttpBadRequest('Choose a planner: there is ' + ('none with the given id' if planner_id else f'no default one named {DEFAULT_PLANNER}'))
        return PlannerSchema().dump(planner[0])

    async def _construct_and_dump_adversary(self, adversary_id: str, access: BaseWorld.Access, own: Adversary = None):
        """Find the adversary for an operation and describe it as the operation schema loads it.

        :param adversary_id: id of the adversary; empty or NO_ADVERSARY gives an empty profile if none is stored under it
        :param access: the team of the operation; adversaries of this team and those without a team can be used
        :param own: the adversary that the operation has already, used if it has this id and is not stored any more
        :return: the adversary as a dictionary
        :raises JsonHttpBadRequest: there is no adversary with the given id
        """
        usable = (access, self.Access.APP)
        adv = await self.services['data_svc'].locate('adversaries', match=dict(adversary_id=adversary_id, access=usable))
        if not adv and own and own.adversary_id == adversary_id:
            adv = [own]
        if not adv:
            if adversary_id not in ('', NO_ADVERSARY):
                raise JsonHttpBadRequest('Choose an adversary: there is none with the given id')
            adv = Adversary.load(dict(adversary_id=NO_ADVERSARY, name=NO_ADVERSARY, description='an empty adversary profile',
                                      atomic_ordering=[]))
        else:
            adv = adv[0]
        return AdversarySchema().dump(adv)

    async def _construct_and_dump_source(self, source_id: str, access: BaseWorld.Access, own: Source = None):
        """Find the fact source for an operation and describe it as the operation schema loads it.

        :param source_id: id of the fact source, empty for the default one
        :param access: the team of the operation; sources of this team and those without a team can be used
        :param own: the source that the operation has already, used if it has this id and is not stored any more
        :return: the fact source as a dictionary
        :raises JsonHttpBadRequest: there is no such fact source
        """
        usable = (access, self.Access.APP)
        match = dict(id=source_id) if source_id else dict(name=DEFAULT_SOURCE)
        source = await self.services['data_svc'].locate('sources', match=dict(match, access=usable))
        if not source and own and own.id == source_id:
            source = [own]
        if not source:
            raise JsonHttpBadRequest('Choose a fact source: there is ' + ('none with the given id' if source_id else f'no default one named {DEFAULT_SOURCE}'))
        return SourceSchema().dump(source[0])

    async def validate_operation_state(self, data: dict, existing: Operation = None):
        if not existing:
            if data.get('state') in Operation.get_finished_states():
                raise JsonHttpBadRequest('Cannot create a finished operation.')
            elif data.get('state') not in Operation.get_states():
                raise JsonHttpBadRequest('state must be one of {}'.format(Operation.get_states()))
        else:
            if await existing.is_finished():
                raise JsonHttpBadRequest('This operation has already finished.')
            elif 'state' in data and data.get('state') not in Operation.get_states():
                raise JsonHttpBadRequest('state must be one of {}'.format(Operation.get_states()))

    def validate_run_settings(self, data: dict):
        """Refuse an obfuscator and a jitter with which no command could be made."""
        if 'obfuscator' in data and not self.find_object('obfuscators', dict(name=data['obfuscator'])):
            raise JsonHttpBadRequest('obfuscator must be one of {}'.format([o.name for o in self.find_objects('obfuscators')]))
        if 'jitter' in data and not Operation.is_valid_jitter(data['jitter']):
            raise JsonHttpBadRequest('jitter must be two whole numbers of seconds, such as 2/8')

    def search_operation_for_link(self, operation: Operation, link_id: str):
        for link in operation.chain:
            if link.id == link_id:
                return link
        raise JsonHttpNotFound(f'Link {link_id} was not found in Operation {operation.id}')

    def validate_link_data(self, link_data: dict):
        """Check that the data for a new link names an agent and an executor with a command. The command may be missing if a plugin makes it for the language of the executor.

        :param link_data: the body of the request
        :raises JsonHttpBadRequest: `executor`, its `name`, its `command` or `paw` is missing
        """
        if not link_data.get('executor'):
            raise JsonHttpBadRequest('\'executor\' is a required field for link creation.')
        if not link_data['executor'].get('name'):
            raise JsonHttpBadRequest('\'name\' is a required field for link executor.')
        if link_data['executor'].get('language') not in Executor.HOOKS:  # A hook can make the command.
            self._require_command(link_data['executor'].get('command'))
        if not link_data.get('paw'):
            raise JsonHttpBadRequest('\'paw\' is a required field for link creation.')

    @staticmethod
    def _require_command(command: str):
        """Refuse a link without a command: raises JsonHttpBadRequest if `command` is empty or None."""
        if not command:
            raise JsonHttpBadRequest('\'command\' is a required field for link executor.')

    @staticmethod
    def _is_step(ability: dict) -> bool:
        """False for a command that the user typed, also if it is sent once more as it was shown: with the ability it got then."""
        return bool(ability) and ability.get('name') != MANUAL_COMMAND

    def _require_values(self, encoded_command: str):
        """A planner gives no step whose command still has a variable."""
        planning_svc = self.services['planning_svc']
        unset = set(planning_svc.re_variable.findall(planning_svc.decode_bytes(encoded_command)))
        if unset:
            raise JsonHttpBadRequest(f"No value for {', '.join(sorted(unset))}. Write the values into the command, or add the facts to 'used'.")

    async def _hide_command(self, operation: Operation, agent: Agent, link: Link) -> None:
        """Change the command with the obfuscator of the operation, as in a step that a planner gave. A command that a user typed stays as it is."""
        notes = []
        if not await self.services['planning_svc']._obfuscate_links(agent, operation.obfuscator, [link], notes):
            raise JsonHttpBadRequest(f'Agent {agent.paw} cannot run this step: {notes[0][-1]}')

    async def get_agent(self, operation: Operation, data: dict):
        paw = data['paw']
        try:
            agent = [a for a in operation.agents if a.paw == paw][0]
        except IndexError:
            raise JsonHttpNotFound(f'Agent {data["paw"]} was not found.')
        return agent

    def get_agents(self, operation: dict):
        """The agents of the links of an operation, each with its links and the host on which it got the last one. An agent
        that was deleted is neither alive nor trusted."""
        agents = {}
        chain = operation.get('chain', [])
        owner = self.find_object('operations', {'id': operation.get('id')})
        for link in chain:
            paw = link.get('paw')
            if not paw:
                continue
            if paw not in agents:
                stored, known = self._find_agents_of_link(owner, link)
                agent_obj = stored or known
                tmp_agent = agent_obj.display if agent_obj else self._describe_agent_by_link(link)
                if not stored:
                    tmp_agent.update(status=self._get_status_of_lost_agent(owner, link), trusted=False)
                tmp_agent['links'] = []
                agents[paw] = tmp_agent
            agents[paw]['links'].append(link)
            agents[paw]['host'] = link.get('host') or agents[paw]['host']
        return agents

    def _find_agents_of_link(self, operation: Operation | None, link: dict) -> tuple[Agent | None, Agent | None]:
        """The agent on the server, and the one that the operation knows, also after it was deleted. An agent of the other team
        can have the same paw. It counts only if it is in the list of the operation. Without an operation there is none."""
        if not operation:
            return None, None
        paw, access = link.get('paw'), operation.access
        listed = [agent for agent in operation.agents if agent.paw == paw]
        used = [agent for agent in operation.agents_used.values() if agent.paw == paw and not agent.belongs_to_other_team(access)]
        stored = self.find_object('agents', {'paw': paw})
        if stored and stored not in listed and stored.belongs_to_other_team(access):
            stored = None
        return stored, next(iter(listed + used), None)

    def _get_status_of_lost_agent(self, operation: Operation | None, link: dict) -> str:
        """The operation has no such agent any more. It still runs if it only left with the other team: then the server had
        the agent with this paw before the link was made."""
        agent = self.find_object('agents', {'paw': link.get('paw')}) if operation else None
        return agent.status if agent and agent.created.strftime(self.TIME_FORMAT) <= (link.get('decide') or '') else 'dead'

    @staticmethod
    def _describe_agent_by_link(link: dict) -> dict:
        """What a link tells about its agent. The other fields have the values of an agent that does not report them."""
        told = dict(paw=link.get('paw'), host=link.get('host'), platform=(link.get('executor') or {}).get('platform'))
        agent = Agent(**{name: value for name, value in told.items() if value})
        return AgentSchema(only=[*told, 'display_name', 'host_ip_addrs', 'privilege']).dump(agent)

    async def get_hosts(self, operation: dict, access: dict):
        """The hosts of the links of an operation. A host is described by the first of these that there is: the agent of the
        link, another agent on this host that matches the caller's access, the agent of the link as the operation knows it, and
        the link. An agent that is on another host now does not count."""
        hosts = {}
        chain = operation.get('chain', [])
        owner = self.find_object('operations', {'id': operation.get('id')})
        for link in chain:
            host = link.get('host')
            if not host:
                continue
            if host not in hosts:
                stored, known = self._find_agents_of_link(owner, link)
                others = [agent for agent in self.find_objects('agents', {'host': host, **access})
                          if owner and not agent.belongs_to_other_team(owner.access)]
                agent_obj = next((agent for agent in (stored, *others, known) if agent and agent.host == host), None)
                tmp_agent = agent_obj.display if agent_obj else self._describe_agent_by_link(link)
                tmp_host = {
                    'host': tmp_agent.get('host'),
                    'host_ip_addrs': tmp_agent.get('host_ip_addrs'),
                    'platform': tmp_agent.get('platform'),
                    'reachable_hosts': await self.get_reachable_hosts(agent=tmp_agent, access=access)
                }
                hosts[host] = tmp_host
        return hosts

    async def get_reachable_hosts(self, agent: dict = None, operation: dict = None, access: dict = None):
        """
        NOTE: When agent is supplied, only hosts discovered by agent
        are retrieved. When access is supplied, only hosts that match it are.
        """
        trait_names = BaseWorld.get_config('reachable_host_traits') or []
        paws = ()

        if agent is not None:
            paws = paws + (agent.get('paw'),)
        else:
            for agent in operation.get('host_group', []):
                paw = agent.get('paw')
                if paw:
                    paws = paws + (paw,)

        hosts = []
        for trait in trait_names:
            fqdns = await self.services['knowledge_svc'].get_facts({
                'trait': trait,
                'collected_by': paws,
            })
            for name in fqdns:
                if not access or name.match(access):
                    hosts.append(name.value)

        return hosts

    def build_executor(self, data: dict, agent: Agent):
        """Make the executor for a command that a user adds.

        :param data: fields of the executor; a missing timeout becomes 60 seconds, a missing platform that of the agent
        :param agent: the Agent that is to run the command
        :return: the Executor
        :raises marshmallow.ValidationError: a field has no valid value
        """
        if not data.get('timeout'):
            data['timeout'] = 60
        if data.get('platform') is None:
            data['platform'] = agent.platform
        executor = ExecutorSchema().load(data)
        return executor

    def build_ability(self, data: dict, executor: Executor):
        """Make the ability for a command that a user adds. Fields that data does not have get values that mark a manual command.

        :param data: fields of the ability, filled up in place; its executors are replaced
        :param executor: the one Executor that the ability gets
        :return: the Ability, which is not stored
        :raises marshmallow.ValidationError: a field has no valid value
        """
        if not data.get('ability_id'):
            data['ability_id'] = str(uuid.uuid4())
        if not data.get('tactic'):
            data['tactic'] = 'auto-generated'
        if not data.get('technique_id'):
            data['technique_id'] = 'auto-generated'
        if not data.get('technique_name'):
            data['technique_name'] = 'auto-generated'
        if not data.get('name'):
            data['name'] = MANUAL_COMMAND
        if not data.get('description'):
            data['description'] = 'Manual command ability'
        data['executors'] = [ExecutorSchema().dump(executor)]
        ability = AbilitySchema().load(data)
        return ability
