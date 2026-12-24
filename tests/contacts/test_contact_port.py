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

"""A contact that cannot open its port says so in the log: the server goes on without it, so nothing else tells."""

import asyncio
import errno
import importlib
import logging
import os
import socket

import pytest

from aiohttp import web

from app.utility.base_world import BaseWorld
from tests.contacts.contact_settings import CONTACTS, TUNNELS, LocalSettings

REASONS = {'taken': os.strerror(errno.EADDRINUSE).lower(), 'impossible': '0-65535'}
LISTENING = 6  # contacts and tunnels that listen themselves
LOG_WAIT = 5  # seconds


@pytest.fixture
def settings(init_base_world, app_svc, data_svc, file_svc, monkeypatch, tmp_path):
    settings = LocalSettings()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setitem(BaseWorld._app_configuration, 'main', settings)
    monkeypatch.setattr(app_svc, '_application', web.Application())
    return settings


@pytest.fixture
def no_port(request, settings):
    """Another program has the port of each contact, or its setting names a port that cannot be. -> what the log has to say"""
    others = []
    for place in [place for place in settings.places if not place.endswith('.host')]:
        host, _, port = str(settings[place]).rpartition(':')
        if request.param == 'impossible':
            settings[place] = '%s:65536' % host if host else 65536
            continue
        for kind in (socket.SOCK_STREAM, socket.SOCK_DGRAM):
            others.append(socket.socket(type=kind))
            others[-1].bind(('127.0.0.1', int(port)))
            if kind == socket.SOCK_STREAM:
                others[-1].listen()
    yield REASONS[request.param]
    for other in others:
        other.close()


class TestContactWithoutItsPort:
    @pytest.mark.parametrize('no_port', REASONS, indirect=True)
    async def test_every_contact_says_so(self, app_svc, contact_svc, settings, no_port, caplog):
        listening, silent = [], []
        for name in CONTACTS + TUNNELS:
            settings.read.clear()
            caplog.clear()
            await self._start(name, app_svc, contact_svc)
            if settings.read & settings.places:
                listening.append(name)
                if not any(no_port in line.lower() for line in await self._errors(caplog)):
                    silent.append(name)
        assert silent == []
        assert len(listening) >= LISTENING, 'found only %s' % listening

    @pytest.mark.parametrize('no_port', ['taken'], indirect=True)
    @pytest.mark.parametrize('name', ['contact_tcp', 'contact_websocket'])
    async def test_it_is_one_line_that_names_the_port(self, app_svc, contact_svc, settings, no_port, caplog, name):
        await self._start(name, app_svc, contact_svc)
        lines = await self._errors(caplog)
        place, = settings.read & settings.places
        assert len(lines) == 1 and settings[place].split(':')[1] in lines[0] and '\n' not in lines[0], lines

    @staticmethod
    async def _start(name, app_svc, contact_svc):
        """As the server does it: in the background, and an error does not come back."""
        if name in TUNNELS:
            await contact_svc.register_tunnel(importlib.import_module('app.contacts.tunnels.%s' % name).Tunnel(app_svc.get_services()))
        else:
            await contact_svc.register_contact(importlib.import_module('app.contacts.%s' % name).Contact(app_svc.get_services()))
        await asyncio.sleep(0.01)

    @staticmethod
    async def _errors(caplog):
        """The errors in the log, once there is one."""
        for _ in range(LOG_WAIT * 100):
            if any(record.levelno >= logging.ERROR for record in caplog.records):
                break
            await asyncio.sleep(0.01)
        return [record.getMessage() for record in caplog.records if record.levelno >= logging.ERROR]
