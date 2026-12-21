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

from app.utility.base_object import BaseObject


class LoginHandlerInterface(abc.ABC, BaseObject):
    def __init__(self, services, name):
        self.services = services
        self._name = name

    @abc.abstractmethod
    async def handle_login(self, request, **kwargs):
        """Handle login request

        If a custom (non-default) handler's handle_login raises anything other than an HTTP redirection, 401, 403 or
        2xx response, the login is refused with HTTP 503 (see AuthService.login_user) and the default login handler
        is not tried.

        :param request:
        :return: the response/location of where the user is trying to navigate
        :raises: HTTP exception, such as HTTPFound for redirect, or HTTPUnauthorized
        """
        raise NotImplementedError

    @abc.abstractmethod
    async def handle_login_redirect(self, request, **kwargs):
        """Handle redirect to login

        When the auth service refuses a request that has no valid session (check_permissions), the HTTP exception
        raised here is sent to the client. If this method returns instead, the request is refused with HTTP 401
        (or 403), and the returned value is not sent.

        :param request:
        :return: the response/location of where the user is trying to navigate, for callers that send it
            (check_permissions does not)
        :raises: HTTP exception, such as HTTPFound for redirect, or HTTPUnauthorized
        """
        raise NotImplementedError

    @property
    def name(self):
        return self._name
