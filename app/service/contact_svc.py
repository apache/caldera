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
import re
from collections import defaultdict
from datetime import datetime, timezone
from base64 import b64decode
from typing import Any, Callable

from app.objects.c_agent import Agent
from app.objects.secondclass.c_instruction import Instruction
from app.objects.secondclass.c_result import Result
from app.service.interfaces.i_contact_svc import ContactServiceInterface
from app.utility.background_task import run_in_background
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld
from app.utility.depth_limit import check_depth

STOP_TIMEOUT = 5  # seconds that the contacts get to stop, all together


def report(func):
    """Decorator for the method that takes a beacon: notes in the report of the contact which commands the agent was given and when.

    :param func: async method of ContactService that returns an agent and its instructions
    :return: a method that returns the same
    """
    async def wrapper(*args, **kwargs):
        """Take a beacon of an agent, answer with what it is to run, and note that in the report of its contact.

        :param args: the contact service
        :param kwargs: fields of the agent, such as paw, host, platform and contact, and 'results', a list with what its commands gave
        :return: tuple of the agent and the list of its instructions
        """
        agent, instructions = await func(*args, **kwargs)
        log = dict(paw=agent.paw, instructions=[BaseWorld.decode_bytes(i.command) for i in instructions],
                   date=BaseWorld.get_current_timestamp())
        args[0].report[agent.contact.upper()].append(log)
        args[0].report_access[agent.paw].add(agent.access)
        return agent, instructions

    return wrapper


