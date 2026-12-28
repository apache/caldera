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


class PlanningServiceInterface(abc.ABC):
    """What the planning service offers to operations and to the API: it makes the links of a profile, those for clean-up, and says why there is none.

    PlanningService implements it.
    """

    @abc.abstractmethod
    def get_links(self, operation, buckets, agent, trim):
        """
        For an operation and agent combination, create links (that can be executed).
        When no agent is supplied, links for all agents are returned

        :param operation:
        :param buckets:
        :param agent:
        :param trim: call trim_links() on list of links before returning
        :return: a list of links; in profile order if the profile has steps with their own values. The step_id of a
            link tells which of these steps it belongs to, because several steps can use one ability. The operation
            keeps why the other steps give no link (step_notes).
        """
        raise NotImplementedError

    @abc.abstractmethod
    def get_cleanup_links(self, operation, agent):
        """
        For a given operation, create all cleanup links.
        If agent is supplied, only return cleanup links for that agent.
        :param operation:
        :param agent:
        :return: None
        """
        raise NotImplementedError

    @abc.abstractmethod
    def generate_and_trim_links(self, agent, operation, abilities, trim, notes):
        """
        Create the links of an agent for the given abilities, or pairs of an ability and the profile step that uses it.
        :param agent:
        :param operation:
        :param abilities:
        :param trim: call trim_links() on list of links before returning
        :param notes: optional list that gets (step id, ability id, paw, code, text) for every step that gives no link
        :return: a list of links
        """
        raise NotImplementedError

    @abc.abstractmethod
    def call_ability_plugin_hooks(self, ability, executor):
        """
        Let the plugin for the language of an executor, if there is one, make its command. The plugin changes the executor
        that it is given and may raise any error: the step is then skipped, and the reports show the text of the error.
        :param ability:
        :param executor:
        :return: why the plugin made no command; empty if nothing went wrong
        """
        raise NotImplementedError

    @abc.abstractmethod
    def fill_in_facts(self, command, facts, executor):
        """
        Put the values of facts into a command in place of their variables, escaped for the executor.
        :param command:
        :param facts: the first one of a trait counts
        :param executor: name of the executor
        :return: the command; a variable without a fact stays in it
        """
        raise NotImplementedError

    @staticmethod
    @abc.abstractmethod
    def explain_incapable(agent, ability):
        """
        Tell why an agent cannot run an ability: it has other executors, or not the rights.
        :param agent:
        :param ability:
        :return: code and text for the notes
        """
        raise NotImplementedError

    @staticmethod
    @abc.abstractmethod
    def sort_links(self, links):
        """
        Sort links by their score then by the order they are defined in an adversary profile
        """
        raise NotImplementedError
