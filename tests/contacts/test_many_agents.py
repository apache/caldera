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

"""Every contact and tunnel of the server serves many agents that arrive at the same moment."""

import asyncio
import importlib
import json
import os
import socket
from base64 import b64decode, b64encode
from unittest import mock

import aioftp
import aiohttp
import aiohttp_jinja2
import asyncssh
import dns.asyncquery
import dns.message
import jinja2
import pytest
import websockets

from aiohttp import web

from app.utility.base_world import BaseWorld
from tests.contacts.contact_settings import AGENTS_AT_ONCE, CONTACTS, TUNNELS, LocalSettings, free_port

ANSWER_LIMIT = 60  # seconds for all agents together; an agent without an answer waits until then
START_LIMIT = 5  # seconds for a contact to listen
AGENT_SETTINGS = os.path.join(os.path.dirname(__file__), '..', '..', 'conf', 'agents.yml')
ANSWER = 'answer to %s'


def _beacon(paw):
    return dict(paw=paw, platform='linux', executors='sh', host='host', username='user', group='red')


def _web_beacon(paw):
    return b64encode(json.dumps(dict(_beacon(paw), executors=['sh'])).encode())


def _place(settings, name):
    host, port = settings[name].split(':')
    return host, int(port)


async def _over_http(settings, paw):
    async with aiohttp.request('POST', 'http://127.0.0.1:%d/beacon' % settings['port'], data=_web_beacon(paw)) as answer:
        return json.loads(b64decode(await answer.read()))['paw']


async def _over_html(settings, paw):
    url = 'http://127.0.0.1:%d%s' % (settings['port'], settings['app.contact.html'])
    async with aiohttp.request('POST', url, data=_web_beacon(paw)) as answer:
        return json.loads(b64decode(await answer.read()))['paw']


async def _over_tcp(settings, paw):
    reader, writer = await asyncio.open_connection(*_place(settings, 'app.contact.tcp'))
    try:
        writer.write(json.dumps(_beacon(paw)).encode() + b'\n')
        answer = (await reader.readline()).decode().strip()
        writer.write(json.dumps(dict(status=0, pwd='/', response='')).encode())
        await writer.drain()
        return answer
    finally:
        writer.close()


class _FirstDatagram(asyncio.DatagramProtocol):
    def __init__(self):
        self.data = asyncio.get_running_loop().create_future()

    def datagram_received(self, data, addr):
        if not self.data.done():
            self.data.set_result(data)


async def _over_udp(settings, paw):
    loop = asyncio.get_running_loop()
    transport, answer = await loop.create_datagram_endpoint(_FirstDatagram, local_addr=('127.0.0.1', 0))
    try:
        callback = transport.get_extra_info('sockname')[1]
        transport.sendto(json.dumps(dict(_beacon(paw), tag='beacon', callback=callback)).encode(),
                         _place(settings, 'app.contact.udp'))
        return paw if await answer.data == b'roger' else None
    finally:
        transport.close()


async def _over_dns(settings, paw):
    """Sends the beacon in one question, so with no more in it than its name can hold; the answer to a whole beacon is an
    address with an odd number at its end, the answer to a part of one an even number."""
    host, port = _place(settings, 'app.contact.dns.socket')
    data = json.dumps(dict(paw=paw)).encode().hex()
    query = dns.message.make_query('%s.be.0.1.%s.%s' % (paw, data, settings['app.contact.dns.domain']), 'A')
    answer = await dns.asyncquery.udp(query, host, port=port)
    return paw if int(answer.answer[0][0].address.split('.')[-1]) % 2 else None


async def _over_ftp(settings, paw):
    folder = '/%s/%s' % (settings['app.contact.ftp.server.dir'], paw)
    async with aioftp.Client.context('127.0.0.1', settings['app.contact.ftp.port'], settings['app.contact.ftp.user'],
                                     settings['app.contact.ftp.pword']) as client:
        await client.make_directory(folder)
        async with client.upload_stream(folder + '/Alive.txt') as stream:
            await stream.write(json.dumps(dict(_beacon(paw), executors=['sh'])).encode())
        async with client.download_stream(folder + '/Response.txt') as stream:
            return json.loads(await stream.read())['paw']


async def _over_websocket(settings, paw):
    async with websockets.connect('ws://%s/%s' % (settings['app.contact.websocket'], paw), proxy=None) as connection:
        return (await connection.recv()).removeprefix(ANSWER % '')


async def _through_ssh_tunnel(settings, paw):
    """Asks the web server behind the tunnel, as an agent does."""
    host, port = _place(settings, 'app.contact.tunnel.ssh.socket')
    async with asyncssh.connect(host, port=port, username=settings['app.contact.tunnel.ssh.user_name'],
                                password=settings['app.contact.tunnel.ssh.user_password'], known_hosts=None, config=None,
                                client_keys=None, agent_path=None) as connection:
        reader, writer = await connection.open_connection('localhost', settings['port'])
        writer.write(('GET /%s HTTP/1.0\r\n\r\n' % paw).encode())
        return (await reader.read()).decode().rpartition('\r\n\r\n')[2].removeprefix(ANSWER % '')


