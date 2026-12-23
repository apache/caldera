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

"""Whatever a password, a key or a list of users is in the configuration file, the server starts or names the setting, and
nobody gets in without a password.

The settings are those of conf/default.yml that a start hashes, and the lists that hold them, so a new one is tested
without a change here.
"""

import copy
import datetime
from functools import partial
from pathlib import Path

import pytest
import yaml
from aiohttp import web
from argon2 import PasswordHasher

from app.api.v2 import security
from app.service.auth_svc import AuthService
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld
from app.utility.config_util import hash_config_creds

QUICK_HASHER = partial(PasswordHasher, time_cost=1, memory_cost=8, parallelism=1)
SHIPPED = yaml.safe_load((Path(__file__).parents[2] / 'conf' / 'default.yml').read_text())
# What YAML makes of an empty value, digits, yes, a date and so on
ODD_VALUES = [None, '', 0, 12345678, 1.5, True, False, datetime.date(2026, 1, 2), [], ['one'], {}, {'one': None},
              {'one': {'two': None}}]


def _values(config, path=()):
    """(the names that lead to it, value) of every value in the settings that is no group of others."""
    for name, value in config.items():
        if isinstance(value, dict):
            yield from _values(value, path + (name,))
        else:
            yield path + (name,), value


def _credentials():
    """The settings that a start hashes, each as the names that lead to it."""
    hashed = copy.deepcopy(SHIPPED)
    hash_config_creds(hashed)
    after = dict(_values(hashed))
    return [path for path, value in _values(SHIPPED) if after[path] != value]


CREDENTIALS = _credentials()
GROUPS = sorted({path[:length] for path in CREDENTIALS for length in range(1, len(path))})


def _with(path, value):
    """The shipped settings with this one changed."""
    config = holder = copy.deepcopy(SHIPPED)
    for name in path[:-1]:
        holder = holder[name]
    holder[path[-1]] = value
    return config


@pytest.fixture
def start(tmp_path, monkeypatch, aiohttp_client):
    """Starts the login part of a server with these settings. Returns what asks it, with a key or after a login."""
    async def private(request):
        return web.Response()

    async def _start(config):
        BaseWorld.apply_config('main', config, apply_hash=True)
        auth_svc, app = AuthService(), web.Application()
        app.router.add_post('/enter', security.authentication_exempt(auth_svc.login_user))
        app.router.add_get('/private', private)
        await auth_svc.apply(app, config['users'])
        await auth_svc.set_login_handlers(auth_svc.get_services())
        app.middlewares.append(security.authentication_required_middleware_factory(auth_svc))
        client = await aiohttp_client(app)

        async def gets_in(key=None, login=()):
            client.session.cookie_jar.clear()
            if login:
                await client.post('/enter', data=dict(zip(('username', 'password'), login)), allow_redirects=False)
            answer = await client.get('/private', headers={} if key is None else {'KEY': key})
            assert answer.status in (200, 401)
            return answer.status == 200
        return gets_in

    (tmp_path / 'data').mkdir()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr('app.utility.config_util.PasswordHasher', QUICK_HASHER)
    monkeypatch.setattr(BaseWorld, '_app_configuration', {})
    monkeypatch.setattr(BaseService, '_services', {})
    return _start


def test_the_settings_are_found():
    assert len(CREDENTIALS) >= 5 and len(GROUPS) >= 3, (CREDENTIALS, GROUPS)


@pytest.mark.parametrize('value', ODD_VALUES, ids=repr)
@pytest.mark.parametrize('path', CREDENTIALS + GROUPS, ids='.'.join)
async def test_an_odd_value_stops_nothing_and_lets_nobody_in(caplog, start, path, value):
    config = _with(path, value)
    try:
        gets_in = await start(config)
    except ValueError as e:
        assert path in GROUPS and '.'.join(path) in str(e)
        return
    if path in CREDENTIALS and value not in (None, ''):
        assert any('.'.join(path) in record.getMessage() for record in caplog.records)

    for *group, name in CREDENTIALS:
        changed = path == tuple([*group, name])[:len(path)]
        shipped = dict(_values(SHIPPED))[tuple([*group, name])]
        tries = {'', 'None', str(value), repr(value), yaml.safe_dump(value).split('\n')[0]} if changed else {shipped}
        for text in tries:
            assert await (gets_in(login=(name, text)) if group else gets_in(key=text)) is not changed, (name, text)
    assert not await gets_in(login=('one', 'None'))
