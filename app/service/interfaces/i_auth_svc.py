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

from aiohttp import web


class AuthServiceInterface(abc.ABC):
    """What the auth service offers to core and plugins: logging in and out, and who sends a request and what that caller may access. AuthService implements it."""

    @abc.abstractmethod
    def apply(self, app, users):
        """
        Set up security on server boot
        :param app:
        :param users:
        :return: None
        """
        raise NotImplementedError

    @abc.abstractmethod
    def logout_user(self, request):
        """
        Log the user out
        :param request:
        :return: None
        """
        raise NotImplementedError

    @abc.abstractmethod
    def login_user(self, request):
        """
        Log a user in and save the session
        :param request:
        :raises web.HTTPException: the answer to the login, a redirect if it was checked
        :raises web.HTTPServiceUnavailable: the login was not checked, for example because too many are waiting
        """
        raise NotImplementedError

    @abc.abstractmethod
    def check_permissions(self, group, request):
        """
        Check if a request is allowed based on the user permissions
        :param group:
        :param request:
        :return: None
        :raises web.HTTPServiceUnavailable: too many requests with an unknown API key are waiting
        """
        raise NotImplementedError

    @abc.abstractmethod
    def get_permissions(self, request):
        """
        The access of the user or API key of a request
        :param request:
        :return: its access values, none for an unknown caller
        :raises web.HTTPServiceUnavailable: too many requests with an unknown API key are waiting
        """
        raise NotImplementedError

    @abc.abstractmethod
    def get_current_permissions(self, request: web.Request) -> tuple | list:
        """
        The access of a request that has waited, as it is now
        :param request:
        :return: its access values, none if the login or the API key is no longer valid
        :raises web.HTTPServiceUnavailable: too many requests with an unknown API key are waiting
        """
        raise NotImplementedError

    @abc.abstractmethod
    def get_requester(self, request: web.Request) -> tuple[str | None, str | None]:
        """
        Tell who sends a request
        :param request:
        :return: (name, type); type is 'account' or 'api_key', the name of a key is its group
        :raises web.HTTPServiceUnavailable: too many requests with an unknown API key are waiting
        """
        raise NotImplementedError
