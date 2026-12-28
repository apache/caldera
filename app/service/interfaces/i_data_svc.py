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
from typing import Iterable, List

from app.objects.c_ability import Ability
from app.service.interfaces.i_object_svc import ObjectServiceInterface
from app.utility.base_object import BaseObject
from app.utility.base_world import BaseWorld


class DataServiceInterface(ObjectServiceInterface):
    """What the data service offers to core and plugins: reading data files, and storing, finding and removing objects. DataService implements it."""

    @abc.abstractmethod
    def apply(self, collection):
        """
        Add a new collection to RAM

        :param collection:
        :return:
        """
        raise NotImplementedError

    @abc.abstractmethod
    def load_data(self, plugins):
        """
        Non-blocking read all the data sources to populate the object store

        :return: None
        """
        raise NotImplementedError

    @abc.abstractmethod
    def reload_data(self, plugins):
        """
        Blocking read all the data sources to populate the object store

        :return: None
        """
        raise NotImplementedError

    @abc.abstractmethod
    def load_plugin_data(self, plugin):
        """
        Read the data files of one plugin into the object store. A stored object of someone else is never changed: the
        user's own copy wins, as it does when the server starts. A file or folder that cannot be read is left out, and `broken_files` of
        the plugin says why.

        :param plugin:
        :return: a list of the stored objects that the plugin also has and that belong to someone else
        """
        raise NotImplementedError

    @abc.abstractmethod
    def remove_plugin_data(self, plugin, undo=False):
        """
        Take the objects and the payload settings that came from the data files of one plugin away. A payload setting that
        it had replaced is back. Does not wait, so no other task runs before it is done.

        :param plugin:
        :param undo: the plugin did not start: an operation does not keep the values that its fact sources have just brought
        :return: None
        """
        raise NotImplementedError

    @abc.abstractmethod
    def remove_data_of_other_plugins(self, names: Iterable[str]) -> None:
        """
        Take away what the saved state has brought back of plugins that do not start this time. An object that has a file in
        data/ belongs to a user, who made or changed it, and stays. Call it after restore_state, before the data files are read.

        :param names: the plugins that start
        :return: None
        """
        raise NotImplementedError

    @abc.abstractmethod
    def get_payloads_config_to_save(self) -> dict:
        """
        Get the payload settings without the entries from the data files of plugins, which every start reads again, and with
        those that they have replaced

        :return: a copy
        """
        raise NotImplementedError

    @abc.abstractmethod
    def store(self, c_object):
        """
        Accept any c_object type and store it (create/update) in RAM

        :param c_object:
        :return: a single c_object
        """
        raise NotImplementedError

    @abc.abstractmethod
    def read_ability_file(self, filename: str, access: BaseWorld.Access) -> List[Ability]:
        """
        Make the abilities of a file as they are when the file is loaded, but store nothing. It never waits for the event loop
        of the server, so it can run in a thread of its own.

        :param filename:
        :param access: the access that the abilities get
        :return: the abilities; none if the file cannot be loaded, the log has the reason
        """
        raise NotImplementedError

    @abc.abstractmethod
    def store_with_file(self, c_object: BaseObject, filename: str) -> BaseObject:
        """
        Store an object whose file is in place, and keep the access of the object for the next start

        :param c_object:
        :param filename: the file of the object
        :return: the stored object, or None if it cannot be stored
        """
        raise NotImplementedError

    @abc.abstractmethod
    def locate(self, object_name, match):
        """
        Find all c_objects which match a search. Return all c_objects if no match.

        :param object_name:
        :param match: dict()
        :return: a list of c_object types
        """
        raise NotImplementedError

    @abc.abstractmethod
    async def locate_by_fact_source(self, source_id: str) -> list:
        """
        Find the objects that facts with this source, and relationships with this origin, belong to

        :param source_id:
        :return: a list of operations and fact sources
        """
        raise NotImplementedError

    @abc.abstractmethod
    async def is_fact_source_id(self, source_id: str, access: BaseWorld.Access) -> bool:
        """
        Tell whether facts can be stored by this id already. A new operation or fact source needs another one.

        :param source_id:
        :param access: the access of the new object
        :return: True for the id of an operation, a fact source, an agent or a link that an agent got directly, and of
            a deleted fact source that an operation of the other team still has
        """
        raise NotImplementedError

    @abc.abstractmethod
    def remove(self, object_name, match):
        """
        Remove any c_objects which match a search

        :param object_name:
        :param match: dict()
        :return:
        """
        raise NotImplementedError
