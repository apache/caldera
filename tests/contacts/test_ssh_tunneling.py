import asyncio

import pytest
import aiohttp
import asyncssh

from app.contacts.tunnels.tunnel_ssh import Tunnel as SshTunnel
from app.utility.base_world import BaseWorld

SANDCAT_4_HOST_KEY_ALGS = ['ecdsa-sha2-nistp256', 'ecdsa-sha2-nistp384', 'ecdsa-sha2-nistp521', 'ssh-rsa', 'ssh-ed25519']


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


@pytest.fixture
def tunnel_config(ssh_contact_base_world, unused_tcp_port, tmp_path, monkeypatch):
    settings = {'app.contact.tunnel.ssh.socket': f'127.0.0.1:{unused_tcp_port}',
                'app.contact.tunnel.ssh.host_key_file': 'host_key'}
    previous = {name: BaseWorld.get_config(name) for name in settings}
    for name, value in settings.items():
        BaseWorld.set_config('main', name, value)
    monkeypatch.chdir(tmp_path)
    yield unused_tcp_port
    for name, value in previous.items():
        BaseWorld.set_config('main', name, value)


def save_host_key(tmp_path, algorithm):
    folder = tmp_path / 'conf' / 'ssh_keys'
    folder.mkdir(parents=True)
    host_key = asyncssh.generate_private_key(algorithm)
    host_key.write_private_key(folder / 'host_key')
    return host_key


def connect(port, **options):
    return asyncssh.connect('127.0.0.1', port=port, known_hosts=None, username='sandcat', password='s4ndc4t!',
                            config=None, **options)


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

    @pytest.mark.parametrize('configured_key', [None, 'ssh-rsa', 'ssh-ed25519', 'ecdsa-sha2-nistp256'])
    async def test_agent_that_verifies_rsa_only_with_sha1_connects(self, tunnel_config, ssh_contact, tmp_path,
                                                                   configured_key):
        if configured_key:
            save_host_key(tmp_path, configured_key)
        await ssh_contact.start()
        async with connect(tunnel_config, server_host_key_algs=SANDCAT_4_HOST_KEY_ALGS) as conn:
            assert conn.get_extra_info('username') == 'sandcat'

    @pytest.mark.parametrize('configured_key', ['ssh-rsa', 'ssh-ed25519', 'ecdsa-sha2-nistp256'])
    async def test_client_sees_the_configured_host_key(self, tunnel_config, ssh_contact, tmp_path, configured_key):
        host_key = save_host_key(tmp_path, configured_key)
        await ssh_contact.start()
        async with connect(tunnel_config) as conn:
            assert conn.get_server_host_key() == host_key.convert_to_public()

    async def test_agents_that_log_in_together_all_connect(self, tunnel_config, ssh_contact):
        await ssh_contact.start()
        results = await asyncio.gather(*(connect(tunnel_config) for _ in range(60)), return_exceptions=True)
        refused = [result for result in results if isinstance(result, Exception)]
        for conn in results:
            if conn not in refused:
                conn.close()
        assert refused == []
