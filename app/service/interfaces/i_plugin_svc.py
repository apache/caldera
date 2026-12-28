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


class PluginServiceInterface(abc.ABC):
    """What the plugin service offers: turn plugins on and off and reload them while the server runs. PluginService implements it, and the requests for plugins use it."""

    @abc.abstractmethod
    def switch(self, plugin, enabled):
        """
        Turn a plugin on or off while the server runs, and save the choice for the next start. A plugin whose hook.py
        does not say `live = ('on', 'off')` is left as it is; then only the choice is saved. Without 'on' it is not
        turned on for the next start either, unless the settings file named it when Caldera started: its start may
        install software, which only somebody at the server may decide.

        The line counts as it is in hook.py on disk when the change is asked for, and is read before any of that code
        runs. So it has to be one plain line outside of any function, and `live` may not be set in a second place.

        What a plugin promises with that line, and what it has to undo itself in its destroy(services) hook:

        - 'on': it registers only inside enable and expansion, raises when it cannot start, and its start neither
          installs or downloads anything, nor starts a program, nor holds the server.
        - 'off': destroy undoes what core cannot see: threads, programs, open ports, files and connections, changes to
          core classes and to other plugins, ids added to core's settings. It copes with a start that stopped half-way,
          also when that was the start of Caldera, and is called at most once for each start.

        An unfinished operation, a schedule or an agent that needs the plugin keeps it on, also when a step only needs
        one of its payloads. The reasons are for a red user and name nothing of the other team.

        The result also has `not_loaded` when objects of the plugin were left out, because something that a red user cannot
        see has their id: a list with the kind and the id of each.

        :param plugin:
        :param enabled: True or False
        :return: dict(saved=was the choice written to the settings file, reasons=why a restart is needed, and which files and folders of a
            plugin that was turned on could not be loaded completely).
        :raises PluginChangeRefused: nothing was touched
        :raises PluginChangeFailed: the change was tried and undone as far as possible
        """
        raise NotImplementedError

    @abc.abstractmethod
    def reload(self, plugin):
        """
        Turn a plugin off and on again with the code that is on disk now. When the new code does not start, the old
        code is started again. The saved choice does not change.

        A plugin promises with 'reload' in its `live` line, next to 'on' and 'off', that importing its files changes
        nothing outside the plugin, and that no class or function of its own ends up in the saved state.

        :param plugin:
        :return: dict, as switch()
        :raises PluginChangeRefused: nothing was touched
        :raises PluginChangeFailed: the change was tried and undone as far as possible
        """
        raise NotImplementedError

    @abc.abstractmethod
    def close(self):
        """
        Refuse further changes and give a running one a moment to end. Called when the server shuts down.
        :return: None
        """
        raise NotImplementedError
