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

"""Every cookie that the server hands out has a SameSite rule. The routes come from the running app, so a new route is
checked without a change here; each one is asked with and without a login, with the login form as the body."""

import re

import pytest

from app.service.auth_svc import COOKIE_SESSION

LOGIN_FORM = dict(username='admin', password='admin')
WEEK = 7 * 24 * 60 * 60  # session_expiration_days in conf/default.yml


async def _cookies_from(client, method, path, **kwargs):
    """The cookies that the answer to one request sets. The client itself keeps none."""
    client.session.cookie_jar.clear()
    resp = await client.request(method, path, allow_redirects=False, **kwargs)
    client.session.cookie_jar.clear()
    return resp.cookies


@pytest.fixture
async def session_cookie(api_v2_client):
    return (await _cookies_from(api_v2_client, 'POST', '/enter', data=LOGIN_FORM))[COOKIE_SESSION]


def _requests_to_all_routes(app):
    for route in app.router.routes():
        path = re.sub(r'\{[^}]*\}', 'unknown', route.resource.canonical)
        for method in ('GET', 'POST') if route.method == '*' else (route.method,):
            yield method, path


async def test_session_cookie_rules(session_cookie):
    rules = {name: session_cookie[name] for name in ('samesite', 'httponly', 'secure', 'path', 'max-age')}

    # no Secure: a first installation has no https
    assert rules == {'samesite': 'Lax', 'httponly': True, 'secure': '', 'path': '/', 'max-age': str(WEEK)}


async def test_every_cookie_has_a_same_site_rule(api_v2_client, session_cookie):
    signed_in = {session_cookie.key: session_cookie.value}
    requests = set(_requests_to_all_routes(api_v2_client.app))
    rules = {}
    for method, path in sorted(requests):
        body = dict() if method in ('GET', 'HEAD') else dict(data=LOGIN_FORM)
        for cookies in (None, signed_in):
            for cookie in (await _cookies_from(api_v2_client, method, path, cookies=cookies, **body)).values():
                if cookie.value:  # an empty one tells the browser to forget the cookie
                    rules[cookie.key, method, path] = cookie['samesite']

    assert len(requests) >= 120
    assert (COOKIE_SESSION, 'POST', '/enter') in rules
    assert {found: rule for found, rule in rules.items() if rule not in ('Lax', 'Strict')} == {}
