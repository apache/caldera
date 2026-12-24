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

"""Each output of a terminal agent stands beside its own command, and only agents that are there are listed and served.

The agents are programs of their own, as in real use: one that is written here and does what a terminal agent does, and
each program that a plugin on disk brings for the TCP contact. They are found through the abilities of the plugins."""
import asyncio
import json
import re
import socket
import subprocess
import sys
import threading
import time
import uuid
from contextlib import suppress
from pathlib import Path

import pytest

from app.contacts import contact_tcp, contact_websocket
from app.objects.c_ability import Ability
from app.objects.c_adversary import Adversary
from app.objects.c_obfuscator import Obfuscator
from app.objects.c_operation import Operation
from app.objects.secondclass.c_executor import Executor
from app.objects.secondclass.c_link import Link
from app.service.app_svc import AppService
from app.service.contact_svc import ContactService
from app.service.data_svc import DataService
from app.service.event_svc import EventService
from app.service.file_svc import FileSvc
from app.service.knowledge_svc import KnowledgeService
from app.service.learning_svc import LearningService
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld

PLUGINS = Path(__file__).resolve().parents[2] / 'plugins'
LIMIT = 60  # seconds for what must happen in a test, on a busy machine
STEP_LIMIT = 1  # seconds that a step may take by its ability; an answer that comes later is still the answer to it
SOON = 5  # seconds for what has nothing to wait for; less than the 20 seconds between two rounds of the contact
PAUSE = 1000  # seconds between two steps, more than a test may take
DELAY = 0.08  # seconds that a slow line needs for each direction, and more than a shell on a slow machine needs to start

AGENT = '''
import json, os, socket, subprocess, sys
name = sys.argv[3] if len(sys.argv) > 3 else None
connection = socket.create_connection(sys.argv[2].split(':'))
profile = dict(host='example', platform=sys.platform, executors='sh', pid=os.getpid(), **(dict(paw=name) if name else {}))
connection.sendall(json.dumps(profile).encode() + b'\\n')
name = connection.recv(512).decode().strip()  # what the first read brings, whatever it is
connection.sendall(b'\\n')
for line in connection.makefile():
    done = subprocess.run(['sh', '-c', line.strip()], stdout=subprocess.PIPE)
    output = 'exit status %d' % done.returncode if done.returncode else done.stdout.decode()
    answer = dict(agent_reported_time='2026-01-01T00:00:00Z', pwd=os.getcwd(), response=output + '\\n', status=int(done.returncode > 0))
    connection.sendall(json.dumps(answer, separators=(',', ':')).encode())
'''

COMMANDS = {
    'a word': 'echo one',
    'nothing': 'true',
    'an error': 'exit 3',
    'slow': 'sleep %.1f; echo slow' % (STEP_LIMIT + 0.5),
    'like an answer': 'echo \'{"status":0,"response":"}\'; echo \'"}\'',
    'other letters': "printf '\\303\\251\\342\\202\\254\\n'",
    'several lines': 'echo first\necho second\n\necho last',
    'empty lines at the end': 'exit 3\n\n',
    'some packets': 'seq 1 5000',
    'long': 'seq 1 60000',
    **{'an answer of about %d bytes' % size: "printf '%%0%dd' 7" % (size - 200) for size in (4096, 65536)},
}


def _terminal_agents():
    """The programs for this system that the abilities of plugins start with the address of the TCP contact"""
    names = {name for path in PLUGINS.glob('*/data/abilities/**/*.yml') if '#{app.contact.tcp}' in (text := path.read_text())
             for name in re.findall(r'"file:([^"]+)"', text)}
    return {path.name: path for name in sorted(names) for path in PLUGINS.glob('*/payloads/%s-%s' % (name, sys.platform))}


# the steps that an agent has been given all at once when it goes: none, the first one runs, or the pause after it
GIVEN = {'idle': [], 'busy': ['sleep 20; echo late', 'echo two', 'echo three'], 'pausing': ['echo now', 'echo two', 'echo three']}


AGENTS = {'written here': None, **_terminal_agents()}


