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

import os

import pytest
from aiohttp import web
from unittest.mock import AsyncMock, MagicMock

from app.api.rest_api import RestApi

PAYLOADS_DIR = 'data/payloads'


@pytest.fixture
def payload_on_disk():
    """Write a plain (unencrypted) file straight into data/payloads/ -- the same
    shared store /file/download serves to every deployed agent -- so the
    unauthenticated download contract can be exercised without needing an
    upload to have gone through first."""
    os.makedirs(PAYLOADS_DIR, exist_ok=True)
    name = 'v1-file-endpoint-access-test-payload.txt'
    path = os.path.join(PAYLOADS_DIR, name)
    with open(path, 'wb') as f:
        f.write(b'hello from the shared payload store')
    yield name
    if os.path.exists(path):
        os.remove(path)


class TestV1FileEndpointAccessIntegration:
    """Exercise the real /file/download route through the full app stack (real
    router, real auth_svc). It needs neither a signed-in session nor an API key."""

    async def test_download_stays_unauthenticated(self, api_v2_client, payload_on_disk):
        resp = await api_v2_client.get('/file/download', headers={'file': payload_on_disk})
        assert resp.status == 200
        body = await resp.read()
        assert body == b'hello from the shared payload store'


class TestV1FileEndpointAccessHandler:
    """Drive upload_file directly to confirm that an upload (an agent's
    exfiltrated file) does not call auth_svc: agents send only an X-Request-ID
    header."""

    def _build_api(self):
        api = RestApi.__new__(RestApi)
        api.log = MagicMock()
        api.auth_svc = MagicMock()
        api.auth_svc.check_permissions = AsyncMock(side_effect=AssertionError(
            'auth_svc.check_permissions must not be called for the file of an agent'))

        file_svc = MagicMock()
        file_svc.create_exfil_sub_directory = AsyncMock(return_value='/tmp/caldera/test-agent-paw')
        file_svc.create_exfil_operation_directory = AsyncMock(return_value='/tmp/caldera/test-agent-paw/op')
        file_svc.save_multipart_file_upload = AsyncMock(return_value=web.Response())
        api.file_svc = file_svc
        return api

    async def test_upload_stays_unauthenticated(self):
        api = self._build_api()
        request = MagicMock()
        request.headers = {'X-Request-ID': 'test-agent-paw'}

        resp = await api.upload_file(request)

        assert resp.status == 200
        api.auth_svc.check_permissions.assert_not_awaited()
        api.file_svc.save_multipart_file_upload.assert_awaited_once_with(
            request, '/tmp/caldera/test-agent-paw/op', keep_existing=False)

    async def test_download_file_stays_unauthenticated(self):
        api = self._build_api()
        api.file_svc.get_file = AsyncMock(return_value=('/data/payloads/agent.bin', b'binary contents', 'agent.bin'))
        request = MagicMock()
        request.headers = {'file': 'agent.bin'}

        resp = await api.download_file(request)

        assert resp.status == 200
        assert resp.headers.get('FILENAME') == 'agent.bin'
        api.auth_svc.check_permissions.assert_not_awaited()
