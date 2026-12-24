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

import aioftp
import contextlib
import pytest
import json
import logging
import os
import shutil
from pathlib import Path
from unittest import mock

from app.contacts import contact_ftp
from app.objects.c_agent import Agent
from app.utility.base_world import BaseWorld
from tests.contacts.contact_settings import LocalSettings

beacon_profile = {'architecture': 'amd64',
                  'contact': 'ftp',
                  'paw': '8924',
                  'exe_name': 'sandcat.exe',
                  'executors': ['cmd', 'psh'],
                  'group': 'red',
                  'host': 'testhost',
                  'location': 'C:\\sandcat.exe',
                  'pid': 1234,
                  'platform': 'windows',
                  'ppid': 123,
                  'privilege': 'User',
                  'username': 'testuser'
                  }


@pytest.fixture(scope='session')
def base_world():
    BaseWorld.clear_config()
    BaseWorld.apply_config(name='main', config={'app.contact.ftp.host': '0.0.0.0',
                                                'app.contact.ftp.port': '2222',
                                                'app.contact.ftp.pword': 'caldera',
                                                'app.contact.ftp.server.dir': 'ftp_dir_testing',
                                                'app.contact.ftp.user': 'caldera_user',
                                                'plugins': ['sandcat', 'stockpile'],
                                                'crypt_salt': 'BLAH',
                                                'api_key': 'ADMIN123',
                                                'encryption_key': 'ADMIN123'})
    BaseWorld.apply_config(name='agents', config={'sleep_max': 5,
                                                  'sleep_min': 5,
                                                  'untrusted_timer': 90,
                                                  'watchdog': 0,
                                                  'implant_name': 'splunkd',
                                                  'bootstrap_abilities': [
                                                      '43b3754c-def4-4699-a673-1d85648fda6a'
                                                  ]})
    yield BaseWorld
    BaseWorld.clear_config()


@pytest.fixture
async def ftp_c2(app_svc, base_world, contact_svc, data_svc, file_svc, obfuscator):
    services = app_svc.get_services()
    ftp_c2 = contact_ftp.Contact(services)
    return ftp_c2


@pytest.fixture
def ftp_c2_my_server(ftp_c2):
    ftp_c2.set_up_server()
    return ftp_c2.server


class TestFtpServer:
    @staticmethod
    def test_server_setup(ftp_c2):
        assert ftp_c2.name == 'ftp'
        assert ftp_c2.description == 'Accept agent beacons through ftp'
        assert ftp_c2.host == '0.0.0.0'
        assert ftp_c2.port == '2222'
        assert ftp_c2.directory == 'ftp_dir_testing'
        assert ftp_c2.user == 'caldera_user'
        assert ftp_c2.pword == 'caldera'
        assert ftp_c2.server is None

    @staticmethod
    def test_set_up_server(ftp_c2):
        ftp_c2.set_up_server()
        assert ftp_c2.server is not None

    @staticmethod
    def test_my_server_setup(ftp_c2_my_server):
        assert ftp_c2_my_server.host == '0.0.0.0'
        assert ftp_c2_my_server.port == '2222'
        assert ftp_c2_my_server.login == 'caldera_user'
        assert ftp_c2_my_server.pword == 'caldera'
        assert ftp_c2_my_server.ftp_server_dir == os.path.join(os.getcwd(), 'ftp_dir_testing')
        assert os.path.exists(ftp_c2_my_server.ftp_server_dir)
        shutil.rmtree(ftp_c2_my_server.ftp_server_dir)


@pytest.fixture
def ftp_handler(tmp_path):
    return contact_ftp.FtpHandler((), None, None, logging.getLogger('test_contact_ftp'), '127.0.0.1', 2222,
                                  'caldera_user', 'caldera', str(tmp_path / 'ftp_root'))


def _files_under(path):
    return sorted(str(p.relative_to(path)) for p in path.rglob('*'))


