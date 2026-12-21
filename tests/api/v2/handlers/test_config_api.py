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

"""Tests for the config handler (ConfigApi in app/api/v2/handlers/config_api.py) through its routes: PATCH
/api/v2/config/main answers 403 for exfil_dir and leaves it as it was, GET /api/v2/config/main still shows it, and
PATCH still updates a property that may be changed."""
from http import HTTPStatus

import pytest
from aiohttp import web

from app.api.v2.handlers.config_api import ConfigApi
from app.api.v2.responses import json_request_validation_middleware
from app.api.v2.security import authentication_required_middleware_factory
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld

KEYS = dict(red={'KEY': 'ADMIN123'}, blue={'KEY': 'BLUEADMIN123'})


@pytest.fixture
async def config_client(aiohttp_client, api_v2_client):
    """Takes the services api_v2_client sets up -> a client for an app that serves ConfigApi's routes behind the
    same middlewares as the v2 API."""
    services = {name: BaseService.get_service(name) for name in ('auth_svc', 'data_svc', 'file_svc')}
    app = web.Application(middlewares=[authentication_required_middleware_factory(services['auth_svc']),
                                       json_request_validation_middleware])
    ConfigApi(services).add_routes(app)
    return await aiohttp_client(app)


class TestConfigApi:

    @pytest.mark.parametrize('team', ['red', 'blue'])
    @pytest.mark.parametrize('value', ['/', '/etc', 'relative/path'])
    async def test_update_main_config_refuses_exfil_dir(self, config_client, team, value):
        exfil_dir = BaseWorld.get_config('exfil_dir')
        try:
            resp = await config_client.patch('/config/main', headers=KEYS[team],
                                             json=dict(prop='exfil_dir', value=value))
            assert resp.status == HTTPStatus.FORBIDDEN
            assert (await resp.json())['details'] == dict(property='exfil_dir')
            assert BaseWorld.get_config('exfil_dir') == exfil_dir
        finally:
            BaseWorld.set_config('main', 'exfil_dir', exfil_dir)

    async def test_get_main_config_shows_exfil_dir(self, config_client):
        resp = await config_client.get('/config/main', headers=KEYS['red'])
        assert resp.status == HTTPStatus.OK
        assert (await resp.json())['exfil_dir'] == BaseWorld.get_config('exfil_dir')

    async def test_update_main_config_changes_an_allowed_property(self, config_client):
        prop = 'test.config_api.allowed'
        try:
            resp = await config_client.patch('/config/main', headers=KEYS['red'], json=dict(prop=prop, value='on'))
            assert resp.status == HTTPStatus.OK
            assert (await resp.json())[prop] == 'on'
            assert BaseWorld.get_config(prop) == 'on'
        finally:
            BaseWorld.get_config().pop(prop, None)
