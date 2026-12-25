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
import itertools
import logging
import re

from pathlib import Path
from unittest import mock

import pytest
import aiohttp
import asyncssh
import yaml

from rich.text import Text

from app.contacts.tunnels.tunnel_ssh import Contacts, SSHServerTunnel
from app.contacts.tunnels.tunnel_ssh import Tunnel as SshTunnel
from app.utility.base_world import BaseWorld
from tests.contacts.contact_settings import AGENTS_AT_ONCE, free_port

USER = 'sandcat'
PASSWORD = 's4ndc4t!'
CONFIGURED_PASSWORDS = {'text': PASSWORD, 'empty': '', 'missing': None, 'number': 1234}
TRIED_USERS = [USER, 'SANDCAT', 'sandcat ', 'root', '', 'None']
TRIED_PASSWORDS = [PASSWORD, 'S4NDC4T!', 'wrong', '', ' ', 'None', '1234', 'p\u00e4ss', None]


@pytest.fixture(scope='session')
def ssh_contact_base_world():
    BaseWorld.apply_config(name='main', config={'app.contact.tunnel.ssh.user_name': 'sandcat',
                                                'app.contact.tunnel.ssh.user_password': 's4ndc4t!',
                                                'app.contact.tunnel.ssh.socket': '0.0.0.0:8122',
                                                'host': '0.0.0.0',
                                                'port': 8888,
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


# What the sandcat agents of each release offer when they connect, read from the first message of the programs in the payloads
# folder of the sandcat plugin, as OpenSSH settings. Left out are certificates and DSA, which are no host keys of this server.
# An agent keeps its SSH library for as long as it is deployed, so an entry stays when the plugin gets a newer library.
AGENT_OFFERS = {
    '4.x': dict(KexAlgorithms='curve25519-sha256@libssh.org,ecdh-sha2-nistp256,ecdh-sha2-nistp384,ecdh-sha2-nistp521,'
                              'diffie-hellman-group14-sha1',
                HostKeyAlgorithms='ecdsa-sha2-nistp256,ecdsa-sha2-nistp384,ecdsa-sha2-nistp521,ssh-rsa,ssh-ed25519',
                Ciphers='aes128-gcm@openssh.com,chacha20-poly1305@openssh.com,aes128-ctr,aes192-ctr,aes256-ctr',
                MACs='hmac-sha2-256-etm@openssh.com,hmac-sha2-256,hmac-sha1,hmac-sha1-96'),
    '5.x': dict(KexAlgorithms='curve25519-sha256,curve25519-sha256@libssh.org,ecdh-sha2-nistp256,ecdh-sha2-nistp384,'
                              'ecdh-sha2-nistp521,diffie-hellman-group14-sha256,diffie-hellman-group14-sha1',
                HostKeyAlgorithms='ecdsa-sha2-nistp256,ecdsa-sha2-nistp384,ecdsa-sha2-nistp521,rsa-sha2-256,rsa-sha2-512,'
                                  'ssh-rsa,ssh-ed25519',
                Ciphers='aes128-gcm@openssh.com,aes256-gcm@openssh.com,chacha20-poly1305@openssh.com,aes128-ctr,'
                        'aes192-ctr,aes256-ctr',
                MACs='hmac-sha2-256-etm@openssh.com,hmac-sha2-512-etm@openssh.com,hmac-sha2-256,hmac-sha2-512,hmac-sha1,'
                     'hmac-sha1-96')}
AGENT_OFFERS['since June 2025'] = dict(AGENT_OFFERS['5.x'], KexAlgorithms='mlkem768x25519-sha256,%s' %
                                       AGENT_OFFERS['5.x']['KexAlgorithms'])
TEMPORARY = 'temporary'  # the key the server makes for itself when none is configured
HOST_KEYS = [TEMPORARY, *AGENT_OFFERS['4.x']['HostKeyAlgorithms'].split(',')]


class TestAgentsOfEveryRelease:
    """An agent that is deployed stays as it is when the server gets a newer SSH library."""

    @pytest.fixture
    async def tunnel_port(self, tmp_path, monkeypatch):
        """Starts the tunnel as the server does, with a host key of the kind asked for, and stops it."""
        opened = []
        create_server = asyncssh.create_server

        async def note(*args, **options):
            opened.append(await create_server(*args, **options))

        async def start(host_key):
            port = free_port()
            folder = tmp_path / 'conf' / 'ssh_keys'
            folder.mkdir(parents=True)
            if host_key != TEMPORARY:
                asyncssh.generate_private_key(host_key).write_private_key(folder / 'host_key')
            settings = {**DEFAULT_CONFIG, 'app.contact.tunnel.ssh.socket': '127.0.0.1:%d' % port,
                        'app.contact.tunnel.ssh.host_key_file': 'host_key',
                        'app.contact.tunnel.ssh.host_key_passphrase': None}
            monkeypatch.setitem(BaseWorld._app_configuration, 'main', settings)
            await SshTunnel({}).start()
            assert opened, 'the tunnel did not start'
            return port

        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr(asyncssh, 'create_server', note)
        yield start
        for server in opened:
            server.close()

    @pytest.fixture
    def sign_in(self, tmp_path):
        """Signs in as a client that offers only what it is told to. What asyncssh itself does not know is left out."""
        numbers = itertools.count()

        async def connect(port, offer):
            settings = tmp_path / f'client_{next(numbers)}'
            settings.write_text('\n'.join(' '.join(line) for line in offer.items()))
            try:
                await _sign_in(port, config=[settings])
            except (asyncssh.Error, OSError, ValueError) as e:
                return repr(e)
            return 'let in'
        return connect

    @pytest.mark.parametrize('host_key', HOST_KEYS)
    async def test_all_are_let_in_at_the_same_moment(self, tunnel_port, sign_in, host_key):
        port = await tunnel_port(host_key)
        releases = list(itertools.islice(itertools.cycle(AGENT_OFFERS), AGENTS_AT_ONCE))
        outcomes = await asyncio.gather(*(sign_in(port, AGENT_OFFERS[release]) for release in releases))
        turned_away = {pair for pair in zip(releases, outcomes) if pair[1] != 'let in'}
        assert not turned_away

    async def test_temporary_host_key_needs_no_sha1(self, tunnel_port, sign_in):
        port = await tunnel_port(TEMPORARY)
        assert 'No matching host key algorithm' in await sign_in(port, dict(HostKeyAlgorithms='ssh-rsa'))

    @pytest.mark.parametrize('host_key', HOST_KEYS[1:])
    async def test_configured_host_key_is_the_only_one_shown(self, tunnel_port, sign_in, host_key):
        """A client that remembers the keys of its servers must not get one that is gone after the next start."""
        port = await tunnel_port(host_key)
        others = ','.join(kind for kind in HOST_KEYS[1:] if kind != host_key)
        assert 'No matching host key algorithm' in await sign_in(port, dict(HostKeyAlgorithms=others))
        assert await sign_in(port, dict(HostKeyAlgorithms=host_key)) == 'let in'


@pytest.fixture(scope='module')
def ssh_key():
    return asyncssh.generate_private_key('ssh-ed25519')


@pytest.fixture
async def ssh_server(ssh_key, echo_port):
    """Starts SSH servers on free local ports that hand each connection to a SSHServerTunnel, and stops them. The
    echo service takes the place of the agent contacts."""
    servers = []

    async def start(password=PASSWORD):
        contacts = Contacts(names={'localhost', 'caldera.example'}, ports={echo_port}, address='localhost')
        server = await asyncssh.create_server(lambda: SSHServerTunnel({}, USER, password, contacts), '127.0.0.1', 0,
                                              server_host_keys=[ssh_key])
        servers.append(server)
        return server.get_port()

    yield start
    for server in servers:
        server.close()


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
                            agent_path=None, **{'client_keys': None, 'config': None, **options})


async def _sign_in(port, **login):
    async with _connect(port, **login):
        pass


async def _echo_through_tunnel(conn, echo_port, host='localhost'):
    reader, writer = await conn.open_connection(host, echo_port)
    writer.write(b'hello')
    return await reader.readexactly(5)


class TestSshServerTunnel:
    @pytest.mark.parametrize('configured', CONFIGURED_PASSWORDS.values(), ids=CONFIGURED_PASSWORDS)
    def test_only_the_configured_account_signs_in(self, configured):
        server = SSHServerTunnel({}, USER, configured, None)
        for username in TRIED_USERS:
            needs_password = server.begin_auth(username)
            assert bool(needs_password) is not (username == USER and configured == ''), username
            for password in TRIED_PASSWORDS:
                accepted = username == USER and bool(password) and password == configured
                assert bool(server.validate_password(username, password)) is accepted, (username, password)

    def test_missing_account_refuses_everyone(self):
        server = SSHServerTunnel({}, None, None, None)
        for username in TRIED_USERS:
            assert server.begin_auth(username)
            assert not any(server.validate_password(username, password) for password in TRIED_PASSWORDS)

    @pytest.mark.parametrize('method', ['password', 'keyboard-interactive'])
    async def test_signed_in_client_reaches_a_service_through_the_tunnel(self, ssh_server, echo_port, method):
        async with _connect(await ssh_server(), preferred_auth=method) as conn:
            assert await _echo_through_tunnel(conn, echo_port) == b'hello'

    @pytest.mark.parametrize('host', ['localhost', 'LOCALHOST', 'caldera.example', '127.0.0.1'])
    async def test_every_name_of_the_server_leads_to_the_server_itself(self, ssh_server, echo_port, host):
        """caldera.example resolves nowhere and 127.0.0.1 is only the address the client connected to."""
        async with _connect(await ssh_server()) as conn:
            assert await _echo_through_tunnel(conn, echo_port, host) == b'hello'

    async def test_other_ports_and_hosts_are_refused(self, ssh_server, echo_port):
        port = await ssh_server()
        async with _connect(port) as conn:
            for host, number in [('localhost', port), ('localhost', 0), ('caldera.example', port),
                                 ('other.example', echo_port), ('0.0.0.0', echo_port), ('', echo_port)]:
                with pytest.raises(asyncssh.ChannelOpenError, match='Connection refused'):
                    await conn.open_connection(host, number)
            assert await _echo_through_tunnel(conn, echo_port) == b'hello'

    @pytest.mark.parametrize('host', ['[/x]', '[red]', 'a\nb', '\x1b[2J', '\u202e', 'x' * 5000],
                             ids=['closing-tag', 'tag', 'new-line', 'escape-code', 'text-direction', 'long'])
    async def test_refusal_is_logged_without_the_name_asked_for(self, ssh_server, caplog, host):
        """The line in the log has only what the server knows itself."""
        async with _connect(await ssh_server()) as conn:
            with caplog.at_level(logging.DEBUG, logger='ssh_server'), \
                    pytest.raises(asyncssh.ChannelOpenError, match='Connection refused'):
                await conn.open_connection(host, 22)
        refusal, = [record.getMessage() for record in caplog.records if record.levelno == logging.WARNING]
        assert 'refused port 22 of another host' in refusal
        assert host not in refusal
        assert Text.from_markup(refusal).plain == refusal

    async def test_signed_in_client_gets_no_shell(self, ssh_server):
        async with _connect(await ssh_server()) as conn:
            with pytest.raises(asyncssh.ChannelOpenError):
                await conn.run('whoami')

    @pytest.mark.parametrize('login', [dict(password='wrong'), dict(password=''), dict(username='root'),
                                       dict(username='root', password=''), dict(password=None),
                                       dict(password='wrong', preferred_auth='keyboard-interactive')],
                             ids=['wrong-password', 'empty-password', 'wrong-user', 'wrong-user-empty-password',
                                  'no-password', 'wrong-password-at-a-prompt'])
    @pytest.mark.parametrize('configured', [PASSWORD, None], ids=['password', 'no-password-configured'])
    async def test_wrong_login_is_refused(self, ssh_server, configured, login):
        with pytest.raises(asyncssh.PermissionDenied):
            await _sign_in(await ssh_server(configured), **login)

    async def test_key_login_is_refused(self, ssh_server, ssh_key):
        with pytest.raises(asyncssh.PermissionDenied):
            await _sign_in(await ssh_server(), password=None, client_keys=[ssh_key])

    async def test_empty_configured_password_opens_only_the_configured_account(self, ssh_server, echo_port):
        port = await ssh_server('')
        async with _connect(port, password=None) as conn:
            assert await _echo_through_tunnel(conn, echo_port) == b'hello'
        with pytest.raises(asyncssh.PermissionDenied):
            await _sign_in(port, username='root', password='')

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
            SSHServerTunnel({}, USER, PASSWORD, None).connection_lost(error)
        assert [record.levelno for record in caplog.records] == [level]
        assert str(error or '') in caplog.text


DEFAULT_CONFIG = yaml.safe_load((Path(__file__).parents[2] / 'conf' / 'default.yml').read_text())
AGENT_CONTACTS = ('port', 'app.contact.http', 'app.contact.tcp')  # the contacts agents reach over TCP


@pytest.fixture
def tunnel_side(monkeypatch):
    """Takes settings that differ from conf/default.yml -> the server side of a tunnel client under them."""
    async def start(**settings):
        monkeypatch.setitem(BaseWorld._app_configuration, 'main', {**DEFAULT_CONFIG, **settings})
        tunnel = SshTunnel({})
        with mock.patch.object(asyncssh, 'create_server') as create_server, \
                mock.patch.object(asyncssh, 'read_private_key'):
            await tunnel.start()
        create_server.assert_called_once()
        side = tunnel.server_factory()
        conn = mock.Mock()
        conn.get_extra_info.side_effect = dict(sockname=('192.0.2.7', 8022), peername=('192.0.2.9', 50000)).get
        conn.forward_connection.side_effect = lambda host, port: (host, port)
        side.connection_made(conn)
        return side
    return start


def _asked_by_sandcat(server, tunnel):
    """Takes sandcat's -server and -tunnelAddr -> the host and port it asks the tunnel for, as ssh_tunnel.go and
    tunnel.go in plugins/sandcat/gocat/contact work them out."""
    protocol, address = server.split('://')
    host, _, port = address.partition(':')
    tunnel_host = host if tunnel.isdigit() else tunnel.split(':')[0]
    return 'localhost' if tunnel_host == host else host, int(port or dict(http=80, https=443)[protocol])


class TestTunnelContacts:
    @pytest.mark.parametrize('settings, server, tunnel, leads_to', [
        ({}, 'http://192.0.2.7:8888', '8022', ('localhost', 8888)),
        ({}, 'http://caldera.example:8888', '8022', ('localhost', 8888)),
        ({}, 'http://caldera.example:8888', 'caldera.example:8022', ('localhost', 8888)),
        ({}, 'http://192.0.2.7:8888', 'caldera.example:8022', ('localhost', 8888)),
        ({}, 'http://0.0.0.0:8888', '127.0.0.1:8022', ('localhost', 8888)),
        ({'app.contact.http': 'http://Caldera.example:8888'}, 'http://caldera.example:8888', '192.0.2.7:8022',
         ('localhost', 8888)),
        ({'port': 9000}, 'http://192.0.2.7:9000', '8022', ('localhost', 9000)),
        ({'host': '192.0.2.8', 'port': 9000}, 'http://192.0.2.8:9000', '8022', ('192.0.2.8', 9000)),
        ({'host': '192.0.2.8'}, 'http://192.0.2.8:8888', '192.0.2.7:8022', ('192.0.2.8', 8888)),
        ({'host': '127.0.0.1'}, 'http://caldera.example:8888', '8022', ('127.0.0.1', 8888)),
        ({'app.contact.http': 'https://caldera.example:8443'}, 'https://caldera.example:8443', '8022',
         ('localhost', 8443)),
        ({'app.contact.http': 'https://caldera.example'}, 'https://caldera.example', '8022', ('localhost', 443)),
        ({'app.contact.http': 'caldera.example:80/'}, 'http://caldera.example', '192.0.2.7:8022', ('localhost', 80)),
    ])
    async def test_agent_reaches_its_server(self, tunnel_side, settings, server, tunnel, leads_to):
        side = await tunnel_side(**settings)
        assert side.connection_requested(*_asked_by_sandcat(server, tunnel), '0.0.0.0', 0) == leads_to

    async def test_only_agent_contacts_are_reached(self, tunnel_side):
        """Checks every port that conf/default.yml names."""
        side = await tunnel_side()
        ports = {setting: int(re.search(r'(\d+)$', str(value)).group(1)) for setting, value in DEFAULT_CONFIG.items()
                 if re.search(r':\d+$', str(value)) or setting.split('.')[-1] == 'port'}
        assert set(AGENT_CONTACTS) < set(ports)
        reached = {setting for setting, port in ports.items()
                   if side.connection_requested('localhost', port, '0.0.0.0', 0)}
        assert reached == set(AGENT_CONTACTS)

    @pytest.mark.parametrize('missing', ['host', 'app.contact.http', 'app.contact.tcp'])
    async def test_missing_setting_leaves_the_web_server_reachable(self, tunnel_side, missing):
        side = await tunnel_side(**{missing: None})
        assert side.connection_requested('localhost', 8888, '0.0.0.0', 0) == ('localhost', 8888)
