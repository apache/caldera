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


class EventServiceInterface(abc.ABC):

    @abc.abstractmethod
    def observe_event(self, event, callback):

        """
        Register an event handler. It is called for the events this server fires with fire_event.
        :param event: The event topic and (optional) subtopic, separated by a '/'
        :param callback: The function that will handle the event
        :return: None
        """
        raise NotImplementedError

    @abc.abstractmethod
    def fire_event(self, event, **callback_kwargs):
        """
        Fire an event
        :param event: The event topic and (optional) subtopic, separated by a '/'
        :param callback_kwargs: Any additional parameters to pass to the event handler
        :return: None
        """
        raise NotImplementedError
