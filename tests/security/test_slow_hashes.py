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
import inspect
import re
import threading
import time
from collections import ChainMap
from functools import partial
from unittest import mock

import pytest
from aiohttp import web
from aiohttp_security.api import IDENTITY_KEY
from argon2 import PasswordHasher, extract_parameters
from argon2.exceptions import VerifyMismatchError

from app.service.auth_svc import AuthService, CONFIG_API_KEY_BLUE, CONFIG_API_KEY_RED, COOKIE_SESSION, HEADER_API_KEY
from app.service.interfaces.i_auth_svc import AuthServiceInterface
from app.utility.base_service import BaseService

RED, BLUE = {HEADER_API_KEY: 'ADMIN123'}, {HEADER_API_KEY: 'BLUEADMIN123'}
LOGIN = dict(username='admin', password='not the password')
CALLERS = {'right': (RED, dict(LOGIN, password='admin')), 'wrong': ({HEADER_API_KEY: 'x'}, LOGIN),
           'unknown': ({HEADER_API_KEY: 'y'}, dict(LOGIN, username='nobody'))}


@pytest.fixture
def auth_svc(api_v2_client):
    return BaseService.get_service('auth_svc')


@pytest.fixture
def busy():
    """As if so many comparisons were waiting that no other one is taken."""
    with mock.patch('app.utility.config_util.HashChecker.MAX_WAITING', 0):
        yield


@pytest.fixture
def compared():
    """What was compared with a hash since the start of the test. It still is."""
    texts, verify = [], PasswordHasher.verify

    def _verify(self, hash_val, text):
        extract_parameters(hash_val)  # a text that is no hash is refused at once, without a comparison
        texts.append(text)
        return verify(self, hash_val, text)

    with mock.patch.object(PasswordHasher, 'verify', _verify):
        yield texts


@pytest.fixture
def methods_for_a_request(api_v2_client, auth_svc):
    """Each public coroutine method of the authentication service that takes a request, by name. It is called with the API
    key and the login form of a caller who is not signed in, and returns the refusal, if any."""
    async def _call(method, parameters, key, form):
        policy = mock.AsyncMock(identify=mock.AsyncMock(return_value=None))
        request = mock.Mock(headers=key, cookies={}, post=mock.AsyncMock(return_value=form), app=api_v2_client.app,
                            config_dict=ChainMap({IDENTITY_KEY: policy}, api_v2_client.app))
        try:
            await method(**{name: request if name == 'request' else 'app' for name in parameters})
        except web.HTTPException as refusal:
            return refusal

    methods = {name: (method, inspect.signature(method).parameters)
               for name, method in inspect.getmembers(auth_svc, inspect.iscoroutinefunction) if not name.startswith('_')}
    others = {name for name, (_, parameters) in methods.items() if 'request' not in parameters}
    assert others == {'apply', 'create_user', 'load_module', 'set_login_handlers'}, 'Does a new one take a request? Then call it `request`.'
    return {name: partial(_call, method, parameters) for name, (method, parameters) in methods.items() if 'request' in parameters}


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
            request = mock.Mock(headers=key, config_dict={IDENTITY_KEY: mock.AsyncMock(
                identify=mock.AsyncMock(return_value=None))})
            assert await auth_svc.get_permissions(request) == (team, auth_svc.Access.APP)


async def test_too_many_wrong_keys_and_passwords_are_refused_at_once(api_v2_client, auth_svc, compared):
    """A key that was right before still works."""
    assert await _status(api_v2_client, RED) == 200
    compared.clear()
    with mock.patch('app.utility.config_util.HashChecker.MAX_WAITING', 0):
        assert await _status(api_v2_client, {HEADER_API_KEY: 'x'}) == 503
        answer = await api_v2_client.post('/enter', data=dict(LOGIN, password='admin'), allow_redirects=False)
        assert answer.status == 503 and not answer.cookies
        assert await _status(api_v2_client, RED) == 200
    assert compared == []
    assert await _status(api_v2_client, {HEADER_API_KEY: 'x'}) == 401


