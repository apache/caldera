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

import pytest

from http import HTTPStatus

from app.api.v2.managers.config_api_manager import PLUGIN_LIST_PROPS, SENSITIVE_CONFIG_PROPS
from app.service.auth_svc import HEADER_API_KEY
from app.utility.base_world import BaseWorld


async def log_in(client, user):
    async with client.post('/enter', data=dict(username=user, password='admin'), allow_redirects=False) as resp:
        assert resp.status == HTTPStatus.FOUND


class TestConfigApi:
    @pytest.mark.parametrize('user, key', [('red', None), ('blue', None), (None, 'ADMIN123'), (None, 'BLUEADMIN123')])  # the keys of conf/default.yml
    async def test_nobody_changes_a_protected_setting(self, api_v2_client, user, key):
        headers = {HEADER_API_KEY: key} if key else {}
        if user:
            await log_in(api_v2_client, user)
        protected = SENSITIVE_CONFIG_PROPS | PLUGIN_LIST_PROPS
        assert len(protected) > 5
        for prop in protected:
            before = BaseWorld.get_config(prop)
            async with api_v2_client.patch('/api/v2/config/main', json=dict(prop=prop, value='new'), headers=headers) as resp:
                assert resp.status == HTTPStatus.FORBIDDEN, prop
            assert BaseWorld.get_config(prop) == before != 'new', prop
