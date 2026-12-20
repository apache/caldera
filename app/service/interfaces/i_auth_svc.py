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


class AuthServiceInterface(abc.ABC):

    @abc.abstractmethod
    def apply(self, app, users):
        """
        Set up security on server boot
        :param app:
        :param users:
        :return: None
        """
        raise NotImplementedError

    @staticmethod
    @abc.abstractmethod
    def logout_user(request):
        """
        Log the user out
        :param request:
        :return: None
        """
        raise NotImplementedError

    @abc.abstractmethod
    def login_user(self, request):
        """
        Kick off all scheduled jobs, as their schedule determines
        :return:
        """
        raise NotImplementedError

    @abc.abstractmethod
    def check_permissions(self, group, request):
        """
        Check if a request is allowed based on the user permissions
        :param group:
        :param request:
        :return: None
        """
        raise NotImplementedError

    @abc.abstractmethod
    def get_permissions(self, request):
        raise NotImplementedError
