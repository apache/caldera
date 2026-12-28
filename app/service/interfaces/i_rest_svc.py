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

import abc


class RestServiceInterface(abc.ABC):
    """What the rest service offers to core and plugins: actions on objects of all kinds, which check the access of a caller if it is given. RestService implements it."""

    @abc.abstractmethod
    def persist_adversary(self, access, data):
        """
        Save a new adversary from either the GUI or REST API. This writes a new YML file into the core data/ directory.
        :param access
        :param data:
        :return: the ID of the created adversary
        """
        raise NotImplementedError

    @abc.abstractmethod
    def update_planner(self, data):
        """
        Update a new planner from either the GUI or REST API with new stopping conditions.
        This overwrites the existing YML file.
        :param data:
        :return: the ID of the created adversary
        """
        raise NotImplementedError

    @abc.abstractmethod
    def persist_ability(self, access, data):
        raise NotImplementedError

    @abc.abstractmethod
    def persist_source(self, access, data):
        raise NotImplementedError

    @abc.abstractmethod
    def delete_agent(self, data, access=None):
        """Delete the agents that match.

        :param data: values to look for, by field of an agent; with access, `paw` is needed
        :param access: access values of the caller under 'access'; None for a call from within the server, which may do everything
        :return: a fixed text, also when nothing was deleted because the caller may not access all that match
        """
        raise NotImplementedError

    @abc.abstractmethod
    def delete_ability(self, data, access=None):
        """Delete the abilities that match, and the file of the one that is named.

        :param data: values to look for, by field of an ability; `ability_id` names the file, and is needed with access
        :param access: access values of the caller under 'access'; None for a call from within the server, which may do everything
        :return: a fixed text, also when nothing was deleted because the caller may not access all that match
        """
        raise NotImplementedError

    @abc.abstractmethod
    def delete_adversary(self, data, access=None):
        """Delete the adversaries that match, and the file of the one that is named.

        :param data: values to look for, by field of an adversary; `adversary_id` names the file, and is needed with access
        :param access: access values of the caller under 'access'; None for a call from within the server, which may do everything
        :return: a fixed text, also when nothing was deleted because the caller may not access all that match
        """
        raise NotImplementedError

    @abc.abstractmethod
    def delete_operation(self, data, access=None):
        """Delete the operations that match, with the results of their commands, their facts, and a fact source of the same team that has the id of the operation.

        :param data: values to look for, by field of an operation; empty deletes nothing, and with access `id` is needed
        :param access: access values of the caller under 'access'; None for a call from within the server, which may do everything
        :return: a fixed text, also when nothing was deleted because the caller may not access all that match
        """
        raise NotImplementedError

    @abc.abstractmethod
    def display_objects(self, object_name, data):
        raise NotImplementedError

    @abc.abstractmethod
    def display_result(self, data, access=None):
        """Get a link and the output of its command.

        :param data: dictionary with `link_id`, which is taken out of it
        :param access: access values of the caller under 'access'; None for a call from within the server, which may do everything
        :return: dictionary with `link`, and with `output`, which is empty if there is no result
        :raises marshmallow.ValidationError: there is no `link_id`
        :raises aiohttp.web.HTTPNotFound: there is no such link
        :raises aiohttp.web.HTTPForbidden: the caller may not access it
        """
        raise NotImplementedError

    @abc.abstractmethod
    def display_operation_report(self, data, access=None):
        """Get the report or the event logs of an operation.

        :param data: dictionary with `op_id`, and optionally `format` ('full-report' or 'event-logs') and `agent_output` (True to include the output of the commands)
        :param access: access values of the caller under 'access'; None for a call from within the server, which may do everything
        :return: the report as a dictionary, the event logs as a list, or an empty text for another format
        :raises marshmallow.ValidationError: there is no `op_id`
        :raises aiohttp.web.HTTPNotFound: there is no such operation
        :raises aiohttp.web.HTTPForbidden: the caller may not access it
        """
        raise NotImplementedError

    @abc.abstractmethod
    def download_contact_report(self, contact, access=None):
        """Get the beacons that agents made over a contact.

        :param contact: dictionary with the name of the contact under `contact`, in capitals, such as 'HTTP'
        :param access: access values of the caller under 'access'; None for a call from within the server, which may do everything
        :return: dictionary with the entries under `contacts`; that is empty if no agent has used the contact
        """
        raise NotImplementedError

    @abc.abstractmethod
    def update_agent_data(self, data, access=None):
        """Change the settings of one agent, or the settings of the server for agents.

        :param data: the new values by name; `paw` names the agent; without it all arguments of RestService._update_global_props() have to be there
        :param access: access values of the caller under 'access'; None for a call from within the server, which may do everything
        :return: the agent, or the settings of the server for agents, as a dictionary; None if the caller has no such agent
        """
        raise NotImplementedError

    @abc.abstractmethod
    def update_chain_data(self, data, access=None, requester=(None, None)):
        """Set the status of a link, and its command if one is given.

        :param data: dictionary with `link_id` and `status`, and optionally `command` in base64
        :param access: access values of the caller under 'access'; None for a call from within the server, which may do everything
        :param requester: name and type of who asks, recorded when the link is approved or discarded
        :return: an empty text
        :raises marshmallow.ValidationError: `link_id` or `status` is missing, or the command is not base64
        :raises aiohttp.web.HTTPNotFound: there is no such link
        :raises aiohttp.web.HTTPForbidden: the caller may not access it
        :raises aiohttp.web.HTTPBadRequest: no link has such a status
        """
        raise NotImplementedError

    @abc.abstractmethod
    def create_operation(self, access, data):
        raise NotImplementedError

    @abc.abstractmethod
    def create_schedule(self, access, data):
        raise NotImplementedError

    @abc.abstractmethod
    def list_payloads(self):
        raise NotImplementedError

    @abc.abstractmethod
    def find_abilities(self, paw):
        raise NotImplementedError

    @abc.abstractmethod
    def get_potential_links(self, op_id, paw, access=None):
        """Get the links that could be added to an operation, from the abilities that its adversary does not have. They replace its potential links.

        :param op_id: id of the operation
        :param paw: the agent to get links for; without it all agents of the operation count
        :param access: access values of the caller under 'access'; None for a call from within the server, which may do everything
        :return: dictionary with the list `links`, or an empty list if the operation has ended
        :raises aiohttp.web.HTTPNotFound: there is no such operation
        :raises aiohttp.web.HTTPForbidden: the caller may not access it
        """
        raise NotImplementedError

    @abc.abstractmethod
    def apply_potential_link(self, link, access=None):
        """Add one of the potential links to the operation that holds it.

        :param link: the Link
        :param access: access values of the caller under 'access'; None for a call from within the server, which may do everything
        :return: id of the link
        :raises aiohttp.web.HTTPNotFound: no operation holds the link
        :raises aiohttp.web.HTTPForbidden: the caller may not access the operation or the agent
        :raises aiohttp.web.HTTPBadRequest: the link has a status that no link can have
        :raises marshmallow.ValidationError: the link has no ability or executor, or the operation does not take it
        """
        raise NotImplementedError

    @abc.abstractmethod
    def task_agent_with_ability(self, paw, ability_id, obfuscator, facts, access=None):
        """Give an agent the commands of an ability, without an operation.

        :param paw: paw of the agent
        :param ability_id: id of the ability
        :param obfuscator: name of the obfuscator that changes the commands
        :param facts: Fact objects whose values replace the variables in the commands
        :param access: access values of the caller under 'access'; None for a call from within the server, which may do everything
        :return: list of the new links; empty if the caller has no such agent or ability, or the agent cannot run it
        :raises aiohttp.web.HTTPBadRequest: there is no such obfuscator, or it cannot change the command
        """
        raise NotImplementedError

    @abc.abstractmethod
    def get_link_pin(self, json_data):
        raise NotImplementedError

    @abc.abstractmethod
    def construct_agents_for_group(self, group, access=None):
        """Find the agents that an operation for a group gets.

        :param group: name of the group, empty for the agents of all groups
        :param access: the team of the operation, a value of BaseWorld.Access; with RED or BLUE only agents of that team count
        :return: list of Agent objects
        """
        raise NotImplementedError

    @abc.abstractmethod
    def update_operation(self, op_id, state=None, autonomous=None, obfuscator=None, *, access=None):
        """Change an operation's state, autonomous mode or obfuscator. access is the caller's access (keyword only;
        None for trusted in-process callers)."""
        raise NotImplementedError
