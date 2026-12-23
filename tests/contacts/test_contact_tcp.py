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
import json
import logging
import secrets
import socket
from unittest import mock
import pytest


from app.service.contact_svc import ContactService
from app.utility.base_world import BaseWorld
from app.contacts.contact_tcp import TcpSessionHandler
from app.contacts.contact_tcp import Contact
from app.contacts.utility.c_tcp_session import TCPSession
from app.objects.secondclass.c_instruction import Instruction

logger = logging.getLogger(__name__)

READ_SIZE = 4096  # the most bytes one read of an agent's reply asks for
REPLY_SIZES = [0, 1, READ_SIZE - 1, READ_SIZE, READ_SIZE + 1, 2 * READ_SIZE - 1, 2 * READ_SIZE, 2 * READ_SIZE + 1,
               50 * READ_SIZE + 7]


@pytest.fixture
def tcp_c2(init_base_world, app_svc, contact_svc, data_svc, fire_event_mock, obfuscator):
    services = app_svc.get_services()
    tcp_contact_svc = Contact(services=services)
    return tcp_contact_svc


class _MockReader:
    async def read(self, n=-1):
        return b'MockContent'

    async def readline(self):
        return b'\n'


class _MockWriter:
    def __init__(self):
        self.written = []

    def write(self, data):
        self.written.append(data)


class _PieceReader:
    """Gives out the pieces in order, one for each read; an exception among them is raised. Counts the reads."""

    def __init__(self, *pieces):
        self.pieces = list(pieces)
        self.reads = 0

    async def read(self, n=-1):
        self.reads += 1
        piece = self.pieces.pop(0)
        if isinstance(piece, Exception):
            raise piece
        assert len(piece) <= n
        return piece


def _session(reader):
    return TCPSession(id=123456, paw='testpaw', reader=reader, writer=_MockWriter())


def _stream(data, closed=False):
    """A socket stream that holds data the agent has sent; closed when the agent has hung up after it."""
    reader = asyncio.StreamReader()
    reader.feed_data(data)
    if closed:
        reader.feed_eof()
    return reader


