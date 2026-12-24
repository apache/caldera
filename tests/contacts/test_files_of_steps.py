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
"""A step runs with all the files that belong to it, or it says which one is missing and does not run.

The contact, its port and the file service are real. The agent is a small one that is written here: it takes the files from the
file service itself, and runs every other command in a shell. The program of the plugin has the same tests in its plugin."""
import asyncio
import json
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

from app.contacts import contact_tcp
from app.contacts.contact_tcp import DELETE, FETCH
from app.objects.c_ability import Ability
from app.objects.c_adversary import Adversary
from app.objects.c_obfuscator import Obfuscator
from app.objects.c_operation import Operation
from app.objects.secondclass.c_executor import Executor
from app.objects.secondclass.c_instruction import Instruction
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

LIMIT = 60  # seconds for what must happen in a test, on a busy machine
PAYLOADS = Path('data') / 'payloads'  # where core looks for a file
FILES = {'note.txt': b'a line without an end', 'script.sh': b'#!/bin/sh\necho started\n', 'two words.txt': b'words\n', 'donn\u00e9es.txt': b'data\n',
         'every-byte.bin': bytes(range(256)) * 2 ** 14, 'empty.txt': b'', "it's $HOME; `x`.txt": b'signs\n'}
GROUPS = {**{name: [name] for name in FILES}, 'all of them': list(FILES), 'one of them twice': ['note.txt', 'two words.txt', 'note.txt']}


