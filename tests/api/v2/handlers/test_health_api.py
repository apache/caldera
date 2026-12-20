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
import app

from http import HTTPStatus


@pytest.fixture
def expected_caldera_info():
    return {
        'access': 'RED',
        'application': 'Caldera',
        'plugins': [],
        'version': app.get_version()
    }


class TestHealthApi:
    async def test_get_health(self, api_v2_client, api_cookies, expected_caldera_info):
        resp = await api_v2_client.get('/api/v2/health', cookies=api_cookies)
        assert resp.status == HTTPStatus.OK
        output_info = await resp.json()
        assert output_info == expected_caldera_info

    async def test_unauthorized_get_health(self, api_v2_client):
        resp = await api_v2_client.get('/api/v2/health')
        assert resp.status == HTTPStatus.UNAUTHORIZED
