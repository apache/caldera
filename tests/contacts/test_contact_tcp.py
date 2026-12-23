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

PIECES = [1, 7, 1448, 4096, 65536, 10 ** 9]  # bytes that arrive at once
SIZES = [0, 1, 4095, 4096, 4097, 65535, 65536, 65537, 300007]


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

    def at_eof(self):
        return False


class _MockWriter:
    def __init__(self):
        self.written = []
        self.transport = mock.Mock()

    def write(self, data):
        self.written.append(data)

    def is_closing(self):
        return self.transport.abort.called


class _PieceReader(asyncio.StreamReader):
    """Gives out each message of the agent in pieces of this many bytes, one for each read. After the last one a read
    waits, or, when an error is given, fails with it."""

    def __init__(self, messages, size, error=None):
        super().__init__()
        self.pieces = [message[i:i + size] for message in messages for i in range(0, len(message), size)]
        self.error = error

    async def read(self, n=-1):
        if not self.pieces:
            if self.error:
                raise self.error
            await asyncio.Event().wait()
        assert n > 0
        piece = self.pieces.pop(0)
        if len(piece) > n:
            self.pieces.insert(0, piece[n:])
        return piece[:n]


def _answer(response, **fields):
    """An answer as the agent writes it"""
    answer = dict(agent_reported_time='2026-01-01T00:00:00Z', pwd='/tmp', response=response, status=0)
    return json.dumps({**answer, **fields}, separators=(',', ':'), ensure_ascii=False).encode()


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

        session_with_socket_error = mock.Mock(ended=False)
        session_with_socket_error.write_bytes.side_effect = socket.error()

        handler.sessions = [
            session_with_socket_error,
            session_with_socket_error,
            mock.Mock(ended=False)
        ]

        event_loop.run_until_complete(handler.refresh())
        assert len(handler.sessions) == 1
        assert all(x is not session_with_socket_error for x in handler.sessions)

    def test_refresh_without_socket_errors(self, event_loop):
        handler = TcpSessionHandler(services=None, log=logger)
        handler.sessions = [
            mock.Mock(ended=False),
            mock.Mock(ended=False),
            mock.Mock(ended=False)
        ]

        event_loop.run_until_complete(handler.refresh())
        assert len(handler.sessions) == 3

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
        agents = [(mock.Mock(paw='testpaw%d' % number), []) for number in range(50)]
        with mock.patch.object(TcpSessionHandler, '_handshake', side_effect=lambda reader: dict(profile)), \
                mock.patch.object(ContactService, 'handle_heartbeat', side_effect=agents), \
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
            TCPSession(id=other, paw='other', reader=_stream(b''), writer=_MockWriter())
            for other in (number + 1, number + 2)]
        tcp_c2.tcp_handler.sessions.append(TCPSession(id=number, paw='testpaw', writer=_MockWriter(),
                                                      reader=_stream(json.dumps(answer).encode())))

        assert await tcp_c2.tcp_handler.send(str(number), 'whoami') == (0, '/tmp', 'done', '')

    @pytest.mark.parametrize('ended_by', ['agent', 'contact'])
    async def test_session_whose_connection_ended_is_not_used(self, tcp_c2, ended_by):
        """Neither before nor after it is taken off the list"""
        ended = TCPSession(id=1, paw='ended', reader=_stream(b'', closed=ended_by == 'agent'), writer=_MockWriter())
        open_one = TCPSession(id=2, paw='open', reader=_stream(b''), writer=_MockWriter())
        if ended_by == 'contact':
            ended.end()
        tcp_c2.tcp_handler.sessions += [ended, open_one]

        with mock.patch.object(ContactService, 'handle_heartbeat', return_value=(mock.Mock(), [])) as heartbeat:
            await tcp_c2.handle_sessions()
        assert [call.kwargs['paw'] for call in heartbeat.mock_calls] == ['open']
        for _ in range(2):
            assert await tcp_c2.tcp_handler.send(1, 'whoami') == (1, '~$ ', 'Could not find session with ID 1', '')
            await tcp_c2.tcp_handler.refresh()
            assert tcp_c2.tcp_handler.sessions == [open_one]
        assert ended._writer.written == [] and ended._writer.transport.abort.called

    async def test_agent_that_comes_back_has_one_session(self, tcp_c2):
        """A command that waits in the old session for an answer is reported as failed."""
        reader, writer, other = asyncio.StreamReader(), _MockWriter(), _session(_stream(b''))
        writer.transport.abort.side_effect = reader.feed_eof
        old = TCPSession(id=1, paw='testpaw', reader=reader, writer=writer)
        other.paw = 'other'
        tcp_c2.tcp_handler.sessions += [old, other]
        waiting = asyncio.ensure_future(tcp_c2.tcp_handler.send(1, 'whoami'))
        await asyncio.sleep(0.01)

        with mock.patch.object(TcpSessionHandler, '_handshake', return_value=dict(executors='sh')), \
                mock.patch.object(ContactService, 'handle_heartbeat', return_value=(mock.Mock(paw='testpaw'), [])):
            await tcp_c2.tcp_handler.accept(reader=_MockReader(), writer=_MockWriter())

        assert [session.paw for session in tcp_c2.tcp_handler.sessions] == ['other', 'testpaw']
        assert old not in tcp_c2.tcp_handler.sessions and old.ended and not other.ended
        assert (await asyncio.wait_for(waiting, 5))[0] == 1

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
        assert writer.transport.abort.called is not confirms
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

    @pytest.mark.parametrize('piece', PIECES)
    async def test_each_command_gets_its_whole_output(self, tcp_c2, piece):
        """The first answer has each size in turn. The others hold what looks like the end of an answer."""
        for size in SIZES if piece > 100 else SIZES[:5]:
            outputs = ['x' * size, '{"status":0}' * 50 + '\\"}', '\u00e9\u20ac\U0001f30b' * 50, '', '}', 'last']
            session = _session(_PieceReader([_answer(output) for output in outputs], piece))
            tcp_c2.tcp_handler.sessions = [session]
            for output in outputs:
                shown = await asyncio.wait_for(tcp_c2.tcp_handler.send(session.id, 'whoami'), 5)
                assert shown == (0, '/tmp', output, '2026-01-01T00:00:00Z')

    @pytest.mark.parametrize('size', [4096, 8192, 65536])
    async def test_answer_that_fills_the_last_read_arrives(self, tcp_c2, size):
        output = 'x' * (size - len(_answer('')))
        assert len(_answer(output)) == size
        tcp_c2.tcp_handler.sessions.append(_session(_stream(_answer(output))))

        assert (await asyncio.wait_for(tcp_c2.tcp_handler.send(123456, 'whoami'), 5))[2] == output

    @pytest.mark.parametrize('piece', PIECES)
    async def test_command_of_several_lines_gets_the_output_of_all(self, tcp_c2, piece):
        """The agent runs each line on its own and answers it."""
        answers = [_answer('one\n', status=1, agent_reported_time='first'), _answer('two\n'), _answer('three\n', pwd='/')]
        tcp_c2.tcp_handler.sessions.append(_session(_PieceReader([b''.join(answers), _answer('next')], piece)))

        assert await tcp_c2.tcp_handler.send(123456, 'a\nb\nc') == (0, '/', 'one\ntwo\nthree\n', 'first')
        assert (await tcp_c2.tcp_handler.send(123456, 'd'))[2] == 'next'

    @pytest.mark.parametrize('command, statuses, status', [
        ('a\n', [1, 0], 1), ('a\n\n \t\n', [1, 0, 0, 0], 1), ('a\r\n\r', [1, 0], 1), ('a\n\nb', [1, 0, 0], 0),
        ('\na', [0, 1], 1), ('', [0], 0), ('\n', [0, 0], 0), ('a\rb\n', [1, 0], 1)])
    async def test_status_is_that_of_the_last_line_that_is_not_empty(self, tcp_c2, command, statuses, status):
        answers = [_answer('%d\n' % number, status=value) for number, value in enumerate(statuses)]
        tcp_c2.tcp_handler.sessions.append(_session(_stream(b''.join(answers))))

        shown = await asyncio.wait_for(tcp_c2.tcp_handler.send(123456, command), 5)

        assert shown[0] == status
        assert shown[2] == ''.join('%d\n' % number for number in range(len(statuses)))

    async def test_commands_sent_at_the_same_time_get_their_own_output(self, tcp_c2):
        """A caller that stops waiting, before or after its command was sent, changes nothing for the others."""
        reader, writer = asyncio.StreamReader(), _MockWriter()
        tcp_c2.tcp_handler.sessions.append(TCPSession(id=123456, paw='testpaw', reader=reader, writer=writer))
        sent = {name: asyncio.ensure_future(tcp_c2.tcp_handler.send(123456, name)) for name in 'abcde'}
        for number, name in enumerate('abcde'):
            await asyncio.sleep(0.01)
            assert writer.written == [b'%s\n' % other.encode() for other in 'abcde'[:number + 1]]
            if name == 'b':
                sent['b'].cancel()
                sent['d'].cancel()
                await asyncio.sleep(0.01)
            reader.feed_data(_answer('output of ' + name))

        shown = await asyncio.wait_for(asyncio.gather(*sent.values(), return_exceptions=True), 5)

        assert [text[2] for text in shown if isinstance(text, tuple)] == ['output of ' + name for name in 'ace']
        assert sent['b'].cancelled() and sent['d'].cancelled()

    async def test_fields_that_an_agent_leaves_out_have_a_value(self, tcp_c2):
        tcp_c2.tcp_handler.sessions.append(_session(_stream(b'{}')))
        assert await tcp_c2.tcp_handler.send(123456, 'whoami') == (1, '~$ ', 'No response provided', '')

    @pytest.mark.parametrize('received', [0, 1, 50])
    @pytest.mark.parametrize('error', [ConnectionResetError('reset by peer'), BrokenPipeError('broken pipe'),
                                       asyncio.TimeoutError('too slow'), RuntimeError('unexpected')],
                             ids=lambda e: type(e).__name__)
    async def test_broken_connection_is_reported_and_ends_the_session(self, tcp_c2, error, received):
        session = _session(_PieceReader([_answer('x' * 100)[:received]], 10, error))
        tcp_c2.tcp_handler.sessions.append(session)

        status, pwd, response, agent_time = await tcp_c2.tcp_handler.send(123456, 'whoami')

        assert (status, pwd, agent_time) == (1, '~$ ', '')
        assert response == 'Failed to read data from session 123456: %s' % error
        assert session._writer.transport.abort.called

    @pytest.mark.parametrize('data, closed', [
        (b'{"status": 0', True), (b'{"response": "}', True), (b'not json', False), (b'[{}]', False),
        (b'\xff\xfe', False), (b'{"response": "\xff"}', False),
    ], ids=['cut-off', 'cut-off-in-a-text', 'no-json', 'no-object', 'no-text', 'no-utf-8'])
    async def test_answer_that_cannot_be_read_is_reported_and_ends_the_session(self, tcp_c2, data, closed):
        session = _session(_stream(data, closed=closed))
        tcp_c2.tcp_handler.sessions.append(session)

        status, pwd, response, agent_time = await asyncio.wait_for(tcp_c2.tcp_handler.send(123456, 'whoami'), 5)

        assert (status, pwd, agent_time) == (1, '~$ ', '')
        assert response.startswith('Failed to read data from session 123456: ')
        assert session._writer.transport.abort.called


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

    @pytest.mark.parametrize('stays', [True, False], ids=['stays', 'leaves'])
    async def test_commands_given_with_the_greeting_are_sent_and_reported(self, tcp_c2, stays):
        """The service counts them as given. An agent that leaves before it is listed cannot run them any more."""
        commands = [Instruction(id=name, sleep=0, command=BaseWorld.encode_string(name), executor='sh') for name in ('one', 'two')]
        reader, writer = asyncio.StreamReader(), _MockWriter()
        reader.feed_data(json.dumps(dict(executors='sh', platform='linux')).encode() + b'\n')
        reported = {}

        async def heartbeat(paw=None, results=(), **profile):
            for result in results:
                reported[result['id']] = (result['status'], BaseWorld.decode_bytes(result['output']))
            return mock.Mock(paw='testpaw'), [] if results else commands

        with mock.patch.object(ContactService, 'handle_heartbeat', side_effect=heartbeat):
            accepting = asyncio.ensure_future(tcp_c2.accept(reader, writer))
            await asyncio.sleep(0.01)
            reader.feed_data(b'\n' if stays else b'')
            if not stays:
                reader.feed_eof()
            await accepting
            for name in ('one', 'two') if stays else ():
                await asyncio.sleep(0.01)
                reader.feed_data(_answer('output of ' + name))
            await asyncio.wait_for(asyncio.gather(*tcp_c2.jobs), 5)
            await asyncio.sleep(0)

        assert list(reported) == ['one', 'two'] and not tcp_c2.jobs
        if stays:
            assert writer.written == [b'testpaw\n', b'one\n', b'two\n']
            assert reported == dict(one=(0, 'output of one'), two=(0, 'output of two'))
        else:
            assert writer.written == [b'testpaw\n']
            assert [status for status, _ in reported.values()] == [1, 1]

    @pytest.mark.parametrize('fails', [1, 2], ids=['asking-for-commands', 'saving-a-result'])
    async def test_agent_is_served_again_after_an_error(self, tcp_c2, fails):
        command = Instruction(id='one', sleep=0, command=BaseWorld.encode_string('one'), executor='sh')
        tcp_c2.tcp_handler.sessions.append(_session(_PieceReader([_answer('first'), _answer('second')], 10 ** 9)))
        calls = []

        async def heartbeat(paw, results=()):
            calls.append([result['id'] for result in results])
            if len(calls) == fails:
                raise RuntimeError('unexpected')
            return mock.Mock(paw=paw), [] if results else [command]

        with mock.patch.object(ContactService, 'handle_heartbeat', side_effect=heartbeat):
            await asyncio.wait_for(tcp_c2.handle_sessions(), 5)
            assert len(calls) == fails
            await asyncio.wait_for(tcp_c2.handle_sessions(), 5)

        assert calls[fails:] == [[], ['one']]

    async def test_pause_of_a_command_comes_before_the_next_one(self, tcp_c2):
        commands = [Instruction(id=name, sleep=pause, command=BaseWorld.encode_string(name), executor='sh')
                    for name, pause in (('one', 1), ('two', 0), ('three', 0))]
        session, sent = _session(_PieceReader([_answer(command.id) for command in commands], 10 ** 9)), []
        session._writer.write = lambda data: sent.append((data, asyncio.get_running_loop().time()))
        tcp_c2.tcp_handler.sessions.append(session)

        with mock.patch.object(ContactService, 'handle_heartbeat', return_value=(mock.Mock(), commands)):
            await asyncio.wait_for(tcp_c2.handle_sessions(), 10)

        assert [data for data, _ in sent] == [b'one\n', b'two\n', b'three\n']
        assert sent[1][1] - sent[0][1] >= 0.99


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
            return await accept(reader, writer)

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

    async def test_stop_ends_the_commands_of_agents(self, tcp_c2):
        """One agent is in the pause after a command, another one still runs its command."""
        command = Instruction(id='one', sleep=1000, command=BaseWorld.encode_string('one'), executor='sh')
        reported = []

        async def heartbeat(paw, results=(), **profile):
            reported.extend(paw for _ in results)
            return mock.Mock(paw=paw), [] if results else [command]

        with mock.patch.object(ContactService, 'handle_heartbeat', side_effect=heartbeat):
            for paw, answer in (('pausing', _answer('done')), ('running', b'')):
                reader, writer = _stream(json.dumps(dict(executors='sh', paw=paw)).encode() + b'\n\n' + answer), _MockWriter()
                writer.transport.abort.side_effect = reader.feed_eof
                await tcp_c2.accept(reader, writer)
            await self._until(lambda: reported == ['pausing'] and writer.written[-1:] == [b'one\n'])
            jobs = list(tcp_c2.jobs)
            assert len(jobs) == 2 and not any(job.done() for job in jobs)

            await asyncio.wait_for(tcp_c2.stop(), 5)

            assert all(job.done() for job in jobs)
            await asyncio.sleep(0.5)
        assert reported == ['pausing']

    async def test_stop_before_start(self, tcp_c2):
        await tcp_c2.stop()
