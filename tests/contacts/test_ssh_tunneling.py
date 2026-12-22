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
import logging

import pytest
import aiohttp
import asyncssh

from app.contacts.tunnels.tunnel_ssh import SSHServerTunnel
from app.contacts.tunnels.tunnel_ssh import Tunnel as SshTunnel
from app.utility.base_world import BaseWorld

USER = 'sandcat'
PASSWORD = 's4ndc4t!'
CONFIGURED_PASSWORDS = {'text': PASSWORD, 'empty': '', 'missing': None, 'number': 1234}
TRIED_USERS = [USER, 'SANDCAT', 'sandcat ', 'root', '', 'None']
TRIED_PASSWORDS = [PASSWORD, 'S4NDC4T!', 'wrong', '', ' ', 'None', '1234', 'p\u00e4ss']


@pytest.fixture(scope='session')
def ssh_contact_base_world():
    BaseWorld.apply_config(name='main', config={'app.contact.tunnel.ssh.user_name': 'sandcat',
                                                'app.contact.tunnel.ssh.user_password': 's4ndc4t!',
                                                'app.contact.tunnel.ssh.socket': '0.0.0.0:8122',
                                                'app.contact.tunnel.ssh.host_key_file': 'REPLACE_WITH_KEY_FILE_PATH,',
                                                'app.contact.tunnel.ssh.host_key_passphrase': 'REPLACE_WITH_KEY_FILE_PASSPHRASE',
                                                'plugins': ['sandcat', 'stockpile'],
                                                'crypt_salt': 'BLAH',
                                                'api_key': 'ADMIN123',
                                                'encryption_key': 'ADMIN123',
                                                'exfil_dir': '/tmp'})
    BaseWorld.apply_config(name='agents', config={'sleep_max': 5,
                                                  'sleep_min': 5,
                                                  'untrusted_timer': 90,
                                                  'watchdog': 0,
                                                  'implant_name': 'splunkd',
                                                  'bootstrap_abilities': [
                                                      '43b3754c-def4-4699-a673-1d85648fda6a'
                                                  ]})


@pytest.fixture
def ssh_contact(app_svc, contact_svc, data_svc, file_svc, obfuscator):
    services = app_svc.get_services()
    return SshTunnel(services)


@pytest.mark.usefixtures(
    'ssh_contact_base_world'
)
class TestContactSsh:
    @staticmethod
    async def web_request(url):
        async with aiohttp.ClientSession() as session:
            async with session.get(url) as resp:
                print(resp.status)
                print(await resp.text())

    async def test_tunnel(self, ssh_contact):
        await ssh_contact.start()
        conn = await asyncssh.connect('127.0.0.1', port=8122, known_hosts=None, username='sandcat',
                                      password='s4ndc4t!', config=None)
        assert conn and conn.get_extra_info('username') == 'sandcat'
        listener = await conn.forward_local_port('', 61234, 'localhost', 8888)
        assert listener and listener.get_port() == 61234
        listener.close()


@pytest.fixture(scope='module')
def ssh_key():
    return asyncssh.generate_private_key('ssh-ed25519')


@pytest.fixture
async def ssh_server(ssh_key):
    """Starts SSH servers on free local ports that hand each connection to a SSHServerTunnel, and stops them."""
    servers = []

    async def start(password=PASSWORD):
        server = await asyncssh.create_server(lambda: SSHServerTunnel({}, USER, password), '127.0.0.1', 0,
                                              server_host_keys=[ssh_key])
        servers.append(server)
        return server.get_port()

    yield start
    for server in servers:
        server.close()
        await server.wait_closed()


@pytest.fixture
async def echo_port():
    """A service behind the tunnel that sends back what it receives."""
    async def echo(reader, writer):
        writer.write(await reader.readexactly(5))
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(echo, '127.0.0.1', 0)
    yield server.sockets[0].getsockname()[1]
    server.close()


def _connect(port, username=USER, password=PASSWORD, **options):
    return asyncssh.connect('127.0.0.1', port=port, username=username, password=password, known_hosts=None,
                            config=None, agent_path=None, **{'client_keys': None, **options})


