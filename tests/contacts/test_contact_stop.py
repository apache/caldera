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

import asyncio
import glob
import importlib
import os
import re
import socket
import sys
from unittest import mock

import pytest
import yaml

from aiohttp import web

from app.utility.base_world import BaseWorld

CONTACT_DIR = os.path.join(os.path.dirname(__file__), '..', '..', 'app', 'contacts')
SHIPPED_SETTINGS = os.path.join(os.path.dirname(__file__), '..', '..', 'conf', 'default.yml')
STOP_LIMIT = 2  # seconds; contact_svc gives all contacts 5 together, which is only the last resort
HOST_PORT = re.compile(r'^[\w.\-]+:\d+$')
CLIENTS = ['none', 'silent', 'left', 'late-silent', 'late-left']


def _names_in(*folder):
    """The modules in a folder below app/contacts. The server loads each of them (app_svc), so each is checked here: one that
    leaves something open when the server stops fails, whether it has a stop step or not."""
    return sorted(os.path.basename(path)[:-3] for path in glob.glob(os.path.join(CONTACT_DIR, *folder, '*.py')))


CONTACTS, TUNNELS = _names_in(), _names_in('tunnels')


def _known(reason, condition=True):
    """Expected to fail and not changed yet. Strict, so it fails once it is no longer needed; a contact that does not even
    start is a failure all the same (pytest.fail raises no AssertionError)."""
    return pytest.mark.xfail(condition, strict=True, raises=AssertionError, reason=reason)


KNOWN = {
    ('contact_ftp', 'late-silent'): _known(
        'aioftp closes only the connections it already serves; from Python 3.12 its stop then waits for one that arrived '
        'during the stop and stays silent, until contact_svc gives up after 5 seconds', sys.version_info >= (3, 12)),
    **{('contact_websocket', client): _known(
        'websockets gives a client 10 seconds for its first request, also during a stop; the cancelling after the stop ends '
        'that wait, and the connection stays until the process ends') for client in ('silent', 'late-silent')},
    **{('tunnel_ssh', client): _known(
        'the server stops its contacts, not its tunnels: a tunnel listens until the process ends') for client in CLIENTS},
}
CASES = [pytest.param(name, client, marks=KNOWN.get((name, client), ()), id='%s-%s' % (name, client))
         for name in CONTACTS + TUNNELS for client in CLIENTS]


def _free_port():
    """A port that is free for TCP and for UDP: the settings do not say which of them a contact uses."""
    for _ in range(100):
        with socket.socket() as tcp, socket.socket(type=socket.SOCK_DGRAM) as udp:
            tcp.bind(('127.0.0.1', 0))
            try:
                udp.bind(tcp.getsockname())
            except OSError:
                continue  # taken for UDP
            return tcp.getsockname()[1]
    pytest.fail('Found no port that is free for TCP and for UDP')


class _LocalSettings(dict):
    """The settings the server ships with, each place where a contact listens moved to this machine and a free port, and each
    folder a contact names to one folder in the test's own temporary folder (contacts take folders relative to where the
    server runs). Read from the file, so tests that ran before and changed the settings do not matter.

    `places` are the settings that say where to listen, `read` the settings somebody asked for."""

    def __init__(self):
        with open(SHIPPED_SETTINGS) as f:
            super().__init__(yaml.safe_load(f))
        self.places, self.read = set(), set()
        for name, value in [item for item in self.items() if item[0].startswith('app.contact.')]:
            if isinstance(value, str) and HOST_PORT.match(value):
                self[name] = '127.0.0.1:%d' % _free_port()
            elif name.endswith('.host'):
                self[name] = '127.0.0.1'
            elif name.endswith('.port'):
                self[name] = _free_port()
            elif name.endswith('.dir'):
                self[name] = 'contact_files'
                continue
            else:
                continue
            self.places.add(name)

    def get(self, name, default=None):
        self.read.add(name)
        return super().get(name, default)


class _WatchedProtocol(asyncio.Protocol):
    """Notes each connection the contact is given in `taken`, and gives it to the contact's own protocol only when `go` is
    set, with all that happened to it meanwhile, in order. The event loop takes a connection a few turns before the
    contact's code first runs for it; a stop can come in between."""

    def __init__(self, protocol, go, taken):
        self._protocol, self._go, self._taken = protocol, go, taken
        self._transport = None
        self._waiting = []

    def connection_made(self, transport):
        self._transport = transport
        self._taken.append(transport)
        if self._go.is_set():
            self._waiting = None
            self._protocol.connection_made(transport)
            return
        self._waiting.append(('connection_made', (transport,)))
        asyncio.ensure_future(self._pass_on())

    def data_received(self, data):
        self._call('data_received', data)

    def eof_received(self):
        if self._waiting is None:
            return self._protocol.eof_received()
        self._waiting.append(('eof_received', ()))
        return True  # the contact's protocol decides when it gets the connection

    def connection_lost(self, exc):
        self._call('connection_lost', exc)

    def pause_writing(self):
        self._call('pause_writing')

    def resume_writing(self):
        self._call('resume_writing')

    def _call(self, name, *args):
        if self._waiting is None:
            getattr(self._protocol, name)(*args)
        else:
            self._waiting.append((name, args))

    async def _pass_on(self):
        await self._go.wait()
        waiting, self._waiting = self._waiting, None
        for name, args in waiting:
            result = getattr(self._protocol, name)(*args)
            if name == 'eof_received' and not result:  # as the transport does with the answer of eof_received
                self._transport.close()


