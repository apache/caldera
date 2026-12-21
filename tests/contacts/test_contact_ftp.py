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

import pytest
import json
import logging
import os
import shutil
from unittest import mock

from app.contacts import contact_ftp
from app.utility.base_world import BaseWorld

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
        ftp_handler.write_file('agent1', 'Response.txt', 'contents')
        written = tmp_path / 'ftp_root' / 'agent1' / 'Response.txt'
        assert written.read_text() == 'contents'
        assert _files_under(tmp_path) == ['ftp_root', 'ftp_root/agent1', 'ftp_root/agent1/Response.txt']

    @staticmethod
    def test_write_file_refuses_names_that_are_not_plain_file_names(ftp_handler, tmp_path):
        not_plain = ['', '.', '..', '../other', 'a/b', 'a\\b', 'a\x00b', str(tmp_path / 'other'), None, 7]
        for name in not_plain:
            ftp_handler.write_file(name, 'Response.txt', 'contents')
            ftp_handler.write_file('agent1', name, 'contents')
        assert _files_under(tmp_path) == ['ftp_root']

    @staticmethod
    def test_write_file_stays_in_agent_directory_through_links(ftp_handler, tmp_path):
        other = tmp_path / 'other'
        other.mkdir()
        (tmp_path / 'ftp_root' / 'agent1').symlink_to(other, target_is_directory=True)
        (tmp_path / 'ftp_root' / 'agent2').mkdir()
        (tmp_path / 'ftp_root' / 'agent2' / 'Response.txt').symlink_to(other / 'Response.txt')
        ftp_handler.write_file('agent1', 'Response.txt', 'contents')
        ftp_handler.write_file('agent2', 'Response.txt', 'contents')
        assert list(other.iterdir()) == []

    @staticmethod
    async def test_payload_file_written_into_agent_directory(ftp_handler, tmp_path):
        ftp_handler.file_svc = mock.Mock()
        ftp_handler.file_svc.get_file = mock.AsyncMock(return_value=('sandcat.go', b'payload', 'sandcat.go'))
        request = json.dumps(dict(paw='agent1', file='sandcat.go')).encode()
        await ftp_handler.handle_agent_file(['', 'ftp_root', 'agent1', 'Payload.txt'], request)
        assert (tmp_path / 'ftp_root' / 'agent1' / 'sandcat.go').read_text() == str(b'payload')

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
