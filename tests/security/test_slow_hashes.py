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

"""Nobody holds up the server with wrong keys or passwords.

Comparing one with an argon2 hash is slow on purpose. The requests go to every route of the running app, so a new route or
login check is tested without a change here.
"""

import asyncio
import re
import threading
import time
from unittest import mock

import pytest
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError

from app.service.auth_svc import CONFIG_API_KEY_BLUE, CONFIG_API_KEY_RED, COOKIE_SESSION, HEADER_API_KEY
from app.utility.base_service import BaseService

RED, BLUE = {HEADER_API_KEY: 'ADMIN123'}, {HEADER_API_KEY: 'BLUEADMIN123'}
LOGIN = dict(username='admin', password='not the password')


@pytest.fixture
def auth_svc(api_v2_client):
    return BaseService.get_service('auth_svc')


@pytest.fixture
def compared():
    """What was compared with a hash since the start of the test. It still is."""
    texts, verify = [], PasswordHasher.verify

    def _verify(self, hash_val, text):
        texts.append(text)
        return verify(self, hash_val, text)

    with mock.patch.object(PasswordHasher, 'verify', _verify):
        yield texts


async def _status(client, key=None, path='/api/v2/planners'):
    client.session.cookie_jar.clear()
    return (await client.get(path, headers=key or {})).status


def _requests(app):
    """Method and path of every route in the app and in the apps below it."""
    for route in app.router.routes():
        path = re.sub(r'\{[^}]*\}', 'some-name', route.resource.canonical)
        for method in ('GET', 'POST', 'PUT', 'DELETE') if route.method == '*' else [route.method]:
            yield method, path


@pytest.mark.parametrize('signed_in', [False, True], ids=['without-login', 'signed-in'])
async def test_no_request_compares_a_hash_on_the_event_loop(api_v2_client, api_cookies, signed_in):
    """Each request has a wrong key and the form of the login page with a wrong password."""
    def _verify(*args):
        compared.append(threading.get_ident())
        raise VerifyMismatchError

    caller = dict(cookies={COOKIE_SESSION: api_cookies[COOKIE_SESSION].value}) if signed_in else {}
    requests, on_the_loop, with_a_check = sorted(set(_requests(api_v2_client.app))), [], []
    with mock.patch.object(PasswordHasher, 'verify', _verify):
        for method, path in requests:
            compared = []
            api_v2_client.session.cookie_jar.clear()
            await api_v2_client.request(method, path, headers={HEADER_API_KEY: 'x'}, data=LOGIN, allow_redirects=False, **caller)
            if compared:
                with_a_check.append(path)
            if threading.get_ident() in compared:
                on_the_loop.append((method, path))
    assert on_the_loop == []
    assert len(requests) >= 120 and len(with_a_check) >= 100, (len(requests), len(with_a_check))
    assert '/enter' in with_a_check


async def test_the_server_answers_while_a_key_is_compared(api_v2_client, auth_svc):
    def _verify(*args):
        time.sleep(1)
        raise VerifyMismatchError

    with mock.patch.object(PasswordHasher, 'verify', _verify):
        waiting = asyncio.ensure_future(_status(api_v2_client, {HEADER_API_KEY: 'x'}))
        await asyncio.sleep(0.2)
        assert await _status(api_v2_client) == 401
        assert not waiting.done()
        assert await waiting == 401


async def test_a_right_key_is_compared_once(api_v2_client, auth_svc, compared):
    for key in (RED, BLUE):
        assert await _status(api_v2_client, key) == 200
        times = len(compared)
        assert await _status(api_v2_client, key) == 200
        assert len(compared) == times > 0
    assert not any(text in repr(vars(auth_svc)) for text in compared)


async def test_a_wrong_key_stays_wrong(api_v2_client, auth_svc):
    """Also after the right ones were found."""
    for key in (RED, BLUE):
        assert await _status(api_v2_client, key) == 200
    for text in ('x', '', 'admin123', 'ADMIN1234', auth_svc.get_config(CONFIG_API_KEY_RED)):
        for _ in range(2):
            assert await _status(api_v2_client, {HEADER_API_KEY: text}) == 401


async def test_a_key_that_was_changed_is_no_longer_right(api_v2_client, auth_svc):
    assert await _status(api_v2_client, RED) == 200
    for new in (auth_svc.get_config(CONFIG_API_KEY_BLUE), '', None):
        with mock.patch.dict(auth_svc.get_config(), {CONFIG_API_KEY_RED: new}):
            assert await _status(api_v2_client, RED) == 401


async def test_each_key_has_the_access_of_its_team(auth_svc):
    for _ in range(2):  # compared, then recognized
        for key, team in ((RED, auth_svc.Access.RED), (BLUE, auth_svc.Access.BLUE)):
            request = mock.Mock(headers=key, config_dict=dict(aiohttp_security_identity_policy=mock.AsyncMock(
                identify=mock.AsyncMock(return_value=None))))
            assert await auth_svc.get_permissions(request) == (team, auth_svc.Access.APP)


async def test_too_many_wrong_keys_and_passwords_are_refused_at_once(api_v2_client, auth_svc, compared):
    """A key that was right before still works."""
    assert await _status(api_v2_client, RED) == 200
    compared.clear()
    with mock.patch('app.utility.config_util.HashChecker.MAX_WAITING', 0):
        assert await _status(api_v2_client, {HEADER_API_KEY: 'x'}) == 503
        answer = await api_v2_client.post('/enter', data=dict(LOGIN, password='admin'), allow_redirects=False)
        assert not answer.cookies
        assert await _status(api_v2_client, RED) == 200
    assert compared == []
    assert await _status(api_v2_client, {HEADER_API_KEY: 'x'}) == 401