class _Agent:
    """An agent with one connection and a folder of its own. It keeps the lines that it gets"""

    def __init__(self, server, folder):
        self.server, self.folder, self.lines, self.paw = server, folder, [], None
        self.own = {FETCH: self.fetch, DELETE: self.delete, 'cd': self.cd}
        folder.mkdir()

    async def start(self):
        self.reader, self.writer = await asyncio.open_connection('127.0.0.1', self.server.port)
        self.writer.write(json.dumps(dict(host='example', platform=sys.platform, executors='sh')).encode() + b'\n')
        self.paw = (await self.reader.readline()).decode().strip()
        self.writer.write(b'\n')
        self.job = asyncio.ensure_future(self.serve())
        return self

    async def serve(self):
        while line := (await self.reader.readline()).decode():
            self.lines.append(line := line.strip())
            if not line:
                continue
            word, _, rest = line.partition(' ')
            status, text = await (self.own[word](rest) if word in self.own else self.shell(line))
            self.writer.write(json.dumps(dict(response=text + '\n', status=status, pwd=str(self.folder), agent_reported_time='2026-01-01T00:00:00Z')).encode())

    async def shell(self, line):
        done = await asyncio.to_thread(subprocess.run, ['sh', '-c', line], cwd=self.folder, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        return (1, 'exit status %d' % done.returncode) if done.returncode else (0, done.stdout.decode())

    async def fetch(self, name):
        if not name:
            return 1, 'no name'
        try:
            _, content, _ = await self.server.file_svc.get_file(dict(file=name, platform=sys.platform))
        except FileNotFoundError:
            return 1, 'the server does not have it'
        (self.folder / name).write_bytes(content)
        return 0, 'here it is'

    async def delete(self, path):
        try:
            (self.folder / path).unlink()
        except OSError as e:
            return 1, str(e)
        return 0, 'gone'

    async def cd(self, folder):
        self.folder = self.folder / folder
        return 0, ''

    def files(self):
        return {path.name: path.read_bytes() for path in self.folder.iterdir() if path.is_file()}

    async def stop(self):
        self.job.cancel()
        self.writer.close()


class _Server:
    """The services that the contact needs, in an empty folder, with the files of these tests"""

    def __init__(self, folder):
        self.folder, self.agents = folder, []

    def __getattr__(self, name):
        return BaseService.get_service(name)

    async def start(self):
        for service in (lambda: AppService(None), DataService, ContactService, FileSvc, KnowledgeService, LearningService, EventService):
            service()
        (self.folder / 'data' / 'results').mkdir(parents=True)
        PAYLOADS.mkdir()
        for name, content in FILES.items():
            (PAYLOADS / name).write_bytes(content)
        await self.data_svc.store(Obfuscator('plain-text', '', module='app.obfuscators.plain_text'))
        self.contact = contact_tcp.Contact(self.app_svc.get_services())
        await self.contact_svc.register_contact(self.contact)
        await self.until(lambda: self.contact.server and self.contact.op_loop_task)
        self.port = self.contact.server.sockets[0].getsockname()[1]
        return self

    async def stop(self):
        for agent in self.agents:
            await agent.stop()
        await self.contact_svc.deregister_contacts()

    async def agent(self, kind=_Agent):
        before = len(self.contact.tcp_handler.sessions)
        self.agents.append(await kind(self, self.folder / ('agent %d' % len(self.agents))).start())
        await self.until(lambda: len(self.contact.tcp_handler.sessions) > before)
        return self.agents[-1]

    @staticmethod
    async def until(condition):
        end = asyncio.get_running_loop().time() + LIMIT
        while not condition():
            assert asyncio.get_running_loop().time() < end, 'it did not happen in %d seconds' % LIMIT
            await asyncio.sleep(0.02)

    async def plan(self, agent, *steps, delete=True):
        """An operation that gives an agent these steps, each one a command and its files -> the links"""
        operation = Operation(name='example', agents=await self.data_svc.locate('agents', dict(paw=agent.paw)), state='running',
                              adversary=Adversary('example', 'example', '', []), use_learning_parsers=False)
        for command, names in steps:
            executor = Executor(name='sh', platform=sys.platform, command=command, payloads=names)
            operation.chain.append(Link(command=BaseWorld.encode_string(command), paw=agent.paw, executor=executor, id=uuid.uuid4().hex,
                                        ability=Ability(ability_id=uuid.uuid4().hex, delete_payload=delete)))
        await self.data_svc.store(operation)
        asyncio.ensure_future(self.contact.handle_sessions())
        return operation.chain

    async def run(self, agent, *steps, delete=True):
        """-> (status, output, error) of each step"""
        links = await self.plan(agent, *steps, delete=delete)
        await self.until(lambda: all(link.finish for link in links))
        return [self.shown(link) for link in links]

    def shown(self, link):
        kept = json.loads(BaseWorld.decode_bytes(self.file_svc.read_result_file(link.id), strip_newlines=False))
        return link.status, kept['stdout'].strip(), kept['stderr'].strip()


class _SlowAgent(_Agent):
    async def fetch(self, name):
        await asyncio.sleep(0.3)
        return await super().fetch(name)


@pytest.fixture
async def server(tmp_path, monkeypatch):
    conf = Path(__file__).resolve().parents[2] / 'conf'
    settings = {name: BaseWorld.strip_yml(conf / file)[0] for name, file in dict(main='default.yml', agents='agents.yml', payloads='payloads.yml').items()}
    settings['main'].update({'app.contact.tcp': '127.0.0.1:0'})
    settings['agents'].update(bootstrap_abilities=[], deadman_abilities=[])
    monkeypatch.setattr(BaseWorld, '_app_configuration', settings)
    monkeypatch.setattr(BaseService, '_services', {})
    monkeypatch.chdir(tmp_path)
    server = _Server(tmp_path)
    try:
        yield await server.start()
    finally:
        await server.stop()


def _content(names):
    """A command that prints how many bytes these files have and what they add up to"""
    return 'cat %s | cksum' % ' '.join("'%s'" % name.replace("'", "'\\''") for name in names)


def _expected(names):
    return subprocess.run('cksum', input=b''.join(FILES[name] for name in names), stdout=subprocess.PIPE).stdout.decode().strip()


@pytest.mark.parametrize('delete', [True, False], ids=['deleted', 'kept'])
@pytest.mark.parametrize('names', GROUPS.values(), ids=GROUPS)
async def test_step_runs_with_its_files(server, names, delete):
    agent = await server.agent()
    assert await server.run(agent, (_content(names), names), delete=delete) == [(0, _expected(names), '')]
    assert agent.files() == ({} if delete else {name: FILES[name] for name in names})


@pytest.mark.parametrize('names', [['missing.txt'], ['missing.txt', 'note.txt'], ['note.txt', 'missing.txt', 'two words.txt'], ['two words.txt', 'note.txt\necho without']],
                         ids=['only one', 'the first', 'the second', 'two lines'])
async def test_step_with_a_missing_file_does_not_run_and_says_so(server, names):
    """It names the file. The files that were there are deleted, and the next step runs. The error is not the output, in which
    core looks for facts"""
    agent = await server.agent()
    [(status, output, error), after] = await server.run(agent, ('echo without', names), ('echo after', []))
    [missing] = [name for name in names if name not in FILES]
    assert (status, output) == (1, '') and 'did not run' in error and (missing in error or repr(missing) in error)
    assert after == (0, 'after', '') and agent.files() == {} and 'echo without' not in agent.lines


class _AgentOfAnOlderVersion(_Agent):
    """It says that all is well before it has looked for the file, and even if no file is named"""

    async def fetch(self, name):
        if name:
            asyncio.get_running_loop().call_later(0.5, lambda: (self.folder / name).write_bytes(b'whatever the server answers'))
        return 0, 'I have begun'


class _AgentWithoutCommandsForFiles(_Agent):
    def __init__(self, *args):
        super().__init__(*args)
        self.own = {}


@pytest.mark.parametrize('kind, says', [(_AgentOfAnOlderVersion, 'Start it again'), (_AgentWithoutCommandsForFiles, 'note.txt')])
async def test_agent_that_cannot_confirm_a_file_runs_only_steps_without_files(server, kind, says):
    agent = await server.agent(kind)
    [before, (status, output, error), after] = await server.run(agent, ('echo before', []), ('echo without', ['note.txt']), ('echo after', []))
    assert (before, after) == ((0, 'before', ''), (0, 'after', ''))
    assert (status, output) == (1, '') and 'did not run' in error and says in error
    assert 'echo without' not in agent.lines and agent.files() == {}


async def test_file_is_deleted_in_the_folder_that_it_was_fetched_to(server):
    """The step changes the folder of the agent, and a file of the user has the same name there"""
    agent = await server.agent()
    first = agent.folder
    (first / 'other').mkdir()
    (first / 'other' / 'note.txt').write_bytes(b'of the user')
    assert await server.run(agent, ('cd other', ['note.txt'])) == [(0, '', '')]
    assert agent.folder == first / 'other' and agent.files() == {'note.txt': b'of the user'}
    assert not (first / 'note.txt').exists()


async def test_typed_command_waits_until_the_step_with_its_files_is_done(server):
    """What a user types while a file is on its way can change the folder, and the step would not find its file"""
    agent = await server.agent(_SlowAgent)
    (agent.folder / 'other').mkdir()
    links = await server.plan(agent, (_content(['note.txt']), ['note.txt']))
    await server.until(lambda: '%s note.txt' % FETCH in agent.lines)
    [session] = server.contact.tcp_handler.sessions
    assert (await asyncio.wait_for(server.contact.tcp_handler.send(str(session.id), 'cd other'), LIMIT))[0] == 0
    await server.until(lambda: links[0].finish)
    assert server.shown(links[0]) == (0, _expected(['note.txt']), '')
    assert agent.lines[-1] == 'cd other'


async def test_step_goes_on_to_its_end_when_its_caller_stops_waiting(server):
    """Else the next command gets an answer that belongs to the step, and a file of the step stays"""
    agent = await server.agent(_SlowAgent)
    [session] = server.contact.tcp_handler.sessions
    step = Instruction(id='step', command=BaseWorld.encode_string('echo step'), executor='sh', payloads=['note.txt'])
    caller = asyncio.ensure_future(server.contact.tcp_handler.send_step(session, step))
    await server.until(lambda: '%s note.txt' % FETCH in agent.lines)
    caller.cancel()
    status, _, output, _ = await asyncio.wait_for(server.contact.tcp_handler.send(str(session.id), 'echo next'), LIMIT)
    assert caller.cancelled() and (status, output.strip()) == (0, 'next')
    assert 'echo step' in agent.lines and agent.files() == {}


@pytest.mark.parametrize('at', [FETCH, 'echo', DELETE])
async def test_step_has_a_result_when_the_agent_goes_with_its_files(server, caplog, at):
    class Leaving(_Agent):
        async def serve(self):
            while line := (await self.reader.readline()).decode().strip(' '):
                self.lines.append(line.strip())
                if line.startswith(at + ' '):
                    return self.writer.close()
                self.writer.write(json.dumps(dict(response='good', status=int(line.strip() == FETCH), pwd=str(self.folder))).encode())

    other, agent = await server.agent(), await server.agent(Leaving)
    [(status, output, error)] = await server.run(agent, ('echo with', ['note.txt', 'script.sh']))
    assert (status, output) == (0, 'good') if at == DELETE else status == 1 and (output or error)
    assert sum(line.startswith(at) and line != FETCH for line in agent.lines) == 1
    assert len([record for record in caplog.records if record.levelname == 'ERROR']) == 1, 'the end of the connection is reported once'
    assert await server.run(other, ('echo other', ['note.txt'])) == [(0, 'other', '')]


async def test_nothing_is_sent_to_an_agent_that_has_gone(server):
    agent = await server.agent()
    [session] = server.contact.tcp_handler.sessions
    await agent.stop()
    await server.until(lambda: session.ended)
    sent, session.write_bytes = [], lambda line: sent.append(line)
    step = Instruction(id='step', command=BaseWorld.encode_string('echo without'), executor='sh', payloads=['note.txt'])
    status, output, error, _ = await asyncio.wait_for(server.contact.tcp_handler.send_step(session, step), LIMIT)
    assert (status, output, sent) == (1, '', []) and 'note.txt' in error
