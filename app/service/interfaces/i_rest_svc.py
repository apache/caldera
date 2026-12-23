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
        raise NotImplementedError

    @abc.abstractmethod
    def delete_ability(self, data, access=None):
        raise NotImplementedError

    @abc.abstractmethod
    def delete_adversary(self, data, access=None):
        raise NotImplementedError

    @abc.abstractmethod
    def delete_operation(self, data, access=None):
        raise NotImplementedError

    @abc.abstractmethod
    def display_objects(self, object_name, data):
        raise NotImplementedError

    @abc.abstractmethod
    def display_result(self, data, access=None):
        raise NotImplementedError

    @abc.abstractmethod
    def display_operation_report(self, data, access=None):
        raise NotImplementedError

    @abc.abstractmethod
    def download_contact_report(self, contact, access=None):
        raise NotImplementedError

    @abc.abstractmethod
    def update_agent_data(self, data, access=None):
        raise NotImplementedError

    @abc.abstractmethod
    def update_chain_data(self, data, access=None, requester=(None, None)):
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
        raise NotImplementedError

    @abc.abstractmethod
    def apply_potential_link(self, link, access=None):
        raise NotImplementedError

    @abc.abstractmethod
    def task_agent_with_ability(self, paw, ability_id, obfuscator, facts, access=None):
        raise NotImplementedError

    @abc.abstractmethod
    def get_link_pin(self, json_data):
        raise NotImplementedError

    @abc.abstractmethod
    def construct_agents_for_group(self, group, access=None):
        raise NotImplementedError

    @abc.abstractmethod
    def update_operation(self, op_id, state=None, autonomous=None, obfuscator=None, *, access=None):
        """Change an operation's state, autonomous mode or obfuscator. access is the caller's access (keyword only;
        None for trusted in-process callers)."""
        raise NotImplementedError
