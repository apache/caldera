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
import copy
import json
import logging
import socket

import pytest
import websockets

from app.contacts.contact_websocket import Contact
from app.service.contact_svc import ContactService
from app.service.event_svc import EventService
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld

TIMEOUT = 30  # seconds to wait for something that is expected to happen

# requests that are not events of this server
OTHER_REQUESTS = [
    pytest.param('', {}, id='plain'),
    pytest.param('/more', {}, id='longer path'),
    pytest.param('?key=1', {}, id='query'),
    pytest.param('', {'Authorization': ''}, id='empty header'),
    pytest.param('', {'Authorization': 'Bearer 1'}, id='own header'),
    pytest.param('', {'Authorization': 'Bearer é'}, id='header with other characters'),
    pytest.param('', [('Authorization', 'Bearer 1'), ('Authorization', 'Bearer 2')], id='repeated header'),
]


class _Observer:
    """An event callback that keeps the path and content of what it gets."""

    def __init__(self):
        self.seen = []
        self.called = asyncio.Event()

    async def __call__(self, connection, path, services):
        self.seen.append((path, json.loads(await connection.recv())))
        self.called.set()

    async def wait(self):
        await asyncio.wait_for(self.called.wait(), TIMEOUT)
        return self.seen


class _EchoHandle:
    """A handle as a plugin adds it to the contact: it answers every message on its own path."""

    tag = 'echo'

    @staticmethod
    async def permits(request):
        return True

    @staticmethod
    async def run(connection, path, services):
        await connection.send('%s %s' % (path, await connection.recv()))


def _free_port():
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


async def _send(url, message='{}', headers=None):
    """Send a message and wait until the server has closed the connection."""
    async with websockets.connect(url, additional_headers=headers, proxy=None) as connection:
        await connection.send(message)
        await asyncio.wait_for(connection.wait_closed(), TIMEOUT)


@pytest.fixture
async def start_events(monkeypatch):
    """Function that starts a websocket contact on the given host -> (event service, address of the contact)."""
    monkeypatch.setattr(BaseWorld, '_app_configuration', copy.deepcopy(BaseWorld._app_configuration))
    monkeypatch.setattr(BaseService, '_services', dict(BaseService._services))
    started = []

    async def start(host='127.0.0.1'):
        port = _free_port()
        BaseWorld.apply_config('main', {'app.contact.websocket': '%s:%s' % (host, port)})
        contact_svc = ContactService()
        contact = Contact(contact_svc.get_services())
        contact_svc.contacts.append(contact)
        started.append((contact, asyncio.create_task(contact.start())))
        for _ in range(TIMEOUT * 10):
            try:
                _, writer = await asyncio.open_connection(host, port)
                writer.close()
                break
            except OSError:
                await asyncio.sleep(0.1)
        return EventService(), 'ws://127.0.0.1:%s' % port

    yield start
    for contact, task in started:
        await contact.stop()
        await task


class TestEventService:

    @pytest.mark.parametrize('host', ['127.0.0.1', '0.0.0.0', 'localhost'])
    async def test_observer_gets_the_events_of_this_server(self, start_events, host):
        event_svc, _ = await start_events(host)
        observer = _Observer()
        await event_svc.observe_event(observer, exchange='link', queue='completed')

        await event_svc.fire_event(exchange='link', queue='completed', timestamp=False, pid=1)

        assert await observer.wait() == [('/link/completed', dict(pid=1, metadata={}))]

    @pytest.mark.parametrize('suffix, headers', OTHER_REQUESTS)
    async def test_observer_gets_only_the_events_of_fire_event(self, start_events, suffix, headers):
        event_svc, address = await start_events()
        observer = _Observer()
        await event_svc.observe_event(observer, exchange='link', queue='completed')

        try:
            await _send(address + '/link/completed' + suffix, headers=headers)
        except websockets.exceptions.ConnectionClosed:
            pass  # the server may close the connection before the message is sent

        assert observer.seen == []

    async def test_observer_does_not_get_the_events_of_another_server(self, start_events):
        event_svc, _ = await start_events()
        observer = _Observer()
        await event_svc.observe_event(observer)

        await EventService().fire_event(source='another server')
        await event_svc.fire_event(source='this server')

        assert [event['source'] for _, event in await observer.wait()] == ['this server']

    async def test_handle_of_a_plugin_answers_on_its_own_path(self, start_events):
        event_svc, address = await start_events()
        await event_svc.observe_event(_Observer(), exchange='link', queue='completed')
        (await event_svc.contact_svc.get_contact('websocket')).handler.handles.append(_EchoHandle())

        async with websockets.connect(address + '/echo/1', proxy=None) as connection:
            await connection.send('hello')

            assert await asyncio.wait_for(connection.recv(), TIMEOUT) == '/echo/1 hello'

    async def test_headers_of_events_are_not_logged(self, start_events, caplog):
        caplog.set_level(logging.DEBUG)
        event_svc, _ = await start_events()
        observer = _Observer()
        await event_svc.observe_event(observer)

        await event_svc.fire_event()

        assert len(await observer.wait()) == 1
        assert 'Authorization' not in caplog.text

    async def test_an_event_before_the_contacts_are_registered(self, monkeypatch):
        """Nobody can listen at the port yet, so it goes only to the listeners in this process."""
        monkeypatch.setattr(BaseWorld, '_app_configuration', copy.deepcopy(BaseWorld._app_configuration))
        monkeypatch.setattr(BaseService, '_services', dict(BaseService._services))
        BaseWorld.apply_config('main', {'app.contact.websocket': '127.0.0.1:%s' % _free_port()})
        ContactService()
        event_svc, seen = EventService(), []
        await event_svc.register_global_event_listener(lambda event, **kwargs: seen.append(event))

        await event_svc.fire_event(exchange='link', queue='completed')
        await asyncio.sleep(0)

        assert seen == ['link/completed']

    async def test_events_do_not_pass_through_a_proxy(self, start_events, monkeypatch):
        received = []

        async def proxy(reader, writer):
            received.append(await reader.readline())
            writer.close()

        monkeypatch.delenv('no_proxy', raising=False)
        monkeypatch.delenv('NO_PROXY', raising=False)
        event_svc, _ = await start_events()
        observer = _Observer()
        await event_svc.observe_event(observer)
        async with await asyncio.start_server(proxy, '127.0.0.1', 0) as server:
            monkeypatch.setenv('http_proxy', 'http://127.0.0.1:%s' % server.sockets[0].getsockname()[1])
            try:
                await event_svc.fire_event()
            except websockets.exceptions.InvalidProxyMessage:
                pass

        assert received == []
        assert len(await observer.wait()) == 1
