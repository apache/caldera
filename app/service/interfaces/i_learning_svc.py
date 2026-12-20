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


class LearningServiceInterface(abc.ABC):

    @staticmethod
    @abc.abstractmethod
    def add_parsers(directory):
        raise NotImplementedError

    @abc.abstractmethod
    def build_model(self):
        """
        The model is a static set of all variables used inside all ability commands
        This can be used to determine which facts - when found together - are more likely to be used together
        :return:
        """
        raise NotImplementedError

    @abc.abstractmethod
    def learn(self, facts, link, blob):
        raise NotImplementedError
