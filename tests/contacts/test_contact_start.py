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

"""The server starts its contacts in the background. A start that fails is seen in the log, and one that waits is not lost."""

import asyncio
import gc
import importlib
import logging
import socket
from types import SimpleNamespace

import pytest

from aiohttp import web

from app.utility.base_world import BaseWorld
from tests.contacts.contact_settings import CONTACTS, TUNNELS, LocalSettings


@pytest.fixture
def settings(init_base_world, app_svc, monkeypatch, tmp_path):
    settings = LocalSettings()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setitem(BaseWorld._app_configuration, 'main', settings)
    monkeypatch.setattr(app_svc, '_application', web.Application())
    return settings


@pytest.fixture
def taken_ports(settings):
    """Another program listens wherever a contact would."""
    sockets = []
    for port in {int(str(settings[place]).split(':')[-1]) for place in settings.places if not place.endswith('.host')}:
        for kind in (socket.SOCK_STREAM, socket.SOCK_DGRAM):
            sockets.append(socket.socket(type=kind))
            sockets[-1].bind(('127.0.0.1', port))
        sockets[-2].listen()
    yield
    for taken in sockets:
        taken.close()


@pytest.fixture
async def ended_tasks():
    """Ends what a test has started."""
    before = asyncio.all_tasks()
    yield
    left = asyncio.all_tasks() - before - {asyncio.current_task()}
    for task in left:
        task.cancel()
    await asyncio.gather(*left, return_exceptions=True)


@pytest.mark.usefixtures('data_svc', 'file_svc', 'ended_tasks')
class TestStartOfAContact:
    @pytest.mark.usefixtures('taken_ports')
    async def test_a_port_that_is_taken_is_seen_in_the_log(self, app_svc, contact_svc, settings, caplog):
        listening, silent = [], []
        for name in CONTACTS + TUNNELS:
            settings.read.clear()
            caplog.clear()
            if name in TUNNELS:
                await contact_svc.register_tunnel(importlib.import_module('app.contacts.tunnels.' + name).Tunnel(app_svc.get_services()))
            else:
                await contact_svc.register_contact(importlib.import_module('app.contacts.' + name).Contact(app_svc.get_services()))
            await asyncio.sleep(0.01)
            if settings.read & settings.places:
                listening.append(name)
                if not await self._comes(lambda: any('address already in use' in record.getMessage().lower()
                                                     for record in caplog.records if record.levelno == logging.ERROR)):
                    silent.append(name)
        assert silent == []
        assert len(listening) >= 6

    @pytest.mark.parametrize('kind', ['contact', 'tunnel'])
    async def test_a_start_that_waits_is_not_lost(self, contact_svc, kind):
        """It asks another program, and nothing but its own task refers to the stream that the answer comes from."""
        asked, may_answer, answers = asyncio.Event(), asyncio.Event(), []

        async def answer(_, writer):
            asked.set()
            await may_answer.wait()
            writer.write(b'yes\n')
            writer.close()

        async def start():
            reader, _ = await asyncio.open_connection(*server.sockets[0].getsockname())
            answers.append(await reader.readline())

        async with await asyncio.start_server(answer, '127.0.0.1', 0) as server:
            await getattr(contact_svc, 'register_' + kind)(SimpleNamespace(name='test', start=start))
            await asyncio.wait_for(asked.wait(), 5)
            await asyncio.sleep(0.01)
            gc.collect()
            may_answer.set()
            await self._comes(lambda: answers)
        assert answers == [b'yes\n']

    @staticmethod
    async def _comes(condition):
        for _ in range(500):
            if condition():
                return True
            await asyncio.sleep(0.01)
        return False
