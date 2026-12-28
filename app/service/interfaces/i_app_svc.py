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


class AppServiceInterface(abc.ABC):
    """What the app service offers to core and plugins: the life of the server, its plugins, its contacts, its schedules and its saved state. AppService implements it."""

    @abc.abstractmethod
    def start_sniffer_untrusted_agents(self):
        """
        Cyclic function that repeatedly checks if there are agents to be marked as untrusted
        :return: None
        """
        raise NotImplementedError

    @abc.abstractmethod
    def find_link(self, unique):
        """
        Locate a given link by its unique property
        :param unique:
        :return:
        """
        raise NotImplementedError

    @abc.abstractmethod
    def find_op_with_link(self, link_id):
        """
        Locate an operation with the given link ID
        :param link_id:
        :return: Operation or None
        """
        raise NotImplementedError

    @abc.abstractmethod
    def run_scheduler(self):
        """
        Kick off all scheduled jobs, as their schedule determines
        :return:
        """
        raise NotImplementedError

    @abc.abstractmethod
    def resume_operations(self):
        """
        Resume all unfinished operations
        :return: None
        """
        raise NotImplementedError

    @abc.abstractmethod
    def keep_state(self):
        """
        Take over the saved state that was loaded, and from then on save it while the server runs
        :return: None
        """
        raise NotImplementedError

    @abc.abstractmethod
    def save_state(self):
        """
        Save all objects and facts while the server runs
        :return: None
        """
        raise NotImplementedError

    @abc.abstractmethod
    def was_served_before(self, agent):
        """
        Tell if a new agent got commands before the server ended without saving its state
        :param agent:
        :return: True if it is not to get its first commands again. Asked once more, the answer is False
        """
        raise NotImplementedError

    @abc.abstractmethod
    def note_commands_given(self, agent, own_links):
        """
        Note that an agent gets commands that the saved state does not know of
        :param agent:
        :param own_links: Those of the commands that belong to no operation
        :return: False if the agent must not get them, because the server is stopping
        """
        raise NotImplementedError

    @abc.abstractmethod
    def load_plugins(self, plugins):
        """
        Store all plugins in the data store
        :return:
        """
        raise NotImplementedError

    @abc.abstractmethod
    def run_plugin_hook(self, hook, application):
        """
        Run a hook of a plugin. Until it ends, `app_svc.application` is the given application in this task
        and in the tasks it starts, so the plugin's routes land there and not on the root application.
        :param hook: coroutine function that takes the services
        :param application: the web application of the plugin
        :return: None
        """
        raise NotImplementedError

    @abc.abstractmethod
    def use_plugin_templates(self, name, use):
        """
        Start or stop using the page templates of a plugin
        :param name: name of the plugin
        :param use: True or False
        :return: None
        """
        raise NotImplementedError

    @abc.abstractmethod
    def retrieve_compiled_file(self, name, platform, location=''):
        raise NotImplementedError

    @abc.abstractmethod
    def teardown(self, main_config_file='default'):
        """
        Stop the server and save its state
        :param main_config_file: Name of the file in conf/ that the main settings are saved in, without its ending
        :return: False if a part of the state could not be saved: settings, objects or facts
        """
        raise NotImplementedError

    @abc.abstractmethod
    def register_contacts(self):
        raise NotImplementedError

    @abc.abstractmethod
    def load_plugin_expansions(self, plugins):
        raise NotImplementedError