class TestEveryContactStops:
    """Whatever its clients do, and whenever they connect, a contact stops in a few seconds the way the server stops it
    (contact_svc, then the cancelling of what is left), and nothing of it stays open or running."""

    def test_contacts_are_found(self):
        assert len(CONTACTS) >= 9, 'found only %s' % CONTACTS
        assert len(TUNNELS) >= 1, 'found only %s' % TUNNELS
        assert len(_LocalSettings().places) >= 7, 'found only %s' % _LocalSettings().places

    @pytest.mark.parametrize('name, client', CASES)
    async def test_contact_stops(self, init_base_world, app_svc, contact_svc, data_svc, file_svc, tmp_path, monkeypatch,
                                 name, client):
        servers, endpoints, taken, writers = [], [], [], []
        go = asyncio.Event()
        if not client.startswith('late'):
            go.set()
        create_server = asyncio.base_events.BaseEventLoop.create_server
        create_datagram_endpoint = asyncio.base_events.BaseEventLoop.create_datagram_endpoint

        async def recording_create_server(loop, protocol_factory, *args, **kwargs):
            server = await create_server(loop, lambda: _WatchedProtocol(protocol_factory(), go, taken), *args, **kwargs)
            servers.append(server)
            return server

        async def recording_create_datagram_endpoint(loop, *args, **kwargs):
            transport, protocol = await create_datagram_endpoint(loop, *args, **kwargs)
            endpoints.append(transport)
            return transport, protocol

        settings = _LocalSettings()
        before = asyncio.all_tasks()
        monkeypatch.chdir(tmp_path)
        with mock.patch.dict(BaseWorld._app_configuration, {'main': settings}), \
                mock.patch.object(app_svc, '_application', web.Application()), \
                mock.patch.object(asyncio.base_events.BaseEventLoop, 'create_server', recording_create_server), \
                mock.patch.object(asyncio.base_events.BaseEventLoop, 'create_datagram_endpoint',
                                  recording_create_datagram_endpoint):
            if name in TUNNELS:
                module = importlib.import_module('app.contacts.tunnels.%s' % name)
                await contact_svc.register_tunnel(module.Tunnel(app_svc.get_services()))
            else:
                module = importlib.import_module('app.contacts.%s' % name)
                await contact_svc.register_contact(module.Contact(app_svc.get_services()))
            started = asyncio.all_tasks() - before
            await asyncio.sleep(0.1)
            for _ in range(500):  # not every contact listens; one that reads where to listen does
                if not settings.read & settings.places or (servers or endpoints) and all(s.is_serving() for s in servers):
                    break
                await asyncio.sleep(0.01)
            await asyncio.sleep(0.1)
            failed = [t.exception() for t in started if t.done() and not t.cancelled() and t.exception()]
            if failed or settings.read & settings.places and not servers and not endpoints:
                pytest.fail('%s did not start, or opened nothing to listen on: %s' % (name, failed))
            try:
                if client != 'none':
                    for server in servers:
                        for sock in server.sockets:
                            _, writer = await asyncio.open_connection(*sock.getsockname()[:2])
                            writers.append(writer)
                    for endpoint in endpoints:
                        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
                            udp.sendto(b'\x00', endpoint.get_extra_info('sockname')[:2])
                for _ in range(500):
                    if len(taken) == len(writers):
                        break
                    await asyncio.sleep(0.01)
                if client.endswith('left'):
                    for writer in writers:
                        writer.close()
                    await asyncio.sleep(0.1)

                loop = asyncio.get_running_loop()
                began = loop.time()
                stopping = asyncio.ensure_future(contact_svc.deregister_contacts())
                await asyncio.sleep(0.1)
                go.set()
                await asyncio.wait({stopping}, timeout=10)
                took = loop.time() - began

                left = {t for t in asyncio.all_tasks() - before if t is not asyncio.current_task() and not t.done()}
                for task in left:
                    task.cancel()
                _, still_running = await asyncio.wait(left, timeout=STOP_LIMIT) if left else (set(), set())
                still_serving = [s for s in servers if s.is_serving()]
                still_open = [t for t in endpoints if not t.is_closing()]
                still_connected = [t for t in taken if not t.is_closing()]
            finally:
                go.set()
                for listener in servers + endpoints:
                    listener.close()
                for transport in taken:
                    transport.abort()
                for writer in writers:
                    writer.transport.abort()
                for task in asyncio.all_tasks() - before - {asyncio.current_task()}:
                    task.cancel()
                await asyncio.sleep(0.1)

        problems = []
        if took >= STOP_LIMIT:
            problems.append('took %.1f seconds to stop' % took)
        if still_running:
            problems.append('left running what ignores being cancelled: %s' % still_running)
        if still_serving or still_open:
            problems.append('still listens after the stop')
        if still_connected:
            problems.append('still holds %d of %d connections' % (len(still_connected), len(taken)))
        assert not problems, '%s: %s' % (name, '; '.join(problems))