async def _echo_through_tunnel(conn, echo_port):
    reader, writer = await conn.open_connection('127.0.0.1', echo_port)
    writer.write(b'hello')
    return await reader.readexactly(5)


class TestSshServerTunnel:
    @pytest.mark.parametrize('configured', CONFIGURED_PASSWORDS.values(), ids=CONFIGURED_PASSWORDS)
    def test_only_the_configured_account_signs_in(self, configured):
        server = SSHServerTunnel({}, USER, configured)
        for username in TRIED_USERS:
            needs_password = server.begin_auth(username)
            assert bool(needs_password) is not (username == USER and configured == ''), username
            for password in TRIED_PASSWORDS:
                accepted = username == USER and password != '' and password == configured
                assert bool(server.validate_password(username, password)) is accepted, (username, password)

    def test_missing_account_refuses_everyone(self):
        server = SSHServerTunnel({}, None, None)
        for username in TRIED_USERS:
            assert server.begin_auth(username)
            assert not any(server.validate_password(username, password) for password in TRIED_PASSWORDS)

    def test_password_is_the_only_way_to_sign_in(self):
        server = SSHServerTunnel({}, USER, PASSWORD)
        assert server.password_auth_supported()
        assert not server.public_key_auth_supported()
        assert not server.host_based_auth_supported()
        assert not server.kbdint_auth_supported()

    async def test_signed_in_client_reaches_a_service_through_the_tunnel(self, ssh_server, echo_port):
        async with _connect(await ssh_server()) as conn:
            assert await _echo_through_tunnel(conn, echo_port) == b'hello'

    async def test_signed_in_client_gets_no_shell(self, ssh_server):
        async with _connect(await ssh_server()) as conn:
            with pytest.raises(asyncssh.ChannelOpenError):
                await conn.run('whoami')

    @pytest.mark.parametrize('login', [dict(password='wrong'), dict(password=''), dict(username='root'),
                                       dict(username='root', password=''), dict(password=None)],
                             ids=['wrong-password', 'empty-password', 'wrong-user', 'wrong-user-empty-password',
                                  'no-password'])
    @pytest.mark.parametrize('configured', [PASSWORD, None], ids=['password', 'no-password-configured'])
    async def test_wrong_login_is_refused(self, ssh_server, configured, login):
        with pytest.raises(asyncssh.PermissionDenied):
            await _connect(await ssh_server(configured), **login)

    async def test_key_login_is_refused(self, ssh_server, ssh_key):
        with pytest.raises(asyncssh.PermissionDenied):
            await _connect(await ssh_server(), password=None, client_keys=[ssh_key])

    async def test_empty_configured_password_opens_only_the_configured_account(self, ssh_server, echo_port):
        port = await ssh_server('')
        async with _connect(port, password=None) as conn:
            assert await _echo_through_tunnel(conn, echo_port) == b'hello'
        with pytest.raises(asyncssh.PermissionDenied):
            await _connect(port, username='root', password='')

    @pytest.mark.parametrize('data', [b'', b'GET / HTTP/1.1\r\n\r\n', b'SSH-2.0-cut', b'\x00' * 5000],
                             ids=['nothing', 'http', 'cut-off', 'zeros'])
    async def test_broken_connection_leaves_the_server_running(self, ssh_server, echo_port, data):
        port = await ssh_server()
        _, writer = await asyncio.open_connection('127.0.0.1', port)
        writer.write(data)
        writer.close()

        async with _connect(port) as conn:
            assert await _echo_through_tunnel(conn, echo_port) == b'hello'

    @pytest.mark.parametrize('error, level', [(None, logging.DEBUG), (ConnectionResetError('reset'), logging.ERROR),
                                              (asyncssh.ConnectionLost('Connection lost'), logging.ERROR)],
                             ids=['clean', 'reset', 'lost'])
    def test_only_a_broken_connection_is_logged_as_an_error(self, caplog, error, level):
        with caplog.at_level(logging.DEBUG, logger='ssh_server'):
            SSHServerTunnel({}, USER, PASSWORD).connection_lost(error)
        assert [record.levelno for record in caplog.records] == [level]
        assert str(error or '') in caplog.text
