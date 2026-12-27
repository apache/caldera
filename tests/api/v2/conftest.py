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

import copy
from pathlib import Path
from unittest import mock

import pytest
from argon2 import PasswordHasher
from cryptography.fernet import Fernet

from app.api.v2.handlers import changes_api
from app.api.v2.managers import changes_api_manager
from app.objects.c_operation import Operation
from app.service.event_svc import EventService
from app.service.file_svc import FileSvc
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld
from tests.api.v2.changes_page import KEYS, USERS, Server
from tests.api.v2.old_api import Clock, Recorder, add_objects

FOLDERS = ('abilities', 'adversaries', 'backup', 'facts', 'objectives', 'payloads', 'planners', 'results', 'sources')


@pytest.fixture
async def start_server(tmp_path, monkeypatch):
    """Starts a server with the settings that Caldera ships and an empty folder of its own -> Server. The server looks for
    changes every hundredth of a second. An operation is not run."""
    config = {name: BaseWorld.strip_yml(Server.root / 'conf' / file)[0]
              for name, file in dict(main='default.yml', agents='agents.yml', payloads='payloads.yml').items()}
    config['main'].update({'api_key_%s' % team: key for team, key in KEYS.items()}, users=copy.deepcopy(USERS), exfil_dir='exfil', plugins=[],
                          live_updates_wait_seconds=1)
    monkeypatch.chdir(tmp_path)
    for folder in (*(Path('data') / name for name in FOLDERS), Path('static')):
        folder.mkdir(parents=True)
    for module in (changes_api, changes_api_manager):
        monkeypatch.setattr(module, 'LOOK_SECONDS', 0.01)
    monkeypatch.setattr('app.utility.config_util.PasswordHasher', lambda: PasswordHasher(time_cost=1, memory_cost=8, parallelism=1))
    monkeypatch.setattr(EventService, 'fire_event', mock.AsyncMock())
    monkeypatch.setattr(Operation, 'run', mock.AsyncMock())
    key = Fernet(Fernet.generate_key())  # each takes a second
    monkeypatch.setattr(FileSvc, '_get_encryptor', lambda self: key)
    monkeypatch.setattr(BaseWorld, '_app_configuration', {})
    servers = []

    async def _start(**settings):
        monkeypatch.setattr(BaseService, '_services', {})
        for name, content in copy.deepcopy(config).items():
            BaseWorld.apply_config(name, dict(content, **settings) if name == 'main' else content, apply_hash=True)
        servers.append(Server())
        await servers[-1].start()
        return servers[-1]

    yield _start
    for server in servers:
        await server.stop()


@pytest.fixture
async def server(start_server):
    server = await start_server()
    await server.store_objects()
    return server


@pytest.fixture
async def recorder(start_server, monkeypatch):
    """Tells what a request answers and changes, on a server that has something for each thing that the older API did."""
    Clock.start(monkeypatch)
    server = await start_server()
    await server.store_objects()
    await add_objects(server)
    return Recorder(server, monkeypatch)