async def test_a_busy_server_says_so_on_every_route(api_v2_client):
    """Each route that compares a key or password answers a caller it has no time for with 503, and not as if the key or
    password were wrong. The answer is the same for a right one, a wrong one and an unknown name."""
    async def _answers(method, path, key, form):
        api_v2_client.session.cookie_jar.clear()
        answer = await api_v2_client.request(method, path, headers=key, data=form, allow_redirects=False)
        return answer.status, await answer.text(), sorted(answer.headers), len(answer.cookies)

    requests, with_a_check, problems = sorted(set(_requests(api_v2_client.app))), [], []
    for method, path in requests:
        times = []
        for caller in ('wrong', 'unknown'):
            with mock.patch.object(PasswordHasher, 'verify', side_effect=VerifyMismatchError) as verify:
                await _answers(method, path, *CALLERS[caller])
            times.append(verify.call_count)
        if times[0] != times[1]:
            problems.append((method, path, 'compared', times))
        if any(times):
            with_a_check.append(path)
            with mock.patch('app.utility.config_util.HashChecker.MAX_WAITING', 0):
                answers = [await _answers(method, path, *caller) for caller in CALLERS.values()]
            if answers[0][0] != 503 or any(answer != answers[0] for answer in answers):
                problems.append((method, path, [status for status, *_ in answers]))
    assert problems == []
    assert len(with_a_check) >= 100 and '/enter' in with_a_check, len(with_a_check)


async def test_a_busy_server_still_answers_who_is_logged_in(api_v2_client, api_cookies):
    """Nothing has to be compared for a login that exists, so each route answers it as at any other time."""
    async def _answer(method, path):
        api_v2_client.session.cookie_jar.clear()
        return (await api_v2_client.request(method, path, cookies=cookies, data=LOGIN, allow_redirects=False)).status

    cookies = {COOKIE_SESSION: api_cookies[COOKIE_SESSION].value}
    requests = sorted({request for request in _requests(api_v2_client.app) if request[1] not in ('/enter', '/logout')})
    different = []
    for request in requests:
        usual = [await _answer(*request) for _ in range(2)][1]  # the first one may have changed something
        with mock.patch('app.utility.config_util.HashChecker.MAX_WAITING', 0):
            if await _answer(*request) != usual:
                different.append((request, usual))
    assert different == []
    assert len(requests) >= 100


@pytest.mark.parametrize('unusable', [None, '', 12345])
async def test_each_name_is_compared_once(api_v2_client, auth_svc, compared, unusable):
    """Every user, one whose password in the settings cannot be used, and an unknown name. Only a user's own password is right."""
    usable = list(auth_svc.user_map)
    users = {'unusable': auth_svc.User('unusable', unusable, ('red', 'app')), **auth_svc.user_map}
    times, logged_in = {}, []
    with mock.patch.dict(auth_svc.user_map, users, clear=True):
        for name in [*users, 'nobody']:
            for password in ('admin', 'not the password'):
                compared.clear()
                api_v2_client.session.cookie_jar.clear()
                answer = await api_v2_client.post('/enter', data=dict(username=name, password=password), allow_redirects=False)
                times[name, password] = len(compared)
                if answer.cookies:
                    logged_in.append((name, password))
    assert set(times.values()) == {1}, times
    assert logged_in == [(name, 'admin') for name in usable] != []


@pytest.mark.parametrize('caller', [*CALLERS, 'blue'])
async def test_no_method_compares_a_hash_on_the_event_loop(methods_for_a_request, auth_svc, caller):
    """Also in the methods that a route only reaches with a right key. No key is recognized from an earlier request."""
    def _verify(self, hash_val, text):
        threads.append(threading.get_ident())
        return verify(self, hash_val, text)

    verify, on_the_loop, with_a_check = PasswordHasher.verify, [], []
    with mock.patch.object(PasswordHasher, 'verify', _verify):
        for name, call in methods_for_a_request.items():
            threads = []
            with mock.patch.dict(auth_svc._known_api_keys, clear=True):
                await call(*CALLERS.get(caller, (BLUE, LOGIN)))
            if threads:
                with_a_check.append(name)
            if threading.get_ident() in threads:
                on_the_loop.append(name)
    assert on_the_loop == []
    assert len(methods_for_a_request) >= 9 and len(with_a_check) >= 5, (list(methods_for_a_request), with_a_check)


async def test_each_method_that_may_be_busy_says_so(methods_for_a_request, busy):
    """The methods for a request in the authentication service. Plugins call them: the interface names the answer, or the
    method itself if it is not in the interface."""
    may_be_busy = [name for name, call in methods_for_a_request.items()
                   if isinstance(await call(*CALLERS['right']), web.HTTPServiceUnavailable)]
    unnamed = [name for name in may_be_busy
               if 'HTTPServiceUnavailable' not in (inspect.getdoc(getattr(AuthServiceInterface, name, getattr(AuthService, name))) or '')]
    assert unnamed == []
    assert len(may_be_busy) >= 5, may_be_busy


async def test_the_login_page_gets_a_reason(api_v2_client, busy, caplog):
    """The answer says what to do, and the log has no error for it."""
    answer = await api_v2_client.post('/enter', data=LOGIN, allow_redirects=False)
    assert 'Try again' in await answer.text()
    assert not [record for record in caplog.records if record.levelname in ('ERROR', 'CRITICAL')
                and record.name in ('auth_svc', 'default_login_handler')]
