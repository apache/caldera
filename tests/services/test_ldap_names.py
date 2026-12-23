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
"""Everybody whom the LDAP directory knows can sign in with LDAP, whatever characters the name has.

The real login route and the real ldap3 library, with the in-memory directory of ldap3 instead of a server. The characters come
from the string module."""
import re
import string

import pytest

from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld

ldap3 = pytest.importorskip('ldap3')

BASE = 'ou=people,dc=example,dc=org'
NAMES = ['jane', 'Jane Doe', 'Jane Müller', 'Doe, Jane', 'Jane Doe (ext)', 'Doe\\, Jane'] + [
    name % character for character in string.punctuation for name in ('%sjane', 'jane%sdoe', 'jane%s')]
# RFC 4514: these characters have a backslash before them in a path, and a # at the start of the name
PATH = r'cn=((?!#)(?:[^\\",+;<>]|\\[\\",+;<>=# ])+),' + re.escape(BASE)
# setting user_format -> how the directory finds the name in what it is sent
FORMS = {None: PATH, '{user_attr}={user},{dn}': PATH, 'cn={user},ou=people,dc=example,dc=org': PATH, '{unknown}={user}': PATH,
         'EXAMPLE\\{user}': 'EXAMPLE\\\\(.*)', '{user}@example.org': '(.*)@example.org', '{user}': '(.*)'}


@pytest.fixture
def directory(monkeypatch):
    """One account for each name, every second one in the red group"""
    directory, connect = ldap3.Server('in-memory'), ldap3.Connection
    entries = connect(directory, client_strategy=ldap3.MOCK_SYNC).strategy
    accounts = {name: 'uid=%d,%s' % (number, BASE) for number, name in enumerate(NAMES)}
    for number, (name, path) in enumerate(accounts.items()):
        entries.add_entry(path, dict(cn=name, userPassword='pw', objectClass=['person'] + ['red'] * (number % 2)))

    def connection(server, user, password):
        form = FORMS[BaseWorld.get_config('ldap').get('user_format')]
        found = re.fullmatch(form, user)
        name = found and (re.sub(r'\\(.)', r'\1', found[1]) if form == PATH else found[1])
        return connect(server, user=accounts.get(name, 'uid=nobody'), password=password, client_strategy=ldap3.MOCK_SYNC)
    monkeypatch.setattr(ldap3, 'Server', lambda *_: directory)
    monkeypatch.setattr(ldap3, 'Connection', connection)


@pytest.fixture
async def sign_in(web_client, directory):
    async def _sign_in(name, password, **settings):
        """-> the groups of the user after the login, or None"""
        BaseWorld.set_config('main', 'ldap', dict(dn=BASE, server='ldap://in-memory', user_attr='cn', **settings))
        auth_svc = BaseService.get_service('auth_svc')
        await auth_svc.set_login_handlers(auth_svc.get_services())
        auth_svc.user_map.clear()
        web_client.session.cookie_jar.clear()
        async with web_client.post('/enter', data=dict(username=name, password=password), allow_redirects=False) as answer:
            assert answer.status == 302
        async with web_client.get('/api/v2/agents', headers=dict(KEY='')) as answer:
            return auth_svc.user_map[name].permissions if answer.status == 200 else None
    return _sign_in


@pytest.mark.parametrize('user_format', FORMS)
async def test_every_name_can_sign_in(sign_in, user_format):
    settings = dict(user_format=user_format) if user_format else {}
    groups = {name: await sign_in(name, 'pw', **settings) for name in NAMES}
    red, blue = ('red', 'app'), ('blue', 'app')
    assert {name: found for name, found in groups.items() if found != (red if NAMES.index(name) % 2 else blue)} == {}
    assert len(groups) == len(NAMES) >= 100


@pytest.mark.parametrize('user_format', FORMS)
async def test_wrong_password_or_name_is_refused(sign_in, user_format):
    settings = dict(user_format=user_format) if user_format else {}
    assert await sign_in('jane', 'wrong', **settings) is None
    assert await sign_in('nobody', 'pw', **settings) is None