class TestTcpSessionHandler:

    def test_refresh_with_socket_errors(self, event_loop):
        handler = TcpSessionHandler(services=None, log=logger)

        session_with_socket_error = mock.Mock()
        session_with_socket_error.write_bytes.side_effect = socket.error()

        handler.sessions = [
            session_with_socket_error,
            session_with_socket_error,
            mock.Mock()
        ]

        event_loop.run_until_complete(handler.refresh())
        assert len(handler.sessions) == 1
        assert all(x is not session_with_socket_error for x in handler.sessions)

    def test_refresh_without_socket_errors(self, event_loop):
        handler = TcpSessionHandler(services=None, log=logger)
        handler.sessions = [
            mock.Mock(),
            mock.Mock(),
            mock.Mock()
        ]

        event_loop.run_until_complete(handler.refresh())
        assert len(handler.sessions) == 3

    async def test_attempt_connection(self, tcp_c2):
        MockSession = TCPSession(id=123456, paw='testpaw', reader=_MockReader(), writer=_MockWriter())
        assert "MockContent" == await tcp_c2.tcp_handler._attempt_connection(MockSession, timeout=1)

    async def test_accept(self, tcp_c2):
        dummy_profile = {
            'architecture': 'amd64',
            'exe_name': 'splunkd',
            'executors': 'sh',
            'host': 'Caldera',
            'location': './splunkd',
            'pid': 10057,
            'platform': 'linux',
            'ppid': 9752,
            'server': '0.0.0.0:7010',
            'username': 'caldera'
        }
        with mock.patch.object(TcpSessionHandler, '_handshake', return_value=(dummy_profile)):
            await tcp_c2.tcp_handler.accept(reader=_MockReader(), writer=_MockWriter())
        assert len(tcp_c2.tcp_handler.sessions) == 1

    async def test_session_numbers_come_from_the_secrets_module(self, tcp_c2):
        profile = dict(executors='sh', platform='linux', host='Caldera')
        with mock.patch.object(TcpSessionHandler, '_handshake', side_effect=lambda reader: dict(profile)), \
                mock.patch.object(ContactService, 'handle_heartbeat', return_value=(mock.Mock(paw='testpaw'), [])), \
                mock.patch.object(secrets, 'randbelow', wraps=secrets.randbelow) as randbelow:
            for _ in range(50):
                await tcp_c2.tcp_handler.accept(reader=_MockReader(), writer=_MockWriter())

        numbers = [session.id for session in tcp_c2.tcp_handler.sessions]
        assert randbelow.mock_calls == [mock.call(2 ** 53)] * 50
        assert len(set(numbers)) == 50
        # a web page keeps numbers as 64-bit floats, so a number must survive that and come back as the same text
        assert [str(int(float(number))) for number in numbers] == [str(number) for number in numbers]

    @pytest.mark.parametrize('number', [0, 123456, 2 ** 53 - 1])
    async def test_send_finds_a_session_by_its_number_as_text(self, tcp_c2, number):
        answer = dict(status=0, pwd='/tmp', response='done', agent_reported_time='')
        tcp_c2.tcp_handler.sessions += [
            TCPSession(id=other, paw='other', reader=_PieceReader(), writer=_MockWriter())
            for other in (number + 1, number + 2)]
        tcp_c2.tcp_handler.sessions.append(TCPSession(id=number, paw='testpaw', writer=_MockWriter(),
                                                      reader=_stream(json.dumps(answer).encode())))

        assert await tcp_c2.tcp_handler.send(str(number), 'whoami') == (0, '/tmp', 'done', '')

    @pytest.mark.parametrize('confirms', [True, False], ids=['confirms', 'leaves'])
    async def test_agent_is_listed_once_it_has_confirmed_its_name(self, tcp_c2, confirms):
        reader, writer = asyncio.StreamReader(), _MockWriter()
        reader.feed_data(json.dumps(dict(executors='sh', platform='linux', host='Caldera')).encode() + b'\n')
        with mock.patch.object(ContactService, 'handle_heartbeat', return_value=(mock.Mock(paw='testpaw'), [])):
            accepting = asyncio.ensure_future(tcp_c2.tcp_handler.accept(reader, writer))
            await asyncio.sleep(0.2)
            assert writer.written == [b'testpaw\n']
            assert tcp_c2.tcp_handler.sessions == []

            if confirms:
                reader.feed_data(b'\n')
            else:
                reader.feed_eof()
            await accepting

        assert [session.paw for session in tcp_c2.tcp_handler.sessions] == (['testpaw'] if confirms else [])
        assert writer.written == [b'testpaw\n']

    async def test_command_is_sent_in_one_piece(self, tcp_c2):
        session = _session(_stream(b'{"status": 0}', closed=True))
        tcp_c2.tcp_handler.sessions.append(session)

        await tcp_c2.tcp_handler.send(session.id, 'whoami')

        assert session._writer.written == [b'whoami\n']

    async def test_accept_err(self, tcp_c2):
        with mock.patch.object(TcpSessionHandler, '_handshake', side_effect=Exception('mock exception')):
            writer = mock.Mock()
            await tcp_c2.tcp_handler.accept(reader=_MockReader(), writer=writer)
            assert len(tcp_c2.tcp_handler.sessions) == 0
            assert writer.transport.abort.called

    @pytest.mark.parametrize('profile', [{}, 5, 'text', dict(executors=5), dict(executors='sh', paw=5)], ids=str)
    async def test_client_without_a_usable_profile_is_disconnected(self, tcp_c2, caplog, profile):
        writer = mock.Mock()
        await tcp_c2.tcp_handler.accept(_stream(json.dumps(profile).encode() + b'\n'), writer)
        assert tcp_c2.tcp_handler.sessions == []
        assert writer.transport.abort.called
        assert 'Checking in a new client failed' in caplog.text

    async def test_send_no_session(self, tcp_c2):
        status, pwd, response, agent_time = await tcp_c2.tcp_handler.send(session_id=999999, cmd='whoami', timeout=1)
        assert status == 1
        assert 'Could not find session with ID 999999' == response
        assert pwd == '~$ '
        assert agent_time == ''

    async def test_send_with_session_err(self, tcp_c2):
        mock_session = TCPSession(id=123456, paw='testpaw', reader=_MockReader(), writer=_MockWriter())
        tcp_c2.tcp_handler.sessions.append(mock_session)
        with mock.patch.object(TcpSessionHandler, '_attempt_connection', side_effect=Exception('Test exception')):
            status, pwd, response, agent_time = await tcp_c2.tcp_handler.send(session_id=123456, cmd='whoami', timeout=1)
        assert status == 1
        assert 'Test exception' == response
        assert pwd == '~$ '
        assert agent_time == ''

    async def test_send_with_session_no_response(self, tcp_c2):
        mock_session = TCPSession(id=123456, paw='testpaw', reader=_MockReader(), writer=_MockWriter())
        tcp_c2.tcp_handler.sessions.append(mock_session)
        with mock.patch.object(TcpSessionHandler, '_attempt_connection', return_value=''):
            status, pwd, response, agent_time = await tcp_c2.tcp_handler.send(session_id=123456, cmd='whoami', timeout=1)
        assert status == 1
        assert 'Failed to read data from session 123456' == response
        assert pwd == '~$ '
        assert agent_time == ''

    @pytest.mark.parametrize('size', REPLY_SIZES)
    async def test_whole_reply_is_received(self, tcp_c2, size):
        text = ''.join(chr(ord('a') + i % 26) for i in range(size))
        # without an end mark in the protocol, only the hang-up ends a reply that fills its last read
        reader = _stream(text.encode(), closed=size % READ_SIZE == 0)

        assert await tcp_c2.tcp_handler._attempt_connection(_session(reader), timeout=1) == text

    @pytest.mark.parametrize('character', ['\u00e9', '\u20ac', '\U0001f30b'], ids=['2-byte', '3-byte', '4-byte'])
    async def test_character_split_between_two_reads_is_kept(self, tcp_c2, character):
        for offset in range(1, len(character.encode())):
            text = 'x' * (READ_SIZE - offset) + character + 'end'
            assert await tcp_c2.tcp_handler._attempt_connection(_session(_stream(text.encode())), timeout=1) == text

    async def test_short_piece_ends_the_reply(self, tcp_c2):
        reader = _PieceReader(b'a' * READ_SIZE, b'b' * READ_SIZE, b'short', b'next reply')

        reply = await tcp_c2.tcp_handler._attempt_connection(_session(reader), timeout=1)

        assert reply == 'a' * READ_SIZE + 'b' * READ_SIZE + 'short'
        assert reader.reads == 3

    @pytest.mark.parametrize('received', [0, 1, 3], ids=lambda n: f'after-{n}-pieces')
    @pytest.mark.parametrize('error', [ConnectionResetError('reset by peer'), BrokenPipeError('broken pipe'),
                                       asyncio.TimeoutError('too slow'), RuntimeError('unexpected')],
                             ids=lambda e: type(e).__name__)
    async def test_broken_connection_gives_an_error_reply(self, tcp_c2, error, received):
        reader = _PieceReader(*[b'a' * READ_SIZE] * received, error)

        reply = await tcp_c2.tcp_handler._attempt_connection(_session(reader), timeout=1)

        assert json.loads(reply) == dict(status=1, pwd='~$ ', response=str(error))

    async def test_cancelled_read_stays_cancelled(self, tcp_c2):
        waiting = asyncio.ensure_future(tcp_c2.tcp_handler._attempt_connection(_session(_stream(b'')), timeout=1))
        await asyncio.sleep(0)
        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting

    @pytest.mark.parametrize('size', REPLY_SIZES)
    async def test_send_returns_the_fields_of_the_agents_reply(self, tcp_c2, size):
        answer = dict(status=0, pwd='/tmp', response='r' * size, agent_reported_time='2026-01-01T00:00:00Z')
        tcp_c2.tcp_handler.sessions.append(_session(_stream(json.dumps(answer).encode(), closed=True)))

        assert await tcp_c2.tcp_handler.send(session_id=123456, cmd='whoami') == tuple(
            answer[field] for field in ('status', 'pwd', 'response', 'agent_reported_time'))

    @pytest.mark.parametrize('data', [b'', b'not json', b'{"status": 0', b'\xff\xfe'],
                             ids=['closed-socket', 'no-json', 'cut-off', 'no-utf-8'])
    async def test_send_reports_a_reply_it_cannot_read(self, tcp_c2, data):
        tcp_c2.tcp_handler.sessions.append(_session(_stream(data, closed=True)))

        status, pwd, response, agent_time = await tcp_c2.tcp_handler.send(session_id=123456, cmd='whoami')

        assert (status, pwd, agent_time) == (1, '~$ ', '')
        assert response


