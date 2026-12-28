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
import secrets
import socket
import weakref

from typing import Tuple

from app.utility.background_task import run_in_background
from app.utility.base_world import BaseWorld
from app.contacts.utility.c_tcp_session import TCPSession
from app.objects.secondclass.c_instruction import Instruction

REPLY_READ_SIZE = 65536
SESSION_ID_LIMIT = 2 ** 53  # a web page holds each whole number below this exactly

# The commands for files, which an agent of this contact runs itself. It answers a command with status 0 only once it is done.
FETCH = 'download'  # with the name of a file: put this file of the server into the current folder, under the same name
DELETE = 'delete'  # with the path of a file: delete it


class MissingFile(Exception):
    """A file that belongs to a step is not at the agent."""


class Contact(BaseWorld):
    """The contact 'tcp': agents keep a raw TCP connection open and get their commands over it. The terminal of the plugin manx uses its sessions."""

    def __init__(self, services):
        """Prepare the contact. It opens no port before start().

        :param services: the services of the server by name; contact_svc takes the beacons and results of the agents
        """
        self.name = 'tcp'
        self.description = 'Accept beacons through a raw TCP socket'
        self.services = services
        self.log = self.create_logger('contact_tcp')
        self.contact_svc = services.get('contact_svc')
        self.tcp_handler = TcpSessionHandler(services, self.log)
        self.server_task = None
        self.op_loop_task = None
        self.server = None
        self.jobs = set()  # tasks that give commands to agents
        self.busy = set()  # the sessions whose agent runs the commands of a round of operation_loop()
        self.connections = weakref.WeakSet()  # the transport of each connection, whether it became a session or not

    async def start(self):
        """Start the server at the address in app.contact.tcp and the loop that gives commands to agents. Both go on in the background."""
        tcp = self.get_config('app.contact.tcp')
        self.server_task = run_in_background(self.start_server(*tcp.split(':')), 'The server of the tcp contact')
        self.op_loop_task = run_in_background(self.operation_loop(), 'The command loop of the tcp contact')

    async def stop(self):
        """End the server, all its connections and every task of this contact, and wait until the tasks have ended."""
        if self.server:
            self.server.close()
        for transport in list(self.connections):
            # Python 3.12 waits for every open connection when a server stops. abort() ends one without waiting for the
            # client to read what was sent to it.
            transport.abort()
        tasks_to_stop = [t for t in (self.server_task, self.op_loop_task, *self.jobs) if t is not None]
        for t in tasks_to_stop:
            if t:
                t.cancel()
        if tasks_to_stop:
            _ = await asyncio.gather(*tasks_to_stop, return_exceptions=True)

    async def start_server(self, host, port):
        """Listen for agents until the task is cancelled. If the address cannot be used, the log says so and the contact stays without a server.

        :param host: address to listen at
        :param port: port to listen at
        :raises asyncio.CancelledError: the task was cancelled; the server is closed by then
        """
        try:
            self.server = await asyncio.start_server(self.accept, host, port)
            async with self.server:
                await self.server.serve_forever()
        except asyncio.CancelledError:
            self.log.debug('Canceling TCP contact server task.')
            if self.server:
                self.log.debug('Closing TCP contact server.')
                self.server.close()
                await self.server.wait_closed()
                self.log.debug('Closed TCP contact server.')
            raise
        except Exception as e:
            self.log.error('The TCP contact cannot listen on %s:%s: %s', host, port, e)

    async def accept(self, reader, writer):
        """Take a new connection from the server: list the agent behind it, and run the commands that wait for it in the background.

        :param reader: stream with what the client sends
        :param writer: stream to the client
        """
        if self.server and not self.server.is_serving():
            # The server took this connection just before stop() closed it, but this handler runs only now, after stop()
            # ended the connections it knew of. Python 3.12 would wait for this one too.
            writer.transport.abort()
            return
        self.connections.add(writer.transport)
        session, instructions = await self.tcp_handler.accept(reader, writer)
        if instructions and (not self.server or self.server.is_serving()):
            self._start_job(self._run_instructions(session, instructions))

    def _start_job(self, coroutine):
        """Run a coroutine that gives commands to agents in the background, and remember its task until it ends so that stop() can cancel it."""
        job = run_in_background(coroutine, 'A round of commands of the tcp contact')
        self.jobs.add(job)
        job.add_done_callback(self.jobs.discard)

    async def operation_loop(self):
        """Every 20 seconds, drop the sessions that have ended and start a round of commands for the others, until the task is cancelled.

        :raises asyncio.CancelledError: the task was cancelled
        """
        try:
            while True:
                await self.tcp_handler.refresh()
                self._start_job(self.handle_sessions())
                await asyncio.sleep(20)
        except asyncio.CancelledError:
            self.log.debug('Canceling TCP contact operation loop task.')
            raise

    async def handle_sessions(self):
        """Give the agents the commands that wait for them, all agents at the same time. An agent that still runs commands
        of an earlier round is left out, so a slow command holds up its own agent only."""
        waiting = [s for s in self.tcp_handler.sessions if not s.ended and s.id not in self.busy]
        self.busy.update(session.id for session in waiting)
        await asyncio.gather(*(self._handle_session(session) for session in waiting))

    async def _handle_session(self, session):
        """Check in for the agent of this session and send it the commands that wait for it. An error is logged. At the end the session is free for the next round."""
        try:
            _, instructions = await self.contact_svc.handle_heartbeat(paw=session.paw)
            await self._run_instructions(session, instructions)
        except Exception as e:
            self.log.error('Serving the agent of session %s failed: %r', session.id, e)
        finally:
            self.busy.discard(session.id)

    async def _run_instructions(self, session, instructions):
        """Send these commands to an agent, one after the other with their pauses, and save what it answers to each. Once
        the agent has gone, the commands that are left are reported as failed at once."""
        for instruction in instructions:
            try:
                self.log.debug('TCP instruction: %s' % instruction.id)
                status, response, error, agent_reported_time = await self.tcp_handler.send_step(session, instruction)
                beacon = dict(paw=session.paw,
                              results=[dict(id=instruction.id, output=self.encode_string(response), stderr=self.encode_string(error), status=status,
                                            agent_reported_time=agent_reported_time)])
                await self.contact_svc.handle_heartbeat(**beacon)
                await session.pause(instruction.sleep)
            except Exception as e:
                self.log.error('Command %s of session %s failed: %r', instruction.id, session.id, e)


