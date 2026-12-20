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
from aiohttp import FormData, web
from unittest.mock import AsyncMock, MagicMock

from app.api.rest_api import RestApi

pytestmark = pytest.mark.asyncio

DIRECTORY_UPLOAD_HEADERS = {'Directory': 'data/payloads/'}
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
    """Exercise the real /file/upload and /file/download routes with the whole
    app around them (real
    router, real auth_svc). An upload with a 'Directory' header writes into
    the shared payload store and needs a signed-in session or an API key;
    /file/download needs neither."""

    async def test_upload_with_directory_header_requires_auth(self, api_v2_client):
        target = os.path.join(PAYLOADS_DIR, 'not-a-real-agent.bin')
        data = FormData()
        data.add_field('data', b'uploaded payload bytes', filename='not-a-real-agent.bin')
        try:
            resp = await api_v2_client.post('/file/upload', data=data, headers=DIRECTORY_UPLOAD_HEADERS,
                                            allow_redirects=False)
            # check_authorization's failure path (via auth_svc.check_permissions) redirects
            # unauthenticated callers to the login page rather than the file write.
            assert resp.status in (302, 401, 403)
            assert not os.path.exists(target)
        finally:
            if os.path.exists(target):
                os.remove(target)

    async def test_upload_with_directory_header_succeeds_when_authenticated(self, api_v2_client, api_cookies):
        target = os.path.join(PAYLOADS_DIR, 'operator-upload.bin')
        data = FormData()
        data.add_field('data', b'legitimate operator-driven payload upload', filename='operator-upload.bin')
        try:
            resp = await api_v2_client.post('/file/upload', data=data, headers=DIRECTORY_UPLOAD_HEADERS,
                                            cookies=api_cookies)
            assert resp.status == 200
            assert os.path.exists(target)
        finally:
            if os.path.exists(target):
                os.remove(target)

    async def test_download_stays_unauthenticated(self, api_v2_client, payload_on_disk):
        resp = await api_v2_client.get('/file/download', headers={'file': payload_on_disk})
        assert resp.status == 200
        body = await resp.read()
        assert body == b'hello from the shared payload store'


class TestV1FileEndpointAccessHandler:
    """Drive upload_file directly to confirm that an upload without a 'Directory'
    header (an agent's exfiltrated file) does not call auth_svc. That is the
    contract with the agents: they send a file with only an
    X-Request-ID header."""

    def _build_api(self):
        api = RestApi.__new__(RestApi)
        api.log = MagicMock()
        api.auth_svc = MagicMock()
        api.auth_svc.check_permissions = AsyncMock(side_effect=AssertionError(
            'auth_svc.check_permissions must not be called on the agent exfil branch'))

        file_svc = MagicMock()
        file_svc.create_exfil_sub_directory = AsyncMock(return_value='/tmp/caldera/test-agent-paw')
        file_svc.create_exfil_operation_directory = AsyncMock(return_value='/tmp/caldera/test-agent-paw/op')
        file_svc.save_multipart_file_upload = AsyncMock(return_value=web.Response())
        api.file_svc = file_svc
        return api

    async def test_upload_without_directory_header_stays_unauthenticated(self):
        api = self._build_api()
        request = MagicMock()
        request.headers = {'X-Request-ID': 'test-agent-paw'}

        resp = await api.upload_file(request)

        assert resp.status == 200
        api.auth_svc.check_permissions.assert_not_awaited()
        api.file_svc.save_multipart_file_upload.assert_awaited_once_with(
            request, '/tmp/caldera/test-agent-paw/op')

    async def test_upload_with_directory_header_calls_auth_check(self):
        api = self._build_api()
        api.auth_svc.check_permissions = AsyncMock(return_value=True)
        request = MagicMock()
        request.headers = {'Directory': 'payloads'}

        resp = await api.upload_file(request)

        assert resp.status == 200
        api.auth_svc.check_permissions.assert_awaited_once_with('app', request)
        api.file_svc.save_multipart_file_upload.assert_awaited_once_with(request, 'data/payloads/')

    async def test_upload_with_directory_header_denied_short_circuits_before_write(self):
        """When auth_svc rejects the caller (the same way check_authorization's helper
        does for every other protected route), upload_file must propagate that failure
        and must NOT fall through to writing into the shared payload store."""
        api = self._build_api()
        api.auth_svc.check_permissions = AsyncMock(side_effect=web.HTTPFound('/login'))
        request = MagicMock()
        request.headers = {'Directory': 'payloads'}

        with pytest.raises(web.HTTPFound):
            await api.upload_file(request)

        api.file_svc.save_multipart_file_upload.assert_not_awaited()

    async def test_download_file_stays_unauthenticated(self):
        api = self._build_api()
        api.file_svc.get_file = AsyncMock(return_value=('/data/payloads/agent.bin', b'binary contents', 'agent.bin'))
        request = MagicMock()
        request.headers = {'file': 'agent.bin'}

        resp = await api.download_file(request)

        assert resp.status == 200
        assert resp.headers.get('FILENAME') == 'agent.bin'
        api.auth_svc.check_permissions.assert_not_awaited()
