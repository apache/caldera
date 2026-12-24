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

from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp_security.api import IDENTITY_KEY

from app.service.auth_svc import AuthService
from app.utility.base_world import BaseWorld


@pytest.fixture
def auth_svc():
    return AuthService()


def _request_signed_in_as(identity):
    """A request whose session names this identity and that carries no API key."""
    identity_policy = MagicMock(identify=AsyncMock(return_value=identity))
    return MagicMock(config_dict={IDENTITY_KEY: identity_policy}, headers={})


class TestAuthService:
    @pytest.mark.parametrize('group, permissions', [('app', ('app',)), ('APP', ('app',)), ('App', ('app',)),
                                                    ('red', ('red', 'app')), ('blue', ('blue', 'app'))])
    async def test_create_user_holds_each_access_value_once(self, auth_svc, group, permissions):
        await auth_svc.create_user('perm-user', None, group)
        assert auth_svc.user_map['perm-user'].permissions == permissions

    @pytest.mark.parametrize('permissions', [('app', 'app'), ('APP', 'app'), ('App', 'app')])
    async def test_get_permissions_reads_each_access_value_once(self, auth_svc, permissions):
        auth_svc.user_map['perm-stored'] = AuthService.User('perm-stored', None, permissions)
        assert await auth_svc.get_permissions(_request_signed_in_as('perm-stored')) == [BaseWorld.Access.APP]

    async def test_get_permissions_lists_the_groups_access_first(self, auth_svc):
        await auth_svc.create_user('perm-red', None, 'red')
        permissions = await auth_svc.get_permissions(_request_signed_in_as('perm-red'))
        assert permissions == [BaseWorld.Access.RED, BaseWorld.Access.APP]