class TestFtpHandlerFiles:
    @staticmethod
    def test_write_file_writes_into_agent_directory(ftp_handler, tmp_path):
        ftp_handler.write_file('agent1', 'Response.txt', b'contents')
        written = tmp_path / 'ftp_root' / 'agent1' / 'Response.txt'
        assert written.read_bytes() == b'contents'
        assert _files_under(tmp_path) == ['ftp_root', 'ftp_root/agent1', 'ftp_root/agent1/Response.txt']

    @staticmethod
    def test_write_file_refuses_names_that_are_not_plain_file_names(ftp_handler, tmp_path):
        not_plain = ['', '.', '..', '../other', 'a/b', 'a\\b', 'a\x00b', str(tmp_path / 'other'), None, 7]
        for name in not_plain:
            ftp_handler.write_file(name, 'Response.txt', b'contents')
            ftp_handler.write_file('agent1', name, b'contents')
        assert _files_under(tmp_path) == ['ftp_root']

    @staticmethod
    def test_write_file_stays_in_agent_directory_through_links(ftp_handler, tmp_path):
        other = tmp_path / 'other'
        other.mkdir()
        (tmp_path / 'ftp_root' / 'agent1').symlink_to(other, target_is_directory=True)
        (tmp_path / 'ftp_root' / 'agent2').mkdir()
        (tmp_path / 'ftp_root' / 'agent2' / 'Response.txt').symlink_to(other / 'Response.txt')
        ftp_handler.write_file('agent1', 'Response.txt', b'contents')
        ftp_handler.write_file('agent2', 'Response.txt', b'contents')
        assert list(other.iterdir()) == []

    @staticmethod
    async def test_payload_file_written_into_agent_directory(ftp_handler, tmp_path):
        ftp_handler.file_svc = mock.Mock()
        ftp_handler.file_svc.get_file = mock.AsyncMock(return_value=('sandcat.go', b'payload', 'sandcat.go'))
        request = json.dumps(dict(paw='agent1', file='sandcat.go')).encode()
        await ftp_handler.handle_agent_file(['', 'ftp_root', 'agent1', 'Payload.txt'], request)
        assert (tmp_path / 'ftp_root' / 'agent1' / 'sandcat.go').read_bytes() == b'payload'

    @staticmethod
    async def test_payload_file_not_written_for_names_that_are_not_plain(ftp_handler, tmp_path):
        ftp_handler.file_svc = mock.Mock()
        ftp_handler.file_svc.get_file = mock.AsyncMock(return_value=('sandcat.go', b'payload', 'sandcat.go'))
        requests = [dict(paw='agent1', file='../sandcat.go'),
                    dict(paw='agent1', file='other:../sandcat.go'),
                    dict(paw='../agent1', file='sandcat.go'),
                    dict(paw=str(tmp_path / 'other'), file='sandcat.go'),
                    dict(file='sandcat.go')]
        for request in requests:
            await ftp_handler.handle_agent_file(['', 'ftp_root', 'agent1', 'Payload.txt'],
                                                json.dumps(request).encode())
        assert _files_under(tmp_path) == ['ftp_root']

    @staticmethod
    async def test_an_error_while_a_file_is_received_is_logged(contact_svc, file_svc, tmp_path, monkeypatch, caplog):
        """The library logs it too, but the server switches the logs of its libraries off."""
        settings = LocalSettings()
        monkeypatch.chdir(tmp_path)
        monkeypatch.setitem(BaseWorld._app_configuration, 'main', settings)
        contact = contact_ftp.Contact(dict(contact_svc=contact_svc, file_svc=file_svc))
        await contact.start()
        folder = '/%s/agent1' % settings['app.contact.ftp.server.dir']
        with contextlib.suppress(ConnectionError):  # the library ends the connection
            async with aioftp.Client.context('127.0.0.1', settings['app.contact.ftp.port'], settings['app.contact.ftp.user'],
                                             settings['app.contact.ftp.pword']) as client:
                await client.make_directory(folder)
                async with client.upload_stream(folder + '/Alive.txt') as stream:
                    await stream.write(b'no JSON')
        await contact.stop()
        assert [record.getMessage().split(':')[0] for record in caplog.records if record.name == 'root' and record.levelno == logging.ERROR] == \
            ['Receiving the file Alive.txt over the ftp contact failed']


ROOT = Path(__file__).resolve().parents[2]
BLOCK = aioftp.DEFAULT_BLOCK_SIZE
EVERY_BYTE = bytes(range(256))


def _shipped_files():
    """The smallest file of every kind that core ships, the kinds found by their suffix: 'shipped .png' -> its bytes."""
    smallest = {}
    for folder in ('app', 'conf', 'static', 'templates'):
        for path in sorted((ROOT / folder).rglob('*.*')):
            if path.is_file() and path.suffix and path.suffix != '.pyc' and path.stat().st_size:
                smallest[path.suffix] = min(smallest.get(path.suffix, path), path, key=lambda p: p.stat().st_size)
    return {'shipped %s' % suffix: path.read_bytes() for suffix, path in smallest.items()}


CONTENTS = {
    **_shipped_files(),
    'empty': b'',
    'one byte': b'\x00',
    'every byte': EVERY_BYTE,
    'text': b'plain text',
    'line endings': b'unix\nwindows\r\nold mac\rno end',
    'accents in utf-8': 'h\u00e9llo \u4f60\u597d'.encode(),
    'accents in latin-1': 'h\u00e9llo'.encode('latin-1'),
    'text in utf-16': 'text'.encode('utf-16'),
    'text that looks like bytes': b"b'\\x00'",
    'one block less a byte': (EVERY_BYTE * BLOCK)[:BLOCK - 1],
    'one block': (EVERY_BYTE * BLOCK)[:BLOCK],
    'one block and a byte': (EVERY_BYTE * BLOCK)[:BLOCK + 1],
    'some blocks': (EVERY_BYTE * BLOCK)[:3 * BLOCK + 7],
}