class _Line:
    """A line between an agent and the server. A slow one needs DELAY for each direction and brings the data in packets, as a
    network does, while programs on one machine hand each other everything in one piece. It has threads of its own, so it
    goes on whatever the server does."""

    def __init__(self, port, slow=False):
        self.server, self.slow, self.silent, self.ends = port, slow, False, []
        self.listener = socket.create_server(('127.0.0.1', 0))
        self.port = self.listener.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        with suppress(OSError):
            while True:
                near, _ = self.listener.accept()
                far = socket.create_connection(('127.0.0.1', self.server))
                self.ends += [near, far]
                for source, sink in ((near, far), (far, near)):
                    sink.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                    threading.Thread(target=self._carry, args=(source, sink), daemon=True).start()

    def _carry(self, source, sink):
        with suppress(OSError):
            while data := source.recv(65536):
                time.sleep(DELAY if self.slow else 0)
                size = 1448 if self.slow else len(data)
                for start in range(0, len(data), size):
                    if not self.silent:
                        sink.sendall(data[start:start + size])
                        time.sleep(0.0005 if self.slow else 0)
            if not self.silent:
                sink.shutdown(socket.SHUT_WR)

    def cut(self):
        for end in self.ends:
            with suppress(OSError):
                end.shutdown(socket.SHUT_RDWR)

    def close(self):
        self.listener.close()
        self.cut()
        for end in self.ends:
            end.close()


