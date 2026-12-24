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
"""Everybody whom the LDAP directory knows can sign in with LDAP, whatever characters the name has and whatever the settings for the
search of the group are. An answer of the directory that is an error changes no group: the next login asks again.

The real login route and the real ldap3 library, with the in-memory directory of ldap3 instead of a server. The characters come
from the string module, the errors that a directory can answer from ldap3."""
import ast
import inspect
import re
import string

import pytest

from app.service.login_handlers import default
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld

ldap3 = pytest.importorskip('ldap3')
RESULT_CODES = ldap3.core.results.RESULT_CODES
NOBODY = {ldap3.core.results.RESULT_SUCCESS, ldap3.core.results.RESULT_NO_SUCH_OBJECT}  # the answers that say that the search found nobody

BASE = 'ou=people,dc=example,dc=org'
NAMES = ['jane', 'Jane Doe', 'Jane Müller', 'Doe, Jane', 'Jane Doe (ext)', 'Doe\\, Jane'] + [
    name % character for character in string.punctuation for name in ('%sjane', 'jane%sdoe', 'jane%s')]
# RFC 4514: these characters have a backslash before them in a path, and a # at the start of the name
PATH = r'cn=((?!#)(?:[^\\",+;<>]|\\[\\",+;<>=# ])+),' + re.escape(BASE)
# setting user_format -> how the directory finds the name in what it is sent
FORMS = {None: PATH, '{user_attr}={user},{dn}': PATH, 'cn={user},ou=people,dc=example,dc=org': PATH, '{unknown}={user}': PATH,
         '{user},ou=people,dc=example,dc=org': '(.*),' + re.escape(BASE),  # the user types the first part of the path too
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
        form = FORMS.get(BaseWorld.get_config('ldap').get('user_format'))
        found = form and re.fullmatch(form, user)
        name = found and (re.sub(r'\\(.)', r'\1', found[1]) if form == PATH else found[1])
        return connect(server, user=accounts.get(name, 'uid=nobody'), password=password, client_strategy=ldap3.MOCK_SYNC)
    monkeypatch.setattr(ldap3, 'Server', lambda *_: directory)
    monkeypatch.setattr(ldap3, 'Connection', connection)


@pytest.fixture
async def sign_in(web_client, directory):
    async def _sign_in(name, password, again=False, **settings):
        """-> the groups of the user after the login, or None. The server knows no user yet, unless it is a login again."""
        BaseWorld.set_config('main', 'ldap', dict(dn=BASE, server='ldap://in-memory', user_attr='cn') | settings)
        auth_svc = BaseService.get_service('auth_svc')
        await auth_svc.set_login_handlers(auth_svc.get_services())
        if not again:
            auth_svc.user_map.clear()
        web_client.session.cookie_jar.clear()
        async with web_client.post('/enter', data=dict(username=name, password=password), allow_redirects=False) as answer:
            assert answer.status == 302
        async with web_client.get('/api/v2/agents', headers=dict(KEY='')) as answer:
            if answer.status == 200:
                return auth_svc.user_map[name].permissions
        assert not list(web_client.session.cookie_jar)  # a refused login starts no session
        return None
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


def _settings():
    """The names of the LDAP settings that the login reads"""
    calls = [node for node in ast.walk(ast.parse(inspect.getsource(default))) if isinstance(node, ast.Call)]
    return sorted({ast.literal_eval(call.args[0]) for call in calls if ast.unparse(call.func) == 'self._ldap_config.get'})


# a value that fits nothing in the directory, no value, and values of a wrong form
@pytest.mark.parametrize('value', ['other', None, '', ' ', '*', '(', 'ou=other', '{user}', 'ä'])
@pytest.mark.parametrize('setting', _settings())
async def test_wrong_setting_is_no_server_error(sign_in, caplog, setting, value):
    """The answer is a login or a refusal, which sign_in checks."""
    name = 'jane-doe'
    settings = dict(user_format='cn={user},ou=people,dc=example,dc=org') | {setting: value}  # the path of the user is right
    assert await sign_in(name, 'pw', **settings) in (None, ('red', 'app'), ('blue', 'app'))
    assert await sign_in(name, 'wrong', **settings) is None
    assert 'Error handling request' not in caplog.text


async def test_user_without_an_entry_for_the_group_signs_in_as_one_without_a_group(sign_in, caplog):
    """The password was right, so only the search for the group finds nobody. The log says so."""
    user = NAMES[1]  # in the red group, when it is found
    user_format = 'cn={user},ou=people,dc=example,dc=org'
    assert await sign_in(user, 'pw', user_format=user_format) == ('red', 'app')
    assert 'group' not in caplog.text
    assert await sign_in(user, 'pw', user_format=user_format, user_attr='mail') == ('blue', 'app')
    assert 'user_attr' in caplog.text


@pytest.mark.parametrize('code', sorted(RESULT_CODES))
async def test_failed_search_for_the_group_gives_no_group(sign_in, monkeypatch, caplog, code):
    """The directory accepts the password and answers the first search for the group without an entry and with this result."""
    user = NAMES[1]  # in the red group
    search, answers = ldap3.strategy.mockSync.MockSyncStrategy.mock_search, [code]

    def fail_once(*args):
        if answers:
            return [], dict(resultCode=answers.pop(), matchedDN='', diagnosticMessage='', referral=None)
        return search(*args)
    monkeypatch.setattr(ldap3.strategy.mockSync.MockSyncStrategy, 'mock_search', fail_once)
    first = await sign_in(user, 'pw')
    assert not answers
    if code in NOBODY:
        assert first == ('blue', 'app')
        assert 'found nobody' in caplog.text
    else:
        assert first is None
        assert '(%d)' % code in caplog.text and 'found nobody' not in caplog.text
        assert await sign_in(user, 'pw', again=True) == ('red', 'app')


def test_result_codes_are_found():
    assert len(RESULT_CODES) >= 50 and NOBODY < set(RESULT_CODES)


def test_settings_match_the_app():
    assert {'dn', 'group_attr', 'red_group', 'server', 'user_attr', 'user_format'} <= set(_settings())
