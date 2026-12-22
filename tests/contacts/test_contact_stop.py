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

from app.utility.base_world import BaseWorld

CONTACT_DIR = os.path.join(os.path.dirname(__file__), '..', '..', 'app', 'contacts')
SHIPPED_SETTINGS = os.path.join(os.path.dirname(__file__), '..', '..', 'conf', 'default.yml')
STOP_LIMIT = 2  # seconds; contact_svc gives all contacts 5 together, which is only the last resort
HOST_PORT = re.compile(r'^[\w.\-]+:\d+$')
CLIENTS = ['none', 'silent', 'left', 'late-silent', 'late-left']


def _contacts_that_stop():
    """The contact modules the server loads (every app/contacts/*.py, as app_svc does) whose contact has a stop step."""
    names = sorted(os.path.basename(path)[:-3] for path in glob.glob(os.path.join(CONTACT_DIR, '*.py')))
    modules = [importlib.import_module('app.contacts.%s' % name) for name in names]
    return [m.__name__.rsplit('.', 1)[1] for m in modules if hasattr(getattr(m, 'Contact', None), 'stop')]


STOPPING = _contacts_that_stop()
KNOWN = {  # found by this test and not changed yet; strict, so each fails once it is no longer needed
    ('contact_ftp', 'late-silent'): pytest.mark.xfail(
        sys.version_info >= (3, 12), strict=True,
        reason='aioftp closes only the connections it already serves; from Python 3.12 its stop then waits for one that '
               'arrived during the stop and stays silent, until contact_svc gives up after 5 seconds'),
}
CASES = [pytest.param(name, client, marks=KNOWN.get((name, client), ()), id='%s-%s' % (name, client))
         for name in STOPPING for client in CLIENTS]


def _free_port():
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


def _local_settings():
    """The contact settings the server ships with, each place where a contact listens moved to this machine and a free port,
    and each folder it names to one folder in the test's own temporary folder (contacts take folders relative to where the
    server runs). Read from the file, so tests that ran before and changed the settings do not matter."""
    with open(SHIPPED_SETTINGS) as f:
        shipped = yaml.safe_load(f)
    changed = {name: value for name, value in shipped.items() if name.startswith('app.contact.')}
    for name, value in list(changed.items()):
        if isinstance(value, str) and HOST_PORT.match(value):
            changed[name] = '127.0.0.1:%d' % _free_port()
        elif name.endswith('.host'):
            changed[name] = '127.0.0.1'
        elif name.endswith('.port'):
            changed[name] = _free_port()
        elif name.endswith('.dir'):
            changed[name] = 'contact_files'
    return changed


class _LateProtocol(asyncio.Protocol):
    """Gives a connection to the contact's own protocol only when `go` is set, with all that happened to it meanwhile,
    in order. The event loop takes a connection a few turns before the contact's code first runs for it; a stop can
    come in between."""

    def __init__(self, protocol, go, taken):
        self._protocol, self._go, self._taken = protocol, go, taken
        self._transport = None
        self._waiting = []

    def connection_made(self, transport):
        self._transport = transport
        self._taken.append(transport)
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
        assert len(STOPPING) >= 4, 'found only %s' % STOPPING

    @pytest.mark.parametrize('name, client', CASES)
    async def test_contact_stops(self, init_base_world, app_svc, contact_svc, data_svc, file_svc, tmp_path, monkeypatch,
                                 name, client):
        servers, endpoints, taken, writers = [], [], [], []
        go = asyncio.Event()
        create_server = asyncio.base_events.BaseEventLoop.create_server
        create_datagram_endpoint = asyncio.base_events.BaseEventLoop.create_datagram_endpoint

        async def recording_create_server(loop, protocol_factory, *args, **kwargs):
            if client.startswith('late'):
                def factory():
                    return _LateProtocol(protocol_factory(), go, taken)
            else:
                factory = protocol_factory
            server = await create_server(loop, factory, *args, **kwargs)
            servers.append(server)
            return server

        async def recording_create_datagram_endpoint(loop, *args, **kwargs):
            transport, protocol = await create_datagram_endpoint(loop, *args, **kwargs)
            endpoints.append(transport)
            return transport, protocol

        main = dict(BaseWorld._app_configuration.get('main', {}), **_local_settings())
        before = asyncio.all_tasks()
        monkeypatch.chdir(tmp_path)
        with mock.patch.dict(BaseWorld._app_configuration, {'main': main}), \
                mock.patch.object(asyncio.base_events.BaseEventLoop, 'create_server', recording_create_server), \
                mock.patch.object(asyncio.base_events.BaseEventLoop, 'create_datagram_endpoint',
                                  recording_create_datagram_endpoint):
            module = importlib.import_module('app.contacts.%s' % name)
            await contact_svc.register_contact(module.Contact(app_svc.get_services()))
            for _ in range(500):
                if (servers or endpoints) and all(s.is_serving() for s in servers):
                    break
                await asyncio.sleep(0.01)
            await asyncio.sleep(0.1)
            assert servers or endpoints, 'the %s contact opened nothing to listen on' % name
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
                    if not client.startswith('late') or len(taken) == len(writers):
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
            finally:
                go.set()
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
            problems.append('still listens after it stopped')
        assert not problems, 'the %s contact %s' % (name, '; '.join(problems))
