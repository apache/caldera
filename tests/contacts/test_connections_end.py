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

"""No contact or tunnel keeps a connection that it does not serve: that of a client that is no agent, or has left."""

import asyncio
import contextlib
import contextvars
import importlib

import pytest_asyncio
from aiohttp import web

from app.utility.base_world import BaseWorld
from tests.contacts.contact_settings import CONTACTS, TUNNELS, LocalSettings

AT_LEAST = 4  # contacts and tunnels that take connections: 4 were found when the test was written
START_LIMIT = 30  # seconds until these listen
END_LIMIT = 5  # seconds for a contact to answer a client or to end its connection
# What a client that is no agent may send first. The last ones have the form of an agent's profile, but not its content.
FIRST_MESSAGES = [b'', b'\n', b'GET / HTTP/1.0\r\n\r\n', b'\xff\xfe\x00\n', b'"text"\n', b'5\n', b'{}\n', b'{"executors": 5}\n',
                  b'{"executors": "sh", "paw": 5}\n']


async def _wait_until(condition, limit):
    for _ in range(limit * 100):
        if condition():
            return True
        await asyncio.sleep(0.01)
    return False


@pytest_asyncio.fixture
async def listening(init_base_world, app_svc, contact_svc, data_svc, file_svc, tmp_path, monkeypatch):
    """All contacts and tunnels, started on free ports -> (name, server) of each that takes connections, and what it took"""
    servers, taken, before, name = [], [], asyncio.all_tasks(), contextvars.ContextVar('name')
    create_server = asyncio.base_events.BaseEventLoop.create_server
    init_protocol = asyncio.StreamReaderProtocol.__init__

    def init_protocol_that_closes_nothing(protocol, reader, serve=None, *args, **kwargs):
        """As in Python 3.11.2. A newer Python closes the connection of a client whose service fails."""
        async def serve_and_keep(*streams):
            with contextlib.suppress(Exception):
                await serve(*streams)
        init_protocol(protocol, reader, serve and serve_and_keep, *args, **kwargs)

    async def recording_create_server(loop, protocol_factory, *args, **kwargs):
        def make_protocol():
            protocol = protocol_factory()
            connection_made = protocol.connection_made
            protocol.connection_made = lambda transport: (taken.append(transport), connection_made(transport))
            return protocol
        server = await create_server(loop, make_protocol, *args, **kwargs)
        servers.append((name.get(), server))
        return server

    monkeypatch.chdir(tmp_path)
    monkeypatch.setitem(BaseWorld._app_configuration, 'main', LocalSettings())
    monkeypatch.setattr(app_svc, '_application', web.Application())
    monkeypatch.setattr(asyncio.base_events.BaseEventLoop, 'create_server', recording_create_server)
    monkeypatch.setattr(asyncio.StreamReaderProtocol, '__init__', init_protocol_that_closes_nothing)
    for contact in CONTACTS:
        name.set(contact)
        await contact_svc.register_contact(importlib.import_module('app.contacts.%s' % contact).Contact(app_svc.get_services()))
    for tunnel in TUNNELS:
        name.set(tunnel)
        await contact_svc.register_tunnel(importlib.import_module('app.contacts.tunnels.%s' % tunnel).Tunnel(app_svc.get_services()))
    await _wait_until(lambda: len(servers) >= AT_LEAST, START_LIMIT)
    yield servers, taken
    for _, server in servers:
        server.close()
    for transport in taken:
        transport.abort()
    for task in asyncio.all_tasks() - before - {asyncio.current_task()}:
        task.cancel()
    await asyncio.sleep(0.1)


async def _connect(server, message):
    reader, writer = await asyncio.open_connection(*server.sockets[0].getsockname()[:2])
    writer.write(message)
    return reader, writer


async def test_client_that_is_no_agent_gets_an_answer_or_the_end(listening):
    servers, _ = listening
    assert len({name for name, _ in servers}) >= AT_LEAST, 'found only %s' % servers
    waiting = []
    for name, server in servers:
        for message in FIRST_MESSAGES[1:]:  # a client that sends nothing may still be an agent
            reader, writer = await _connect(server, message)
            if not (await asyncio.wait({asyncio.ensure_future(reader.read(1))}, timeout=END_LIMIT))[0]:
                waiting.append((name, message))
            writer.transport.abort()
    assert not waiting


async def test_no_connection_stays_when_the_client_has_left(listening):
    servers, taken = listening
    assert len({name for name, _ in servers}) >= AT_LEAST, 'found only %s' % servers
    kept = []
    for name, server in servers:
        for message in FIRST_MESSAGES:
            known = len(taken)
            _, writer = await _connect(server, message)
            assert await _wait_until(lambda known=known: len(taken) > known, START_LIMIT)
            writer.close()
            if not await _wait_until(lambda known=known: all(transport.is_closing() for transport in taken[known:]), END_LIMIT):
                kept.append((name, message))
    assert not kept
