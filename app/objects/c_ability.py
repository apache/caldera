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

import collections
import copy
import logging
import uuid

import marshmallow as ma

from app.objects.interfaces.i_object import FirstClassObjectInterface
from app.objects.secondclass.c_executor import Executor, ExecutorSchema
from app.objects.secondclass.c_requirement import RequirementSchema
from app.utility.base_object import BaseObject
from app.utility.base_world import AccessSchema
from app.utility.depth_limit import check_depth

MANUAL_COMMAND = 'Manual Command'  # The name of the ability that a command without one gets.


class AbilitySchema(ma.Schema):
    """The fields of an ability in requests and answers of the API. Loading makes an Ability; unknown fields are ignored."""

    class Meta:
        unknown = ma.EXCLUDE

    ability_id = ma.fields.String()
    tactic = ma.fields.String(load_default=None)
    technique_name = ma.fields.String(load_default=None)
    technique_id = ma.fields.String(load_default=None)
    name = ma.fields.String(load_default=None)
    description = ma.fields.String(load_default=None)
    executors = ma.fields.List(ma.fields.Nested(ExecutorSchema))
    requirements = ma.fields.List(ma.fields.Nested(RequirementSchema), load_default=None)
    privilege = ma.fields.String(load_default=None)
    repeatable = ma.fields.Bool(load_default=None)
    buckets = ma.fields.List(ma.fields.String(), load_default=None)
    additional_info = ma.fields.Dict(keys=ma.fields.String(), values=ma.fields.String())
    access = ma.fields.Nested(AccessSchema, load_default=None)
    singleton = ma.fields.Bool(load_default=None)
    plugin = ma.fields.String(load_default=None)
    delete_payload = ma.fields.Bool(load_default=None)

    @ma.pre_load
    def fix_id(self, data, **_):
        """Take the field `id` of data, the raw ability, as `ability_id`, which is the name that the schema knows. Changes data in place and returns it."""
        if isinstance(data, dict) and 'id' in data:
            data['ability_id'] = data.pop('id')
        return data

    @ma.post_load
    def build_ability(self, data, **kwargs):
        """Make the Ability after the fields are checked.

        :param data: the checked fields
        :param kwargs: marshmallow gives `partial` here
        :return: the ability, or None for a partial load, which only checks
        :raises marshmallow.ValidationError: data has an `access`, which only the server gives
        """
        if 'technique' in data:
            data['technique_name'] = data.pop('technique')
        if kwargs.get('partial') is True:
            return None
        if data.get('access'):
            raise ma.ValidationError('An ability gets its access from the user who creates it, it cannot be sent.', 'access')
        return Ability(**data)