class TestContact:
    def test_tcp_contact(self, event_loop, tcp_c2):
        BaseWorld.set_config('main', 'app.contact.tcp', '127.0.0.1:57012')
        dummy_instruction = Instruction(
            id='123',
            sleep=5,
            command='whoami',
            executor='sh',
            timeout=60,
            payloads=[],
            uploads=[],
            deadman=False,
            delete_payload=True
        )
        tcp_c2.tcp_handler.sessions.append(TCPSession(
            id=1,
            paw='dummy_paw',
            reader=_MockReader(),
            writer=_MockWriter()
        ))
        event_loop.run_until_complete(tcp_c2.start())
        with mock.patch.object(ContactService, 'handle_heartbeat', return_value=('dummy_paw', [dummy_instruction])):
            event_loop.run_until_complete(tcp_c2.handle_sessions())
        assert len(tcp_c2.tcp_handler.sessions) == 1


class TestContactStop:
    """Stopping the contact ends every connection, whatever its client did: Python 3.12 waits for the open ones."""

    AGENT = json.dumps(dict(executors='sh', platform='linux', host='Caldera')).encode() + b'\n'
    CONFIRMED = b'\n'  # the agent has read its name

    @pytest.fixture
    async def started(self, init_base_world, tcp_c2):
        """The started contact on a free port, with the writers of the connections it accepts."""
        writers = []
        accept = tcp_c2.tcp_handler.accept

        async def recording_accept(reader, writer):
            writers.append(writer)
            await accept(reader, writer)

        with mock.patch.dict(BaseWorld._app_configuration['main'], {'app.contact.tcp': '127.0.0.1:0'}), \
                mock.patch.object(tcp_c2.tcp_handler, 'accept', recording_accept), \
                mock.patch.object(ContactService, 'handle_heartbeat', return_value=(mock.Mock(paw='testpaw'), [])):
            await tcp_c2.start()
            await self._until(lambda: tcp_c2.server)
            yield tcp_c2, writers
            for writer in writers:  # lets a contact that is still waiting for them end
                writer.transport.abort()
            await asyncio.wait({tcp_c2.server_task, tcp_c2.op_loop_task}, timeout=5)

    @staticmethod
    async def _until(condition):
        for _ in range(500):
            if condition():
                return
            await asyncio.sleep(0.01)
        raise AssertionError('the contact did not get ready')

    @pytest.mark.parametrize('sent, hangs_up, sessions', [
        ([AGENT, CONFIRMED], False, 1),
        ([AGENT, CONFIRMED], True, 1),
        ([], False, 0),
        ([], True, 0),
        ([b'GET / HTTP/1.0\r\n'], False, 0),
    ], ids=['agent', 'agent-that-left', 'silent-client', 'port-scan', 'other-protocol'])
    async def test_stop_ends_every_connection(self, started, sent, hangs_up, sessions):
        contact, writers = started
        reader, client = await asyncio.open_connection(*contact.server.sockets[0].getsockname())
        for data in sent:
            client.write(data)
            await client.drain()
        if hangs_up:
            client.close()
        await self._until(lambda: writers and len(contact.tcp_handler.sessions) == sessions)
        await asyncio.sleep(0.3)

        stop = asyncio.ensure_future(contact.stop())
        done, _ = await asyncio.wait({stop}, timeout=5)

        assert done, 'the contact still waits for a connection'
        stop.result()
        assert contact.server_task.done() and contact.op_loop_task.done()
        assert all(writer.transport.is_closing() for writer in writers)
        client.close()

    @pytest.mark.parametrize('hangs_up', [False, True], ids=['client-stays', 'client-left'])
    async def test_stop_ends_a_connection_whose_handler_runs_after_the_stop(self, init_base_world, tcp_c2, hangs_up):
        """asyncio takes a connection a few loop turns before it runs the contact's handler for it. Here a stop comes in
        between, as it can when a client connects at that moment."""
        arrived, stopped = asyncio.Event(), asyncio.Event()
        writers = []

        async def late_accept(reader, writer):
            writers.append(writer)
            arrived.set()
            await stopped.wait()
            await Contact.accept(tcp_c2, reader, writer)

        with mock.patch.dict(BaseWorld._app_configuration['main'], {'app.contact.tcp': '127.0.0.1:0'}), \
                mock.patch.object(tcp_c2, 'accept', late_accept):
            await tcp_c2.start()
            await self._until(lambda: tcp_c2.server)
            _, client = await asyncio.open_connection(*tcp_c2.server.sockets[0].getsockname())
            await asyncio.wait_for(arrived.wait(), timeout=5)
            if hangs_up:
                client.close()
            stop = asyncio.ensure_future(tcp_c2.stop())
            await asyncio.sleep(0.1)
            stopped.set()
            try:
                done, _ = await asyncio.wait({stop}, timeout=5)
                closed = [writer.transport.is_closing() for writer in writers]
            finally:
                for writer in writers:  # lets a contact that is still waiting for it end
                    writer.transport.abort()
                await asyncio.wait({stop}, timeout=5)
                client.close()

        assert done, 'the contact still waits for a connection'
        stop.result()
        assert tcp_c2.server_task.done() and tcp_c2.op_loop_task.done()
        assert closed == [True]

    async def test_stop_before_start(self, tcp_c2):
        await tcp_c2.stop()