class ContactService(ContactServiceInterface, BaseService):
    """The service behind all contacts: it starts and stops them, takes the beacons and results of agents and hands out their commands.

    It also keeps the report of what each contact gave to which agent.
    """

    PARSE_LIMIT = 60  # seconds after which a link counts as finished even if its output is still being parsed

    def __init__(self):
        """Start without contacts and tunnels. The report holds, by contact name, what each beacon got. Registers itself as contact_svc."""
        self.log = self.add_service('contact_svc', self)
        self.contacts = []
        self.tunnels = []
        self.report = defaultdict(list)
        self.report_access = defaultdict(set)  # by paw, kept when the agent is deleted

    async def register_contact(self, contact):
        try:
            await self._start_c2_channel(contact=contact)
            self.log.debug('Registered contact: %s' % contact.name)
        except Exception as e:
            self.log.error('Failed to start %s contact: %s' % (contact.name, e))

    async def deregister_contacts(self):
        """Stop all contacts at the same time. One that fails, or is not done after STOP_TIMEOUT, is logged and left:
        the server saves its state after this, so no contact may hold it up."""
        stops = {asyncio.ensure_future(self._stop_c2_channel(contact=contact)): contact for contact in self.contacts}
        if stops:
            await asyncio.wait(stops, timeout=STOP_TIMEOUT)
        for stop, contact in stops.items():
            if not stop.done():
                self.log.error('Failed to stop %s contact: not done after %s seconds' % (contact.name, STOP_TIMEOUT))
            elif stop.cancelled():
                self.log.error('Failed to stop %s contact: cancelled' % contact.name)
            elif stop.exception():
                self.log.error('Failed to stop %s contact: %s' % (contact.name, stop.exception()))
            else:
                self.log.debug('Deregistered contact: %s' % contact.name)

    async def register_tunnel(self, tunnel):
        try:
            await self._start_c2_tunnel(tunnel=tunnel)
            self.log.debug('Registered contact tunnel: %s', tunnel.name)
        except Exception as e:
            self.log.exception('Failed to start %s contact tunnel: %s', tunnel.name, e)

    @report
    async def handle_heartbeat(self, **kwargs):
        """Take the beacon of an agent, store its results and return what it has to run now. Contacts call this for each beacon.

        An agent that the server does not know is stored, joins the running operations of its group and gets its first commands, unless it had them before.

        :param kwargs: fields of the beacon, such as paw, host, platform and contact; `results` is a list of mappings with the ID and output of commands
        :return: the Agent and a list of Instruction objects; the list is empty if the beacon had results
        :raises marshmallow.ValidationError: the beacon has too many levels, or a new agent has a field with a wrong value
        """
        check_depth(kwargs)
        results = kwargs.pop('results', None) or []
        old_paw = kwargs.get('paw')
        if old_paw:
            kwargs['paw'] = await self._sanitize_paw(old_paw)
        for agent in await self.get_service('data_svc').locate('agents', dict(paw=kwargs.get('paw', None))):
            await agent.heartbeat_modification(**kwargs)
            self.log.debug('Incoming %s beacon from %s' % (agent.contact, agent.paw))
            await self._save_results(agent, results)
            if results:
                return agent, []
            return agent, await self._get_instructions(agent)
        agent = await self.get_service('data_svc').store(
            Agent.load(dict(sleep_min=self.get_seconds('sleep_min', name='agents'),
                            sleep_max=self.get_seconds('sleep_max', name='agents'),
                            watchdog=self.get_seconds('watchdog', name='agents'),
                            **kwargs))
        )
        await self._add_agent_to_operation(agent)
        self.log.debug('First time %s beacon from %s' % (agent.contact, agent.paw))
        data_svc = self.get_service('data_svc')
        if not self.get_service('app_svc').was_served_before(agent):
            await agent.bootstrap(data_svc)
            if agent.deadman_enabled:
                self.log.debug("Agent %s can accept deadman abilities. Will return any available deadman abilities." %
                               agent.paw)
                await agent.deadman(data_svc)
        await self.get_service('event_svc').fire_event(exchange='agent', queue='added', agent=agent.display)
        if results:  # The agent was deleted, but its program still runs.
            await self._save_results(agent, results, own_only=True)
            return agent, []
        return agent, await self._get_instructions(agent)

    def get_report(self, contact: str, access: dict = None) -> list:
        """Takes a contact's name in the report and the caller's access -> the entries of the agents that the caller may
        access. If a paw had agents of both teams, or no agent with it is known, only a caller with access to both teams
        gets its entries. access=None, the trusted in-process path, gets every entry."""
        entries = self.report.get(contact, [])
        if access is None:
            return entries
        allowed, both_teams = set(access.get('access') or ()), {self.Access.RED, self.Access.BLUE}
        return [entry for entry in entries if self.report_access.get(entry.get('paw'), both_teams) <= allowed]

    def get_reports_by_team(self) -> dict:
        """The whole report in parts: {access of a team: {contact: the entries that get_report gives to this team}}, and under
        None the entries that only a caller with access to both teams gets."""
        parts = {self.Access.RED: defaultdict(list), self.Access.BLUE: defaultdict(list), None: defaultdict(list)}
        for contact, entries in self.report.items():
            for entry in entries:
                teams = self.report_access.get(entry['paw'], ())
                parts[next(iter(teams)) if len(teams) == 1 else None][contact].append(entry)
        return parts

    async def build_filename(self):
        return self.get_config(name='agents', prop='implant_name')

    async def get_contact(self, name):
        contact = [c for c in self.contacts if c.name == name]
        return contact[0]

    async def get_tunnel(self, name):
        tunnel = [t for t in self.tunnels if t.name == name]
        return tunnel[0] if len(tunnel) > 0 else None

    async def _sanitize_paw(self, input_paw):
        """
        Remove any characters from the given paw that do not fall in the following set:
            - alphanumeric characters
            - hyphen, underscore, period
        """
        return re.sub(r'[^\w.\-]', '', input_paw)

    async def _save_results(self, agent, results, own_only=False):
        """Store the results that an agent sends. With own_only, a result counts as unknown if its command was
        not for this agent."""
        app_svc, unknown = self.get_service('app_svc'), 0
        for result in results:
            operation, link = await app_svc.find_op_with_link(result['id']), await app_svc.find_link(result['id'])
            if not (operation or link) or (own_only and (not link or link.paw != agent.paw)):
                unknown += 1
                continue
            self.log.debug('Received result for link %s from agent %s via contact %s' % (result['id'], agent.paw,
                                                                                         agent.contact))
            await self._save(Result.read(result))
            access = operation.access if operation else self.Access.RED
            await self.get_service('event_svc').fire_event(exchange='link', queue='completed', agent=agent.display,
                                                           pid=result.get('pid', 0), link_id=result['id'],
                                                           access=access.value)
        if unknown:
            self.log.warning('Dropped %d result(s) for unknown links from agent %.100s', unknown, agent.paw)

    async def _save(self, result):
        """Store result, the Result of a command: its output as a file, and its status, process ID and finish time in the link, if there is one.

        Parsing the output goes on in the background, and the link finishes after it. Errors are logged, not raised.
        """
        try:
            link = await self.get_service('app_svc').find_link(result.id)
            if link:
                link.pid = self._convert(int, result, 'pid', 0)
                finish = self.get_service('data_svc').get_current_timestamp()
                parsing = None
                try:
                    parsing = await self._save_link_result(link, result)
                finally:
                    if parsing:
                        run_in_background(self._finish_after_parsing(link, finish, parsing), 'Parsing the output of link %s' % link.id)
                    else:
                        link.finish = finish
            else:
                command_results = json.dumps(dict(
                    stdout=self.decode_bytes(result.output, strip_newlines=False),
                    stderr=self.decode_bytes(result.stderr, strip_newlines=False),
                    exit_code=result.exit_code))
                encoded_command_results = self.encode_string(command_results)
                self.get_service('file_svc').write_result_file(result.id, encoded_command_results)
        except Exception as e:
            self.log.exception(f'Unexpected error occurred while saving link - {e}')

    def _convert(self, function: Callable, result: Result, name: str, default: Any) -> Any:
        """Convert a field of a result. If it has another form, the log says so, and the rest of the result is kept."""
        try:
            return function(getattr(result, name))
        except (OverflowError, TypeError, ValueError):
            self.log.warning('The result of link %s has no valid %s: %.100r', result.id, name, getattr(result, name))
            return default

    async def _save_link_result(self, link, result):
        """Store what the agent reported. Returns the coroutine that parses the output, if there is anything to parse."""
        link.set_result(self._convert(int, result, 'status', link.states['ERROR']), result.exit_code)
        if result.agent_reported_time:
            link.agent_reported_time = self._convert(self.get_timestamp_from_string, result, 'agent_reported_time', None)
        if result.output or result.stderr:
            result.output = await self._postprocess_link_result(result.output, link)
            command_results = json.dumps(dict(
                stdout=self.decode_bytes(result.output, strip_newlines=False),
                stderr=self.decode_bytes(result.stderr, strip_newlines=False),
                exit_code=result.exit_code))
            encoded_command_results = self.encode_string(command_results)
            self.get_service('file_svc').write_result_file(result.id, encoded_command_results)
            link.output = True  # Not before the file is there: the reports read it.
            operation = await self.get_service('app_svc').find_op_with_link(result.id)
            if not operation and not link.executor.parsers:
                agent = await self.get_service('data_svc').locate('agents', dict(paw=link.paw))
                return self.get_service('learning_svc').learn(await agent[0].all_facts(), link, result.output)
            elif not operation:
                return link.parse(None, result.output)
            elif link.executor.parsers:
                return link.parse(operation, result.output)
            elif operation.use_learning_parsers:
                all_facts = await operation.all_facts()
                return self.get_service('learning_svc').learn(all_facts, link, result.output, operation)

    async def _finish_after_parsing(self, link, finish, parsing):
        """Mark a link as finished once its output was parsed, so that planners see the new facts.

        A parser that fails, or takes longer than PARSE_LIMIT, does not keep the operation waiting.
        """
        limit = asyncio.get_running_loop().call_later(self.PARSE_LIMIT, self._finish_before_parsed, link, finish)
        try:
            await parsing
        except Exception as e:
            self.log.exception('Could not parse the output of link %s: %s' % (link.id, e))
        finally:
            limit.cancel()
            link.finish = finish

    def _finish_before_parsed(self, link, finish):
        """Give the link the finish time although its output is still being parsed, and say so in the log. Called after PARSE_LIMIT seconds."""
        self.log.warning('Output of link %s is still being parsed after %s seconds, going on without it'
                         % (link.id, self.PARSE_LIMIT))
        link.finish = finish

    async def _postprocess_link_result(self, result, link):
        """Let the plugin for the executor, if there is one, read the output. If it cannot, the output stays as the agent sent it."""
        try:
            if link.executor.name in link.ability.HOOKS:
                return self.encode_string(await link.ability.HOOKS[link.executor.name].postprocess(b64decode(result)))
        except Exception as e:
            self.log.error('The plugin for the executor %s could not read the output of link %s: %r', link.executor.name, link.id, e)
        return result

    async def _start_c2_channel(self, contact):
        """Run start() of the contact in the background and add it to the contacts of the server. An error in start() is logged."""
        run_in_background(contact.start(), 'The %s contact' % contact.name)
        self.contacts.append(contact)

    async def _start_c2_tunnel(self, tunnel):
        """Run start() of the tunnel in the background and add it to the tunnels of the server. An error in start() is logged."""
        run_in_background(tunnel.start(), 'The %s tunnel' % tunnel.name)
        self.tunnels.append(tunnel)

    async def _stop_c2_channel(self, contact):
        if hasattr(contact, 'stop'):
            await contact.stop()

    async def _get_instructions(self, agent):
        """Collect the commands that wait for the agent, from the running operations and from those given to it directly.

        Each of them is marked as collected. While the server is stopping, nothing is handed out.

        :param agent: Agent that has just sent a beacon
        :return: list of Instruction objects
        """
        ops = [op for op in await self.get_service('data_svc').locate('operations', match=dict(finish=None))
               if not op.belongs_to_other_team(agent.access)]  # another agent may have had this paw before
        instructions = []
        for operation, link in [(op, c) for op in ops for c in op.chain if c.paw == agent.paw and c.is_open()]:
            if operation.allows_link(link):
                instructions.append(self._convert_link_to_instruction(link))
        # allows_link() may just have refused a link that is in both lists
        own_links = [s_link for s_link in agent.links if s_link.is_open()]
        for link in own_links:
            instructions.append(self._convert_link_to_instruction(link))
        if instructions and not self.get_service('app_svc').note_commands_given(agent, own_links):
            return []
        return instructions

    @staticmethod
    def _convert_link_to_instruction(link):
        link.collect = datetime.now(timezone.utc)
        payloads = [] if link.cleanup else link.executor.payloads
        uploads = [] if link.cleanup else link.executor.uploads
        return Instruction(id=link.unique,
                           sleep=link.jitter,
                           command=link.command,
                           executor=link.executor.name,
                           timeout=link.executor.timeout,
                           payloads=payloads,
                           uploads=uploads,
                           deadman=link.deadman,
                           delete_payload=link.ability.delete_payload)

    async def _add_agent_to_operation(self, agent):
        """Determine which operation(s) incoming agent belongs to and
        add it to operation.

        Note: Agent is added immediately to operation, as certain planners
        may execute single links at a time before relinquishing control back
        to c_operation.run() (when previously the operation was updated with
        new agents), and during those link executions, new agents may arise
        which the planner needs to be aware of.
        """
        for op in await self.get_service('data_svc').locate('operations', match=dict(finish=None)):
            if op.group == agent.group or not op.group:
                await op.update_operation_agents(self.get_services())