class _Server:
    """The services and contacts that a terminal agent needs, in an empty folder"""

    def __init__(self, folder):
        self.folder, self.programs, self.lines = folder, [], []

    def __getattr__(self, name):
        return BaseService.get_service(name)

    async def start(self):
        for service in (lambda: AppService(None), DataService, ContactService, FileSvc, KnowledgeService, LearningService, EventService):
            service()
        self.app_svc.get_services()
        (self.folder / 'data' / 'results').mkdir(parents=True)
        await self.data_svc.store(Obfuscator('plain-text', '', module='app.obfuscators.plain_text'))
        self.contact = contact_tcp.Contact(self.app_svc.get_services())
        self.websocket = contact_websocket.Contact(self.app_svc.get_services())
        for contact in (self.websocket, self.contact):
            await self.contact_svc.register_contact(contact)
        await self.until(lambda: self.contact.server and self.contact.op_loop_task)
        self.port = self.contact.server.sockets[0].getsockname()[1]
        return self

    async def stop(self):
        for program in self.programs:
            program.kill()
            program.wait()
        for line in self.lines:
            line.close()
        await self.contact_svc.deregister_contacts()

    @staticmethod
    async def until(condition, limit=LIMIT):
        end = time.monotonic() + limit
        while not condition():
            assert time.monotonic() < end, 'it did not happen in %d seconds' % limit
            await asyncio.sleep(0.02)

    @property
    def sessions(self):
        return self.contact.tcp_handler.sessions

    async def round(self):
        """What the contact does every 20 seconds, now"""
        self.contact.op_loop_task.cancel()
        self.contact.op_loop_task = asyncio.ensure_future(self.contact.operation_loop())
        await asyncio.sleep(0.2)

    def line(self, slow=False):
        self.lines.append(_Line(self.port, slow))
        return self.lines[-1]

    async def agent(self, program=None, line=None, slow_shell=False, name=None):
        """Start an agent with an empty home folder of its own -> its session"""
        home = self.folder / ('home%d' % len(self.programs))
        (home / 'bin').mkdir(parents=True)
        if slow_shell:
            (home / 'bin' / 'sh').write_text('#!/bin/sh\nsleep 0.3\nexec /bin/sh "$@"\n')
            (home / 'bin' / 'sh').chmod(0o755)
        command = [program, *(['-executors', 'sh'])] if program else [sys.executable, '-c', AGENT]
        command[len(command) if program else 3:] = ['-socket', '127.0.0.1:%d' % (line or self).port, *([name] if name else [])]
        before = list(self.sessions)
        try:
            self.programs.append(subprocess.Popen(
                command, cwd=home, env=dict(HOME=str(home), PATH='%s:/usr/bin:/bin' % (home / 'bin')),
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
        except OSError as e:
            pytest.skip('%s does not run on this machine: %s' % (program, e))
        await self.until(lambda: [session for session in self.sessions if session not in before])
        [session] = [session for session in self.sessions if session not in before]
        return session

    async def plan(self, session, commands, pause=0):
        """An operation that waits to give these commands to the agent of a session, with a pause after each -> its links"""
        agents = await self.data_svc.locate('agents', dict(paw=session.paw))
        operation = Operation(name='example', agents=agents, adversary=Adversary('example', 'example', '', []),
                              use_learning_parsers=False, state='running')
        for number, command in enumerate(commands):
            executor = Executor(name='sh', platform=sys.platform, command=command, timeout=STEP_LIMIT)
            operation.chain.append(Link(command=BaseWorld.encode_string(command), paw=session.paw, executor=executor,
                                        ability=Ability(ability_id='step%d' % number), id=uuid.uuid4().hex, jitter=pause))
        await self.data_svc.store(operation)
        return operation.chain

    async def give(self, session, moment):
        """Give an agent the steps for this moment and wait until it is there -> the links"""
        given = await self.plan(session, GIVEN[moment], PAUSE) if GIVEN[moment] else []
        await self.round()
        await self.until(lambda: all(link.collect for link in given) and (moment != 'pausing' or given[0].finish))
        return given

    def shown(self, link):
        """The status and output that a user sees for a step"""
        kept = json.loads(BaseWorld.decode_bytes(self.file_svc.read_result_file(link.id), strip_newlines=False))
        return link.status, kept['stdout'].strip()


def _expected(command):
    """The status and output of a command, of which an agent runs each line on its own. Empty lines have no status."""
    status, outputs = 0, []
    for line in command.split('\n'):
        done = subprocess.run(['sh', '-c', line], stdout=subprocess.PIPE)
        outputs.append(('exit status %d' % done.returncode if done.returncode else done.stdout.decode()) + '\n')
        status = int(done.returncode > 0) if line.strip() else status
    return status, ''.join(outputs).strip()


@pytest.fixture
async def server(tmp_path, monkeypatch):
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        websocket = '127.0.0.1:%d' % sock.getsockname()[1]
    conf = Path(__file__).resolve().parents[2] / 'conf'
    settings = {name: BaseWorld.strip_yml(conf / file)[0] for name, file in dict(main='default.yml', agents='agents.yml', payloads='payloads.yml').items()}
    settings['main'].update({'app.contact.tcp': '127.0.0.1:0', 'app.contact.websocket': websocket})
    settings['agents'].update(bootstrap_abilities=['first'], deadman_abilities=[])
    monkeypatch.setattr(BaseWorld, '_app_configuration', settings)
    monkeypatch.setattr(BaseService, '_services', {})
    monkeypatch.chdir(tmp_path)
    server = _Server(tmp_path)
    try:
        yield await server.start()
    finally:
        await server.stop()


def test_agent_programs_of_plugins_are_found():
    if not any(path.is_dir() and any(path.iterdir()) for path in PLUGINS.glob('manx')):
        pytest.skip('the plugin with the terminal agent is not on disk')
    assert len(AGENTS) >= 2


@pytest.mark.parametrize('way', ['near', 'slow-shell', 'slow-line'])
@pytest.mark.parametrize('program', AGENTS.values(), ids=AGENTS)
async def test_each_output_stands_beside_its_command(server, program, way):
    """Commands of all kinds come from the start of the agent, an operation and two terminal windows, all at the same time.
    One needs longer than its time limit."""
    await server.data_svc.store(Ability(ability_id='first', executors=[Executor('sh', sys.platform, command='echo hello')]))
    expected = {name: _expected(command) for name, command in COMMANDS.items()}
    assert len(expected) >= 12

    session = await server.agent(program, server.line(slow=True) if way == 'slow-line' else None, way == 'slow-shell')
    steps = [name for name, command in COMMANDS.items() if '\n' not in command]  # a step is always one line
    links = await server.plan(session, [COMMANDS[name] for name in steps])
    await server.round()

    async def window(names):
        return {name: await server.contact.tcp_handler.send(str(session.id), COMMANDS[name], timeout=STEP_LIMIT) for name in names}

    windows = await asyncio.wait_for(asyncio.gather(window(list(COMMANDS)), window(reversed(list(COMMANDS)))), LIMIT * 5)
    await server.until(lambda: all(link.finish for link in links))

    for typed in windows:
        assert {name: (status, output.strip()) for name, (status, _, output, _) in typed.items()} == expected
    assert dict(zip(steps, map(server.shown, links))) == {name: expected[name] for name in steps}
    [agent] = await server.data_svc.locate('agents')
    assert [server.shown(link) for link in agent.links] == [(0, 'hello')]


@pytest.mark.parametrize('moment', GIVEN)
@pytest.mark.parametrize('end', ['the program ends', 'the line ends', 'the line is silent'])
async def test_agent_that_has_gone(server, end, moment):
    """It is not listed or shown as seen, each command that it was given has a result soon after the end of the connection,
    and one that was planned meanwhile runs when the agent is back. Another agent is served all the time."""
    line = server.line()
    other, session = await server.agent(), await server.agent(line=line)
    [agent] = await server.data_svc.locate('agents', dict(paw=session.paw))
    given = await server.give(session, moment)
    seen = agent.last_seen

    if end == 'the program ends':
        server.programs[-1].kill()
    elif end == 'the line ends':
        line.cut()
    else:
        line.silent = True
    if end != 'the line is silent':  # nobody can know yet that this agent has gone
        await server.until(lambda: session.ended)
        await server.until(lambda: all(link.finish for link in given), SOON)
        seen = agent.last_seen
        for _ in range(3):
            await server.round()
        assert server.sessions == [other]
        assert agent.last_seen == seen
        planned = await server.plan(session, ['echo back'])
        await server.round()
        assert not planned[0].collect
    else:
        planned = []

    back = await server.agent(name=session.paw)  # this ends the connection of a silent line
    await server.until(lambda: all(link.finish for link in given), SOON)
    planned = planned or await server.plan(session, ['echo back'])
    await server.round()
    await server.until(lambda: planned[0].finish)
    assert [s.paw for s in server.sessions] == [other.paw, session.paw] == [other.paw, back.paw]
    assert server.shown(planned[0]) == (0, 'back')
    assert [server.shown(link)[0] for link in given] == [int(command != 'echo now') for command in GIVEN[moment]]
    assert len(await server.data_svc.locate('agents')) == 2
    assert (await server.contact.tcp_handler.send(other.id, 'echo other'))[2].strip() == 'other'


@pytest.mark.parametrize('moment', GIVEN)
@pytest.mark.parametrize('program', AGENTS.values(), ids=AGENTS)
async def test_deleted_agent_that_has_gone_stays_deleted(server, program, moment):
    session = await server.agent(program)
    given = await server.give(session, moment)
    server.programs[-1].kill()
    await server.until(lambda: session.ended and all(link.finish for link in given))
    await server.data_svc.remove('agents', dict(paw=session.paw))
    for _ in range(3):
        await server.round()
    assert server.sessions == [] and await server.data_svc.locate('agents') == []


@pytest.mark.parametrize('program', AGENTS.values(), ids=AGENTS)
async def test_typed_command_does_not_wait_for_a_pause(server, program):
    """Commands that a user types in the terminal window run while an operation pauses between two steps"""
    session = await server.agent(program)
    given = await server.give(session, 'pausing')
    for word in ('one', 'two', 'three'):  # the first may still come before the pause has begun
        typed = server.contact.tcp_handler.send(str(session.id), 'echo %s' % word)
        status, _, output, _ = await asyncio.wait_for(typed, SOON)
        assert (status, output.strip()) == (0, word)
    assert [bool(link.finish) for link in given] == [command == 'echo now' for command in GIVEN['pausing']]
