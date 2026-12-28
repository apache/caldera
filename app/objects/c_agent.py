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

import re
from base64 import b64decode
from datetime import datetime, timezone
from urllib.parse import urlparse

import marshmallow as ma

from app.objects.interfaces.i_object import FirstClassObjectInterface
from app.objects.secondclass.c_link import Link, LinkSchema
from app.objects.secondclass.c_fact import OriginType
from app.utility.base_object import BaseObject
from app.utility.base_planning_svc import BasePlanningService
from app.utility.base_service import BaseService


class AgentFieldsSchema(ma.Schema):
    """The fields of an agent, without making an Agent of them. It checks what an agent reports and what a user changes; AgentSchema extends it to load agents."""

    paw = ma.fields.String(allow_none=True)
    sleep_min = ma.fields.Integer()
    sleep_max = ma.fields.Integer()
    watchdog = ma.fields.Integer()
    group = ma.fields.String()
    architecture = ma.fields.String()
    platform = ma.fields.String()
    server = ma.fields.String()
    upstream_dest = ma.fields.String(allow_none=True)
    username = ma.fields.String()
    location = ma.fields.String()
    pid = ma.fields.Integer()
    ppid = ma.fields.Integer()
    trusted = ma.fields.Boolean()
    executors = ma.fields.List(ma.fields.String())
    privilege = ma.fields.String()
    exe_name = ma.fields.String()
    host = ma.fields.String()
    contact = ma.fields.String()
    proxy_receivers = ma.fields.Dict(keys=ma.fields.String(), values=ma.fields.List(ma.fields.String()),
                                     allow_none=True)
    proxy_chain = ma.fields.List(ma.fields.List(ma.fields.String()), allow_none=True)
    origin_link_id = ma.fields.String()
    deadman_enabled = ma.fields.Boolean(allow_none=True)
    available_contacts = ma.fields.List(ma.fields.String(), allow_none=True)
    host_ip_addrs = ma.fields.List(ma.fields.String(), allow_none=True)

    display_name = ma.fields.String(dump_only=True)
    created = ma.fields.DateTime(format=BaseObject.TIME_FORMAT, dump_only=True)
    last_seen = ma.fields.DateTime(format=BaseObject.TIME_FORMAT, dump_only=True)
    links = ma.fields.List(ma.fields.Nested(LinkSchema), dump_only=True)
    pending_contact = ma.fields.String()

    status = ma.fields.String(dump_only=True)

    @ma.pre_load
    def remove_nulls(self, in_data, **_):
        """Before loading, leave out each field of in_data that is None, so that it counts as not given. What is no dictionary is returned as it is."""
        return {k: v for k, v in in_data.items() if v is not None} if isinstance(in_data, dict) else in_data

    @ma.pre_load
    def remove_properties(self, data, **_):
        """Before loading, take the fields out of data that only the server sets: display_name, created, last_seen, links and status. So a shown agent can be loaded."""
        if isinstance(data, dict):
            data.pop('display_name', None)
            data.pop('created', None)
            data.pop('last_seen', None)
            data.pop('links', None)
            data.pop('status', None)
        return data


class AgentSchema(AgentFieldsSchema):

    @ma.post_load
    def build_agent(self, data, **kwargs):
        return None if kwargs.get('partial') is True else Agent(**data)