class TcpSessionHandler(BaseWorld):
    """The sessions of the agents that are connected over TCP. The contact 'tcp' sends the steps of operations through it, and the terminal of the plugin manx what a user types."""

    def __init__(self, services, log):
        self.services = services
        self.log = log
        self.sessions = []

    async def refresh(self):
        """Take the sessions off the list whose connection has ended. The blank that the others get does nothing at the
        agent, but if the agent is no longer there, the connection ends because of it."""
        refreshed_sessions = []
        for session in self.sessions:
            if session.ended:
                self.log.debug('The connection of session %s has ended. Removing from session pool.', session.id)
                session.end()
                continue
            try:
                session.write_bytes(str.encode(' '))
                refreshed_sessions.append(session)
            except socket.error:
                self.log.debug('Error occurred when refreshing session %s. Removing from session pool.', session.id)
        self.sessions = refreshed_sessions

    async def accept(self, reader, writer):
        """Greet an agent and list its session -> the session and the commands that the agent is to run now. They count as
        given, so the caller sends them, also when the agent has left before it was listed: then they are reported as
        failed. For a client that is not an agent: None and no commands."""
        self.log.debug('Accepting connection.')
        try:
            profile = await self._handshake(reader)
        except Exception as e:
            writer.transport.abort()
            self.log.debug('Handshake failed: %s' % e)
            return None, []
        try:
            profile['executors'] = [e for e in profile['executors'].split(',') if e]
            profile['contact'] = 'tcp'
            agent, instructions = await self.services.get('contact_svc').handle_heartbeat(**profile)
        except Exception as e:
            writer.transport.abort()
            self.log.error('Checking in a new client failed: %r', e)
            return None, []
        new_session = TCPSession(id=secrets.randbelow(SESSION_ID_LIMIT), paw=agent.paw, reader=reader, writer=writer)
        try:
            await self._greet(new_session)
        except Exception as e:
            self.log.debug('Agent %s did not confirm its name: %s', agent.paw, e)
            new_session.end()
            return new_session, instructions
        # an agent has one connection and makes a new one when it has lost that, which may still look alive here
        for old_session in [s for s in self.sessions if s.paw == agent.paw]:
            old_session.end()
            self.sessions.remove(old_session)
        self.sessions.append(new_session)
        return new_session, instructions

    async def send(self, session_id: int, cmd: str, timeout: int = 60) -> Tuple[int, str, str, str]:
        """Send a command to the agent of a session -> the status, folder, output and time that the agent reports.

        This waits until the whole answer is there or the connection ends. `timeout` does not end the wait: the agent
        still sends its answer after that time, and it would be read as the answer to the next command. For the same
        reason the answer is read to its end when the caller stops waiting. Commands to one session run one at a time, in
        the order in which they were sent.
        """
        try:
            try:
                session = next(i for i in self.sessions if i.id == int(session_id) and not i.ended)
            except StopIteration:
                msg = f'Could not find session with ID {session_id}'
                self.log.error(msg)
                return 1, '~$ ', msg, ''

            return await asyncio.shield(run_in_background(self._run_command(session, cmd), 'A command for a terminal agent'))
        except Exception as e:
            self.log.exception(e)
            return 1, '~$ ', str(e), ''

    async def send_step(self, session: TCPSession, instruction: Instruction) -> Tuple[int, str, str, str]:
        """Send a step of an operation to an agent -> the status, output, error and time of the step.

        An agent first fetches the files that belong to the step, and afterwards deletes them if the step says so. The
        command runs only when all of them are there. If not, the error says which one is missing and why.
        """
        command = self.decode_bytes(instruction.command)
        if not instruction.payloads:
            status, _, output, agent_reported_time = await self.send(session.id, command, timeout=instruction.timeout)
            return status, output, '', agent_reported_time
        return await asyncio.shield(run_in_background(self._run_step(session, command, instruction), 'A step with files for a terminal agent'))

    async def _run_step(self, session, command, instruction):
        """The step goes on when the caller stops waiting, so what goes wrong is dealt with here."""
        try:
            return await self._run_with_files(session, command, instruction.payloads, instruction.delete_payload)
        except MissingFile as e:
            self.log.warning('Step %s of session %s did not run: %s', instruction.id, session.id, e)
            return 1, '', f'The command did not run. {e}', ''
        except Exception as e:
            self.log.exception(e)
            return 1, '', str(e), ''

    async def _run_with_files(self, session, command, names, delete):
        """The agent gets nothing else in between, not even what a user types, so it stays in the folder with the files."""
        paths = []
        async with session.lock:
            try:
                await self._check_that_files_are_confirmed(session)
                for name in names:
                    paths.append(await self._fetch(session, name))
                status, _, output, agent_reported_time = await self._exchange(session, command)
                return status, output, '', agent_reported_time
            finally:
                for path in paths if delete else ():
                    if session.ended:
                        break
                    status, _, answer, _ = await self._exchange(session, f'{DELETE} {path}')
                    if status:
                        self.log.debug('File %s stays at the agent of session %s: %s', path, session.id, answer.strip())

    async def _check_that_files_are_confirmed(self, session):
        """An agent of an older version answers before the file is there, and always that all is well, so nobody would know
        what a step runs with. It also says so when no file is named, which cannot succeed."""
        status, *_ = await self._exchange(session, FETCH)
        if not status:
            raise MissingFile('This agent does not say whether a file has arrived. Start it again with the program that the server hands out now.')

    async def _fetch(self, session, name):
        """Have an agent fetch a file of the server -> its path there"""
        if '\n' in name:
            raise MissingFile(f'The name of a file has more than one line: {name!r}')
        status, folder, answer, _ = await self._exchange(session, f'{FETCH} {name}')
        if status:
            raise MissingFile(f'The file {name} is missing: {answer.strip()}')
        return f'{folder}/{name}'

    async def _run_command(self, session, command):
        """Send a command to the agent of a session once no other command runs there. Returns the status, folder, output and time that the agent reports."""
        async with session.lock:
            return await self._exchange(session, command)

    async def _exchange(self, session, command):
        """Send a command to an agent and read its answer, while the caller holds the lock of the session"""
        command = str.encode('%s\n' % command)
        try:
            if session.ended:
                raise ConnectionError('the connection has ended')
            session.write_bytes(command)
            answers = await self._read_answers(session, command.count(b'\n'))
        except Exception as e:
            # nobody can tell any more where the next answer starts
            session.end()
            msg = f'Failed to read data from session {session.id}: {e}'
            self.log.error(msg)
            return 1, '~$ ', msg, ''
        # the status of the command is that of its last line that is not empty
        lines = command.split(b'\n')[:-1]
        last = next((answer for line, answer in zip(reversed(lines), reversed(answers)) if line.strip()), answers[-1])
        return (last.get('status', 1), last.get('pwd', '~$ '),
                ''.join(str(answer.get('response', 'No response provided')) for answer in answers),
                answers[0].get('agent_reported_time', ''))

    @staticmethod
    async def _handshake(reader):
        profile_bites = (await reader.readline()).strip()
        return json.loads(profile_bites)

    @staticmethod
    async def _greet(session):
        """Tell an agent its name. The agent takes what its first read brings as its name and confirms it with an empty
        line. So the name goes out in one piece, and nothing else may be sent before that line is there."""
        session.write_bytes(str.encode('%s\n' % session.paw))
        if not (await session.read_line()).endswith(b'\n'):
            raise ConnectionError('the connection has ended')

    @staticmethod
    async def _read_answers(session, count):
        """Read this many answers of an agent, which gives one for each line that it gets.

        An answer is a JSON object without an end mark, and it can arrive in any number of pieces. So the text is read as
        JSON whenever a piece ends as an object does, until the answers are complete.
        """
        answers, data = [], bytearray()
        while len(answers) < count:
            piece = await session.read_bytes(REPLY_READ_SIZE)
            if not piece:
                raise ConnectionError('the connection ended before the whole answer was there')
            data += piece if data else piece.lstrip()
            if data and not data.startswith(b'{'):
                raise ValueError('the answer is not a JSON object')
            if piece.rstrip().endswith(b'}'):
                complete, rest = TcpSessionHandler._split_answers(data.decode('utf-8'))
                if complete:
                    answers += complete
                    data = bytearray(rest.encode('utf-8'))
        return answers

    @staticmethod
    def _split_answers(text):
        """Text with JSON objects, one after the other -> those that are complete, and the text after them"""
        decoder, answers = json.JSONDecoder(), []
        while text:
            try:
                answer, end = decoder.raw_decode(text)
            except json.JSONDecodeError:
                break
            answers.append(answer)
            text = text[end:].lstrip()
        return answers, text