class Ability(FirstClassObjectInterface, BaseObject):
    """One thing that an agent can do, such as listing the processes: a tactic and technique, with a command for each platform and shell.

    Adversaries list abilities by id. An operation makes links for its agents from their executors.
    """

    schema = AbilitySchema()
    display_schema = AbilitySchema()

    HOOKS = dict()

    @property
    def unique(self):
        return self.ability_id

    @property
    def executors(self):
        yield from self._executor_map.values()

    def __init__(self, ability_id='', name=None, description=None, tactic=None, technique_id=None, technique_name=None,
                 executors=(), requirements=None, privilege=None, repeatable=False, buckets=None, access=None,
                 additional_info=None, tags=None, singleton=False, plugin='', delete_payload=True, **kwargs):
        """Create an ability: what it does, in terms of ATT&CK, and the commands that do it on each platform.

        :param ability_id: ID of the ability; without one it gets a random UUID
        :param name: name that users see
        :param description: text that users see
        :param tactic: ATT&CK tactic, kept in lower case
        :param technique_id: ID of the ATT&CK technique
        :param technique_name: name of the ATT&CK technique
        :param executors: Executor objects, each with the command for one platform and one program that runs it
        :param requirements: Requirement objects that decide which facts may be used together in a command
        :param privilege: privilege that an agent needs to run it, None for any
        :param repeatable: whether an agent may run the same command more than once in an operation
        :param buckets: names under which planners group abilities
        :param access: access value of the team that may see it; without one it keeps the default of all objects
        :param additional_info: further fields as a mapping, which can also be read as attributes of the ability
        :param tags: words that mark the ability, kept as a set
        :param singleton: whether a command that has succeeded once is not run again in the operation, by any agent
        :param plugin: name of the plugin that it comes from
        :param delete_payload: whether the agent is told to delete the payloads after the command
        :param kwargs: any other fields; they are added to additional_info
        :raises marshmallow.ValidationError: additional_info has too many levels of lists and mappings
        """
        super().__init__()
        self.ability_id = ability_id if ability_id else str(uuid.uuid4())
        self.tactic = tactic.lower() if tactic else None
        self.technique_name = technique_name
        self.technique_id = technique_id
        self.name = name
        self.description = description

        self._executor_map = collections.OrderedDict()
        self.add_executors(executors)

        self.requirements = requirements if requirements else []
        self.privilege = privilege
        self.repeatable = repeatable
        self.buckets = buckets if buckets else []
        self.singleton = singleton
        if access:
            self.access = self.Access(access)
        self.additional_info = additional_info or dict()
        self.additional_info.update(**kwargs)
        check_depth(self.additional_info)
        self.tags = set(tags) if tags else set()
        self.plugin = plugin
        self.delete_payload = delete_payload

    def __getattr__(self, item):
        try:
            return super().__getattribute__('additional_info')[item]
        except KeyError:
            raise AttributeError(item)

    def store(self, ram):
        """Add this ability to the stored ones, or update the stored one with the same id. That one keeps its access.

        A new ability whose name is taken gets ' (2)' behind its name.

        :param ram: the stored objects by kind; `abilities` is used
        :return: the stored ability
        """
        existing = self.retrieve(ram['abilities'], self.unique)
        if not existing:
            name_match = [x for x in ram['abilities'] if x.name == self.name]
            if name_match:
                self.name = f'{self.name or ""} (2)'
                logging.debug(f"Collision in ability name detected for {self.ability_id} and {name_match[0].ability_id} "
                              f"({name_match[0].name}). Modifying name of the second ability to {self.name}...")
            ram['abilities'].append(self)
            return self.retrieve(ram['abilities'], self.unique)
        for field in ('tactic', 'technique_name', 'technique_id', 'privilege'):  # None is a value of these: the ability has none
            if getattr(existing, field) != getattr(self, field):
                setattr(existing, field, getattr(self, field))
        existing.update('name', self.name)
        existing.update('description', self.description)
        existing._executor_map = self._executor_map  # always there, and to compare many of them is slow
        existing.update('requirements', self.requirements)
        existing.update('repeatable', self.repeatable)
        existing.update('buckets', self.buckets)
        existing.update('tags', self.tags)
        existing.update('singleton', self.singleton)
        existing.update('plugin', self.plugin)
        existing.update('delete_payload', self.delete_payload)
        existing.update('additional_info', self.additional_info)
        return existing

    async def which_plugin(self):
        return self.plugin

    def find_executor(self, name, platform):
        return self._executor_map.get(self._make_executor_map_key(name, platform))

    def find_executors(self, names, platform):
        """Find executors for matching platform/executor names

        Only the first instance of a matching executor will be returned,
            as there should not be multiple executors matching a single
            platform/executor name pair.

        :param names: Executors to search. ex: ['psh', 'cmd']
        :type names: list(str)
        :param platform: Platform to search. ex: windows
        :type platform: str
        :return: List of executors ordered based on ordering of `names`
        :rtype: list(Executor)
        """
        executors = []
        seen_names = set()
        for name in names:
            if name in seen_names:
                continue
            seen_names.add(name)

            executor = self.find_executor(name, platform)
            if executor:
                executors.append(executor)

        return executors

    def add_executor(self, executor):
        """Add executor to map

        If the executor exists, delete the current entry and add the
            new executor to the bottom for FIFO
        """
        map_key = self._make_executor_map_key(executor.name, executor.platform)
        if map_key in self._executor_map:
            del self._executor_map[map_key]
        self._executor_map[map_key] = executor

    def add_executors(self, executors):
        """Create executor map from list of executor objects"""
        for executor in executors:
            self.add_executor(executor)

    def remove_all_executors(self):
        self._executor_map = collections.OrderedDict()

    def with_executor(self, executor: Executor) -> 'Ability':
        """A copy of this ability with the executor in the place of the one for the same shell and platform. This one stays as it is, because others may use it."""
        changed = copy.copy(self)
        changed._executor_map = collections.OrderedDict(self._executor_map)
        changed._executor_map[self._make_executor_map_key(executor.name, executor.platform)] = executor
        return changed

    async def add_bucket(self, bucket):
        if bucket not in self.buckets:
            self.buckets.append(bucket)

    @staticmethod
    def _make_executor_map_key(name, platform):
        return name, platform
