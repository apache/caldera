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

"""What a login is worth after a restart of the server.

Each start is a new AuthService with the settings and the folder data/ of the one before. The files that it leaves there
are found by looking into the folder, and the users are those of conf/default.yml.
"""

import copy
from functools import partial
from pathlib import Path
from unittest import mock

import pytest
import yaml
from aiohttp import web
from aiohttp_security import SessionIdentityPolicy
from aiohttp_session.cookie_storage import EncryptedCookieStorage
from argon2 import PasswordHasher
from cryptography.fernet import Fernet

from app.api.v2 import security
from app.service.auth_svc import AuthService, LoginPolicy
from app.service.file_svc import FileSvc
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld

QUICK_HASHER = partial(PasswordHasher, time_cost=1, memory_cost=8, parallelism=1)
SHIPPED = yaml.safe_load((Path(__file__).parents[2] / 'conf' / 'default.yml').read_text())
USERS = [(group, name) for group, members in SHIPPED['users'].items() for name in members]
ENCRYPTORS = {SHIPPED['encryption_key']: Fernet(Fernet.generate_key()), 'another-key': Fernet(Fernet.generate_key())}


class Server:
    """The login part of a server that has started with these settings."""

    def __init__(self, client, max_age):
        self.client, self.max_age = client, max_age

    async def login(self, name):
        """The cookie of this user."""
        self.client.session.cookie_jar.clear()
        password = next(SHIPPED['users'][group][name] for group, user in USERS if user == name)
        answer = await self.client.post('/enter', data=dict(username=name, password=password), allow_redirects=False)
        return {key: morsel.value for key, morsel in answer.cookies.items()}

    async def accepts(self, cookie):
        self.client.session.cookie_jar.clear()
        answer = await self.client.get('/private', cookies=cookie)
        assert answer.status in (200, 401)
        return bool(cookie) and answer.status == 200


@pytest.fixture
def start(tmp_path, monkeypatch, aiohttp_client):
    async def private(request):
        return web.Response()

    async def _start(config):
        BaseWorld.apply_config('main', config, apply_hash=True)
        BaseService._services.clear()
        FileSvc()
        auth_svc, app = AuthService(), web.Application()
        app.router.add_post('/enter', security.authentication_exempt(auth_svc.login_user))
        app.router.add_get('/private', private)
        with mock.patch('app.service.auth_svc.EncryptedCookieStorage', side_effect=EncryptedCookieStorage) as storage:
            await auth_svc.apply(app, config['users'])
        await auth_svc.set_login_handlers(auth_svc.get_services())
        app.middlewares.append(security.authentication_required_middleware_factory(auth_svc))
        return Server(await aiohttp_client(app), storage.call_args.kwargs['max_age'])

    (tmp_path / 'data').mkdir()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr('app.utility.config_util.PasswordHasher', QUICK_HASHER)
    monkeypatch.setattr(FileSvc, '_get_encryptor', lambda self: ENCRYPTORS[self.get_config('encryption_key')])
    monkeypatch.setattr(BaseWorld, '_app_configuration', {})
    monkeypatch.setattr(BaseService, '_services', {})
    return _start


@pytest.fixture
def config():
    return copy.deepcopy(SHIPPED)


def _cut(size):
    return lambda path: path.write_bytes(path.read_bytes()[:size])


def _is_a_folder(path):
    path.unlink()
    path.mkdir()


DAMAGES = {'empty': _cut(0), 'cut-at-5': _cut(5), 'cut-at-32': _cut(32), 'cut-at-60': _cut(60), 'cut-at-the-end': _cut(-1),
           'other-content': lambda path: path.write_bytes(b'x' * 40), 'not-readable': lambda path: path.chmod(0o200)}


async def test_a_login_outlasts_a_restart(start, config):
    """The settings are the same, also if they were saved in another order."""
    server = await start(config)
    cookies = [await server.login(name) for _, name in USERS]
    for _ in range(2):
        config['users'] = {group: dict(reversed(members.items())) for group, members in reversed(config['users'].items())}
        config = yaml.safe_load(yaml.safe_dump(config, sort_keys=False))
        server = await start(config)
        assert [await server.accepts(cookie) for cookie in cookies] == [True] * len(USERS)
    assert len(USERS) >= 3


@pytest.mark.parametrize('damage', DAMAGES.values(), ids=DAMAGES)
async def test_a_file_that_cannot_be_read_stops_no_start(start, config, damage):
    """Each file in data/ that a start leaves is damaged in turn. It is made anew, so that later restarts end no login."""
    await start(config)
    sizes = {path.name: path.stat().st_size for path in Path('data').iterdir()}
    assert sizes
    for name, size in sizes.items():
        damage(Path('data') / name)
        server = await start(config)
        cookie = await server.login('red')
        assert await server.accepts(cookie)
        Path('data', name).chmod(0o600)
        assert Path('data', name).stat().st_size == size
        assert await (await start(config)).accepts(cookie)


async def test_a_file_that_cannot_be_written_stops_no_start(start, config):
    await start(config)
    for path in list(Path('data').iterdir()):
        _is_a_folder(path)
    server = await start(config)
    assert await server.accepts(await server.login('red'))


async def test_a_start_with_other_settings_stops_no_later_start(start, config, caplog):
    """The server was started with --insecure once, for example, and then killed."""
    await start(dict(config, encryption_key='another-key'))
    caplog.clear()
    server = await start(config)
    cookie = await server.login('red')
    assert any('--fresh is not needed' in record.getMessage() for record in caplog.records)
    assert await (await start(config)).accepts(cookie)


def _new_password(members, name):
    members[name] = 'a new password'


def _no_password(members, name):
    members[name] = None


def _removed(members, name):
    del members[name]


@pytest.mark.parametrize('change', [_new_password, _no_password, _removed])
@pytest.mark.parametrize('group, name', USERS, ids=lambda text: text)
async def test_a_login_ends_when_its_user_changes(start, config, group, name, change):
    """The change is made in the configuration file while the server is stopped."""
    cookie = await (await start(config)).login(name)
    change(config['users'][group], name)
    assert not await (await start(config)).accepts(cookie)


async def test_a_login_ends_when_its_user_changes_teams(start, config):
    cookie = await (await start(config)).login('blue')
    config['users']['red']['blue'] = config['users']['blue'].pop('blue')
    assert not await (await start(config)).accepts(cookie)


async def test_a_login_ends_when_it_does_not_hold_its_page(start, config, monkeypatch):
    """The logins of earlier versions do not. Behind a proxy the server may need that page, so everybody logs in once after the update."""
    with monkeypatch.context() as earlier:
        earlier.setattr(LoginPolicy, 'remember', SessionIdentityPolicy.remember)
        cookie = await (await start(config)).login('red')
    server = await start(config)
    assert not await server.accepts(cookie)
    assert await server.accepts(await server.login('red'))


@pytest.mark.parametrize('days', ['is missing', None, '', 0, -1, 'never', [], float('inf'), float('nan')], ids=str)
async def test_every_login_ends_some_day(start, config, days):
    """Without a usable number of days it is the one that a new installation has."""
    shipped = config.pop('session_expiration_days')
    if days != 'is missing':
        config['session_expiration_days'] = days
    assert (await start(config)).max_age == shipped * 86400


async def test_the_number_of_days_is_used(start, config):
    assert (await start(dict(config, session_expiration_days=0.5))).max_age == 43200
    assert (await start(dict(config, session_expiration_days='3'))).max_age == 3 * 86400