class _FtpAgent:
    """What an agent does over FTP: it puts files into its own folder on the server and gets files from there."""

    def __init__(self, contact, client):
        self.client = client
        self.folder = '%s/%s' % (contact.home, 'agent1')

    async def put(self, name, contents):
        async with self.client.upload_stream('%s/%s' % (self.folder, name)) as stream:
            for start in range(0, len(contents), BLOCK):
                await stream.write(contents[start:start + BLOCK])

    async def get(self, name):
        async with self.client.download_stream('%s/%s' % (self.folder, name)) as stream:
            return b''.join([block async for block in stream.iter_by_block()])

    async def get_payload(self, name):
        await self.put('Payload.txt', json.dumps(dict(file=name, platform='linux', paw='agent1')).encode())
        return await self.get(name)


@pytest.fixture
async def ftp_contact(ftp_c2, tmp_path, monkeypatch):
    """The FTP contact, listening on a free port of this machine, with every folder it uses in the temporary folder."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setitem(BaseWorld._app_configuration['main'], 'exfil_dir', str(tmp_path / 'exfil'))
    (tmp_path / 'data' / 'payloads').mkdir(parents=True)
    ftp_c2.host, ftp_c2.port = '127.0.0.1', 0
    await ftp_c2.start()
    yield ftp_c2
    await ftp_c2.stop()


@pytest.fixture
async def ftp_agent(ftp_contact):
    async with aioftp.Client.context('127.0.0.1', ftp_contact.server.server_port, ftp_contact.user, ftp_contact.pword) as client:
        agent = _FtpAgent(ftp_contact, client)
        await client.make_directory(agent.folder)
        yield agent


def _same(received, sent):
    """Compares without printing whole files."""
    assert (len(received), received[:40]) == (len(sent), sent[:40])
    assert received == sent, 'the files differ after the first 40 bytes'


class TestFilesOverFtp:
    """A file has the same bytes after its way over FTP, whatever is in it and whichever way it goes."""

    @staticmethod
    def test_kinds_of_shipped_files_are_found():
        assert len(_shipped_files()) >= 8

    @staticmethod
    @pytest.mark.parametrize('kind', CONTENTS)
    async def test_payload_reaches_the_agent_unchanged(ftp_agent, kind):
        Path('data/payloads/file.bin').write_bytes(CONTENTS[kind])
        _same(await ftp_agent.get_payload('file.bin'), CONTENTS[kind])

    @staticmethod
    @pytest.mark.parametrize('kind', CONTENTS)
    async def test_upload_reaches_the_server_unchanged(ftp_agent, ftp_contact, kind):
        await ftp_agent.put('file.bin', CONTENTS[kind])
        _, stored = await ftp_contact.file_svc.read_file('file.bin', location=str(Path('exfil/agent1').resolve()))
        _same(stored, CONTENTS[kind])

    @staticmethod
    async def test_shorter_payload_replaces_a_longer_one(ftp_agent):
        for contents in (CONTENTS['some blocks'], CONTENTS['every byte'], CONTENTS['empty']):
            Path('data/payloads/file.bin').write_bytes(contents)
            _same(await ftp_agent.get_payload('file.bin'), contents)


class TestMessagesOverFtp:
    @staticmethod
    async def test_beacon_is_answered_in_json(ftp_agent, ftp_contact):
        agent = Agent(paw='agent1', sleep_min=5, sleep_max=5, watchdog=0, contact='ftp')
        agent.pending_contact = 'h\u00e9llo'
        instruction = mock.Mock(display=dict(command='echo \u4f60\u597d'))
        with mock.patch.object(ftp_contact.contact_svc, 'handle_heartbeat',
                               mock.AsyncMock(return_value=(agent, [instruction]))) as heartbeat:
            await ftp_agent.put('Alive.txt', json.dumps(dict(paw='agent1')).encode())
        heartbeat.assert_awaited_once_with(paw='agent1', contact='ftp')
        answer = json.loads(await ftp_agent.get('Response.txt'))
        assert [json.loads(i) for i in json.loads(answer.pop('instructions'))] == [instruction.display]
        assert answer == dict(paw='agent1', sleep=5, watchdog=0, new_contact='h\u00e9llo')

    @staticmethod
    async def test_results_reach_the_contact_service(ftp_agent, ftp_contact):
        message = dict(paw='agent1', results=[dict(id='1', output='', status='0', pid='1')])
        with mock.patch.object(ftp_contact.contact_svc, 'handle_heartbeat',
                               mock.AsyncMock(return_value=(None, []))) as heartbeat:
            await ftp_agent.put('Results.txt', json.dumps(message).encode())
        heartbeat.assert_awaited_once_with(contact='ftp', **message)
        assert not Path('exfil').exists()
