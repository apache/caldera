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


class ContactServiceInterface(abc.ABC):
    """What the contact service offers: it starts contacts and tunnels, and handles the beacons that contacts receive. ContactService implements it."""

    @abc.abstractmethod
    def register_contact(self, contact):
        raise NotImplementedError

    @abc.abstractmethod
    def register_tunnel(self, tunnel):
        raise NotImplementedError

    @abc.abstractmethod
    def handle_heartbeat(self):
        """
        Accept all components of an agent profile and save a new agent or register an updated heartbeat.
        A result is kept if an operation or agent has its link; any other result is dropped.
        The first beacon of an agent has to be valid as a whole. Of a later one, only the fields without a valid value are left out.
        :return: the agent object, instructions to execute
        """
        raise NotImplementedError

    @abc.abstractmethod
    def get_report(self, contact, access=None):
        """
        Get the beacons that agents made to a contact, limited to the agents that the given access allows.
        :return: a list of dictionaries with the paw, the instructions and the date
        """
        raise NotImplementedError

    @abc.abstractmethod
    def get_reports_by_team(self) -> dict:
        """
        Get all beacons that agents made, in one part for each team and one, under None, for what belongs to neither alone.
        :return: a dictionary of dictionaries: access of the team, name of the contact, list of entries as in get_report
        """
        raise NotImplementedError

    @abc.abstractmethod
    def build_filename(self):
        raise NotImplementedError
