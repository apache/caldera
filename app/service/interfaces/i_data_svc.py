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
from app.service.interfaces.i_object_svc import ObjectServiceInterface


class DataServiceInterface(ObjectServiceInterface):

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
    def store(self, c_object):
        """
        Accept any c_object type and store it (create/update) in RAM

        :param c_object:
        :return: a single c_object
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
    def remove(self, object_name, match):
        """
        Remove any c_objects which match a search

        :param object_name:
        :param match: dict()
        :return:
        """
        raise NotImplementedError