# How an agent talks to each contact and tunnel, which the server's code cannot tell: takes the settings and a paw -> the
# paw as the server answers it.
AGENTS = {'contact_dns': _over_dns, 'contact_ftp': _over_ftp, 'contact_html': _over_html, 'contact_http': _over_http,
          'contact_tcp': _over_tcp, 'contact_udp': _over_udp, 'contact_websocket': _over_websocket,
          'tunnel_ssh': _through_ssh_tunnel}


class _WebsocketHandle:
    """What a plugin gives the websocket contact, which answers nobody by itself."""
    tag = ''

    @staticmethod
    async def permits(request):
        return True

    @staticmethod
    async def run(connection, path, services):
        await connection.send(ANSWER % path[1:])


class TestManyAgentsAtTheSameMoment:
    def test_every_way_to_talk_belongs_to_a_contact_or_tunnel(self):
        assert set(AGENTS) <= set(CONTACTS + TUNNELS)

    @pytest.mark.parametrize('name', CONTACTS + TUNNELS)
    async def test_every_agent_is_answered(self, init_base_world, app_svc, contact_svc, data_svc, file_svc, event_svc,
                                           tmp_path, monkeypatch, name):
        """A contact that opens neither a port nor a page asks an outside service for its agents: none come to it here."""
        settings = LocalSettings()
        settings.update(host='127.0.0.1', port=free_port())
        opened = []
        for opener in ('create_server', 'create_datagram_endpoint'):
            self._note_what_opens(monkeypatch, opener, opened)
        listening = self._note_what_listens(monkeypatch)
        site = web.Application()
        site.router.add_get('/{paw}', self._answer)
        aiohttp_jinja2.setup(site, loader=jinja2.DictLoader({'weather.html': '{{ instructions }}'}))
        pages = len(site.router.routes())
        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr(app_svc, '_application', site)
        monkeypatch.setattr(event_svc, 'fire_event', mock.AsyncMock())
        agent_settings = BaseWorld.strip_yml(AGENT_SETTINGS)[0]
        with mock.patch.dict(BaseWorld._app_configuration, {'main': settings, 'agents': agent_settings}):
            before = asyncio.all_tasks()
            contact = await self._start(name, app_svc.get_services(), contact_svc)
            starting = asyncio.all_tasks() - before
            for _ in range(START_LIMIT * 100):
                if opened or all(task.done() for task in starting):
                    break
                await asyncio.sleep(0.01)
            failed = [task.exception() for task in starting if task.done() and not task.cancelled() and task.exception()]
            assert not failed, '%s did not start: %s' % (name, failed)
            if not listening and len(site.router.routes()) == pages:
                assert not settings.read & settings.places, '%s did not start' % name
                assert name not in AGENTS, '%s opened nothing' % name
                return
            assert name in AGENTS, 'add to AGENTS how an agent talks to %s' % name
            if name == 'contact_websocket':
                contact.handler.handles.append(_WebsocketHandle)
            runner = web.AppRunner(site)
            await runner.setup()
            try:
                await web.TCPSite(runner, settings['host'], settings['port']).start()
                paws = ['agent%d' % number for number in range(AGENTS_AT_ONCE)]
                agents = [asyncio.wait_for(AGENTS[name](settings, paw), ANSWER_LIMIT) for paw in paws]
                answers = await asyncio.gather(*agents, return_exceptions=True)
            finally:
                await runner.cleanup()
                for listener in opened:
                    listener.close()
                for task in asyncio.all_tasks() - before - {asyncio.current_task()}:
                    task.cancel()
                await asyncio.sleep(0)
        wrong = {paw: repr(answer) for paw, answer in zip(paws, answers) if answer != paw}
        assert not wrong, '%s did not serve %d of %d agents: %s' % (name, len(wrong), len(paws), wrong)

    @staticmethod
    async def _answer(request):
        return web.Response(text=ANSWER % request.match_info['paw'])

    @staticmethod
    async def _start(name, services, contact_svc):
        if name in TUNNELS:
            tunnel = importlib.import_module('app.contacts.tunnels.%s' % name).Tunnel(services)
            await contact_svc.register_tunnel(tunnel)
            return tunnel
        contact = importlib.import_module('app.contacts.%s' % name).Contact(services)
        await contact_svc.register_contact(contact)
        return contact

    @staticmethod
    def _note_what_listens(monkeypatch):
        """Returns a list that gets each socket on which somebody can reach this process, also one of a thread."""
        noted = []

        def note(method, is_open):
            original = getattr(socket.socket, method)

            def noting(self, *args):
                original(self, *args)
                if is_open(self):
                    noted.append(self)
            monkeypatch.setattr(socket.socket, method, noting)
        note('listen', lambda _: True)
        note('bind', lambda own: own.type == socket.SOCK_DGRAM)
        return noted

    @staticmethod
    def _note_what_opens(monkeypatch, opener, opened):
        """Adds to `opened` each server or endpoint that the event loop opens."""
        original = getattr(asyncio.base_events.BaseEventLoop, opener)

        async def noting(loop, *args, **kwargs):
            result = await original(loop, *args, **kwargs)
            opened.append(result[0] if isinstance(result, tuple) else result)
            return result

        monkeypatch.setattr(asyncio.base_events.BaseEventLoop, opener, noting)