class Agent(FirstClassObjectInterface, BaseObject):
    """A program on a target that calls the server, gets commands and sends their results. It holds what the program last reported, the settings that a user can change,
    and the links that it got without an operation.
    """

    schema = AgentSchema()
    load_schema = AgentSchema(partial=['paw', 'origin_link_id'])
    PARTS_APART = ('links',)

    RESERVED = dict(server='#{server}', group='#{group}', agent_paw='#{paw}', location='#{location}',
                    exe_name='#{exe_name}', upstream_dest='#{upstream_dest}',
                    payload=re.compile('#{payload:(.*?)}', flags=re.DOTALL))

    # What an update can change. An agent reports the rest about itself.
    SETTINGS = ('group', 'trusted', 'sleep_min', 'sleep_max', 'watchdog', 'pending_contact')

    # An agent restored from a data/object_store saved before these attributes existed has neither.
    _marked_for_stop = False
    _stop_delivered = False
    _noted_status = None

    @property
    def unique(self):
        return self.hash(self.paw)

    @property
    def display_name(self):
        return '{}${}'.format(self.host, self.username)

    @property
    def status(self):
        """Whether the agent still calls: 'alive', 'dead', or 'pending kill' if it is to stop and has not been told yet.

        It is dead when it was told to stop, or has been silent for longer than its sleep_max and the setting untrusted_timer together.
        """
        now = datetime.now(timezone.utc)
        untrusted_buffer = self.get_seconds('untrusted_timer', name='agents')
        time_diff = (now - self.last_seen).total_seconds()
        expired = time_diff > int(self.sleep_max) + untrusted_buffer
        if self._marked_for_stop:
            # If agent hasn't received the stop instruction yet in a beacon response, it's still pending stop
            # Otherwise, if agent has received the stop instruction or takes too long to beacon back, mark as dead
            return 'dead' if self._stop_delivered or expired else 'pending kill'
        else:
            # If agent hasn't beaconed in since max beacon time + untrusted timer, mark as dead
            return 'dead' if expired else 'alive'

    def note_status(self) -> None:
        """Make a new status a change of the agent, also when only time has passed."""
        status = self.status
        if status != self._noted_status:
            self._noted_status = status

    @classmethod
    def is_global_variable(cls, variable):
        if variable.startswith('payload:'):
            return True
        if variable == 'payload':
            return False
        if variable in cls.RESERVED:
            return True
        return False

    def __init__(self, sleep_min=30, sleep_max=60, watchdog=0, platform='unknown', server='unknown', host='unknown',
                 username='unknown', architecture='unknown', group='red', location='unknown', pid=0, ppid=0,
                 trusted=True, executors=(), privilege='User', exe_name='unknown', contact='unknown', paw=None,
                 proxy_receivers=None, proxy_chain=None, origin_link_id='', deadman_enabled=False,
                 available_contacts=None, host_ip_addrs=None, upstream_dest=None, pending_contact=None):
        """An agent as its first beacon describes it. Without a paw it gets a random one. The group 'blue' makes it an agent of the blue team, any other of the red team.

        sleep_min and sleep_max are the shortest and longest pause between two beacons, watchdog the time without a server before it ends (0: never), all in seconds.
        platform, host, username, architecture, location (path of its file), exe_name, pid, ppid and privilege ('User' or 'Elevated') describe the host and the process.
        server is the address of Caldera, upstream_dest that of the next hop to it (default: the server). executors are the names of the shells it can use.
        contact is the way it calls in, available_contacts are all it knows, pending_contact is the one it is to change to. host_ip_addrs are the addresses of its host.
        proxy_receivers maps a peer-to-peer protocol to the addresses it listens on. proxy_chain lists the hops to the server, each as paw, address and protocol.
        trusted is False for an agent that operations leave out. origin_link_id is the link whose command started it. deadman_enabled tells if it can run abilities before it ends.
        """
        super().__init__()
        self.paw = paw if paw else self.generate_name(size=6)
        self.host = host
        self.username = username
        self.group = group
        self.architecture = architecture
        self.platform = platform.lower()
        url = urlparse(server)
        self.server = '%s://%s:%s' % (url.scheme, url.hostname, url.port)
        self.location = location
        self.pid = pid
        self.ppid = ppid
        self.trusted = trusted
        self.created = datetime.now(timezone.utc)
        self.last_seen = self.created
        self.last_trusted_seen = self.created
        self.executors = executors
        self.privilege = privilege
        self.exe_name = exe_name
        self.sleep_min = int(sleep_min)
        self.sleep_max = int(sleep_max)
        self.watchdog = int(watchdog)
        self.contact = contact
        self.links = []
        self.access = self.Access.BLUE if group == 'blue' else self.Access.RED
        self.proxy_receivers = proxy_receivers if proxy_receivers else dict()
        self.proxy_chain = proxy_chain if proxy_chain else []
        self.origin_link_id = origin_link_id
        self.deadman_enabled = deadman_enabled
        self.available_contacts = available_contacts if available_contacts else [self.contact]
        self.pending_contact = pending_contact if pending_contact else contact
        self.host_ip_addrs = host_ip_addrs if host_ip_addrs else []
        if upstream_dest:
            upstream_url = urlparse(upstream_dest)
            self.upstream_dest = '%s://%s:%s' % (upstream_url.scheme, upstream_url.hostname, upstream_url.port)
        else:
            self.upstream_dest = self.server
        self._executor_change_to_assign = None
        self.log = self.create_logger('agent')
        self._marked_for_stop = False
        self._stop_delivered = False

    def __setstate__(self, saved):
        """Restores an agent from the attributes in saved, the state that pickle kept, and makes sure that `trusted` is True or False."""
        self.__dict__.update(saved)
        self.trusted = bool(self.trusted)  # versions up to 5.3.0 stored 0 for an agent that was no longer trusted

    def store(self, ram):
        """Add this agent to the stored ones. If one with the same paw is stored, that one stays and only takes over the fields in SETTINGS.

        :param ram: the stored objects of the data service, by kind
        :return: the stored agent
        """
        existing = self.retrieve(ram['agents'], self.unique)
        if not existing:
            ram['agents'].append(self)
            self.mark_changed()  # it is new to everybody, however long ago it was made
            return self.retrieve(ram['agents'], self.unique)
        for name in self.SETTINGS:
            existing.update(name, getattr(self, name))
        return existing

    async def calculate_sleep(self):
        return self.jitter('%d/%d' % (self.sleep_min, self.sleep_max))

    async def capabilities(self, abilities):
        """Get abilities that the agent is capable of running
        :param abilities: List of abilities to check agent capability
        :type abilities: List[Ability]
        :return: List of abilities the agents is capable of running
        :rtype: List[Ability]
        """
        capabilities = []
        for ability in abilities:
            if self.privileged_to_run(ability) and ability.find_executors(self.executors, self.platform):
                capabilities.append(ability)
        return capabilities

    async def get_preferred_executor(self, ability):
        """Get preferred executor for ability
        Will return None if the agent is not capable of running any
        executors in the given ability.
        :param ability: Ability to get preferred executor for
        :type ability: Ability
        :return: Preferred executor or None
        :rtype: Union[Executor, None]
        """
        potential_executors = ability.find_executors(self.executors, self.platform)
        if not potential_executors:
            return None

        preferred_executor_name = self._get_preferred_executor_name()
        for executor in potential_executors:
            if executor.name == preferred_executor_name:
                return executor
        return potential_executors[0]

    async def heartbeat_modification(self, **kwargs):
        """Update the agent with what it reports about itself. An agent has only values that its first beacon can bring too: another
        one is left out, and the log names its field."""
        schema = AgentFieldsSchema(partial=True, unknown=ma.EXCLUDE)
        try:
            kwargs = schema.load(kwargs)
        except ma.ValidationError as e:
            self.log.warning('Agent %s: these fields of a beacon have no valid value: %s', self.paw, ', '.join(e.messages))
            kwargs = {name: value for name, value in e.valid_data.items() if name not in e.messages}
        now = datetime.now(timezone.utc)
        self.last_seen = now
        if self.trusted:
            self.last_trusted_seen = now
        self.update('pid', kwargs.get('pid'))
        self.update('ppid', kwargs.get('ppid'))
        self.update('server', kwargs.get('server'))
        self.update('exe_name', kwargs.get('exe_name'))
        self.update('location', kwargs.get('location'))
        self.update('privilege', kwargs.get('privilege'))
        self.update('host', kwargs.get('host'))
        self.update('username', kwargs.get('username'))
        self.update('architecture', kwargs.get('architecture'))
        self.update('platform', kwargs.get('platform'))
        self.update('proxy_receivers', kwargs.get('proxy_receivers'))
        self.update('proxy_chain', kwargs.get('proxy_chain'))
        self.update('deadman_enabled', kwargs.get('deadman_enabled'))
        self.update('contact', kwargs.get('contact'))
        self.update('host_ip_addrs', kwargs.get('host_ip_addrs'))
        self.update('upstream_dest', kwargs.get('upstream_dest'))
        if not self._executor_change_to_assign:
            # Don't update executors if we're waiting to assign an executor change to the agent.
            self.update('executors', kwargs.get('executors'))

        # Check if agent has been marked to stop
        if self._marked_for_stop and not self._stop_delivered:
            self._stop_delivered = True

    async def gui_modification(self, **kwargs):
        loaded = AgentFieldsSchema(only=('group', 'trusted', 'sleep_min', 'sleep_max', 'watchdog', 'pending_contact')).load(kwargs)
        for k, v in loaded.items():
            self.update(k, v)

    async def kill(self):
        """Mark the agent to stop. With its next beacon it gets a watchdog of 1 and a sleep time of 3 seconds; until then its status is 'pending kill'."""
        self.update('watchdog', 1)
        self.update('sleep_min', 3)
        self.update('sleep_max', 3)

        self._marked_for_stop = True
        self._stop_delivered = False

    def replace(self, encoded_cmd, file_svc):
        decoded_cmd = b64decode(encoded_cmd).decode('utf-8', errors='ignore').replace('\n', '')
        decoded_cmd = decoded_cmd.replace(self.RESERVED['server'], self.server)
        decoded_cmd = decoded_cmd.replace(self.RESERVED['group'], self.group)
        decoded_cmd = decoded_cmd.replace(self.RESERVED['agent_paw'], self.paw)
        decoded_cmd = decoded_cmd.replace(self.RESERVED['location'], self.location)
        decoded_cmd = decoded_cmd.replace(self.RESERVED['exe_name'], self.exe_name)
        decoded_cmd = decoded_cmd.replace(self.RESERVED['upstream_dest'], self.upstream_dest)
        decoded_cmd = self._replace_payload_data(decoded_cmd, file_svc)
        return decoded_cmd

    def privileged_to_run(self, ability):
        """Rights that Caldera does not know are none that an agent has."""
        if not ability.privilege:
            return True
        known, needed = self.Privileges.__members__, str(ability.privilege)
        return needed in known and known.get(self.privilege, self.Privileges.User).value >= known[needed].value

    async def bootstrap(self, data_svc):
        """Give the agent the abilities of the setting bootstrap_abilities. The contact service calls this at the first beacon of a new agent.

        :param data_svc: the data service, to look up the abilities
        """
        await self._task_configured_abilities(data_svc, 'bootstrap_abilities')

    async def deadman(self, data_svc):
        """Give the agent the abilities of the setting deadman_abilities, which it keeps and runs right before it ends.

        The contact service calls this at the first beacon of a new agent that supports it.

        :param data_svc: the data service, to look up the abilities
        """
        await self._task_configured_abilities(data_svc, 'deadman_abilities', deadman=True)

    async def task(self, abilities, obfuscator, facts=(), deadman=False, notes=None):
        """Give the agent the commands of abilities. One that cannot be obfuscated is left out. If that leaves none, the facts are not kept either.

        :param notes: A list that gets the reasons, see BasePlanningService.trim_links(). With it the agent gets all of the commands or none
        """
        if not self.executors:
            return []

        bps = BasePlanningService()
        preferred_executor_name = self._get_preferred_executor_name()

        links = []
        for ability in await self.capabilities(abilities):
            executors = [ex for ex in ability.find_executors(self.executors, self.platform) if ex.command]
            executors = sorted(executors, key=lambda ex: ex.name == preferred_executor_name, reverse=True)

            for executor in executors:
                ex_links = [Link.load(dict(command=self.encode_string(executor.test), paw=self.paw, ability=ability,
                                           executor=executor, deadman=deadman))]
                valid_links = await bps.add_test_variants(links=ex_links, agent=self, facts=facts, trim_unset_variables=True)
                if valid_links:
                    links.extend(valid_links)
                    break

        obfuscated = await bps._obfuscate_links(self, obfuscator, links, notes)
        if len(obfuscated) < len(links) and (notes is not None or not obfuscated):
            return []
        knowledge_svc_handle = BaseService.get_service('knowledge_svc')
        for fact in facts:
            fact.source = self.paw
            fact.origin_type = OriginType.SEEDED
            await knowledge_svc_handle.add_fact(fact)
        self.links.extend(obfuscated)
        return obfuscated

    async def all_facts(self):
        knowledge_svc_handle = BaseService.get_service('knowledge_svc')
        return await knowledge_svc_handle.get_facts(dict(source=self.paw))

    @property
    def executor_change_to_assign(self):
        return self._executor_change_to_assign

    def set_pending_executor_removal(self, executor_name):
        """Mark specified executor to remove.
        :param executor_name: name of executor for agent to remove
        :type executor_name: str
        """
        if executor_name and isinstance(executor_name, str):
            if executor_name in self.executors:
                # Remove the executor server-side so planners can generate appropriate links immediately.
                self.executors.remove(executor_name)
                self._executor_change_to_assign = dict(action='remove', executor=executor_name)
        else:
            self.log.error('Paw %s: Invalid executor name. Please provide non-empty string. Provided value: %s',
                           self.paw, executor_name)

    def set_pending_executor_path_update(self, executor_name, new_binary_path):
        """Mark specified executor to update its binary path to the new path.
        :param executor_name: name of executor for agent to update binary path
        :type executor_name: str
        :param new_binary_path: new binary path for executor to reference
        :type new_binary_path: str
        """
        if executor_name and new_binary_path and isinstance(executor_name, str) and isinstance(new_binary_path, str):
            if executor_name in self.executors:
                self._executor_change_to_assign = dict(action='update_path', executor=executor_name,
                                                       value=new_binary_path)
        else:
            self.log.error('Paw %s: Invalid format for executor name or new binary path. '
                           'Please provide non-empty strings. Provided values: %s, %s',
                           self.paw, executor_name, new_binary_path)

    def assign_pending_executor_change(self):
        """Return the executor change dict and remove pending change to assign.
        :return: Dict representing the executor change that is assigned.
        :rtype: dict(str, str)
        """
        executor_change = self.executor_change_to_assign
        self._executor_change_to_assign = None
        return executor_change

    async def _task_configured_abilities(self, data_svc, prop, deadman=False):
        """Task the agent with the abilities of a setting. One that cannot be used is logged and left out, because the agent
        checks in meanwhile."""
        for ability in await self._get_configured_abilities(data_svc, prop):
            try:
                if ability.privilege and ability.privilege not in self.Privileges.__members__:
                    raise ValueError('Caldera does not know the rights %s' % ability.privilege)
                if not await self.task([ability], obfuscator='plain-text', deadman=deadman):
                    self.log.debug('Paw %s: nothing to run in ability %s of %s', self.paw, ability.ability_id, prop)
            except Exception as e:
                self.log.error('Paw %s: ability %s of %s left out: %r', self.paw, ability.ability_id, prop, e)

    async def _get_configured_abilities(self, data_svc, prop):
        """Get the abilities named by a setting that all teams share: those of this agent's team and the shared ones."""
        abilities = []
        for i in self.get_ids(prop, name='agents'):
            for a in await data_svc.locate('abilities', match=dict(ability_id=i)):
                if a.access in (self.Access.APP, self.access):
                    abilities.append(a)
        return abilities

    def _replace_payload_data(self, decoded_cmd, file_svc):
        for uuid in re.findall(self.RESERVED['payload'], decoded_cmd):
            if self.is_uuid4(uuid):
                _, display_name = file_svc.get_payload_name_from_uuid(uuid)
                decoded_cmd = decoded_cmd.replace('#{payload:%s}' % uuid, display_name)
        return decoded_cmd

    def _get_preferred_executor_name(self):
        if 'psh' in self.executors:
            return 'psh'
        elif 'sh' in self.executors:
            return 'sh'
        return self.executors[0]
