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

import os

from collections import namedtuple
from urllib.parse import urlsplit

import asyncssh

from app.utility.base_world import BaseWorld

LOOPBACK_NAMES = ('localhost', '127.0.0.1', '::1')
ALL_ADDRESSES = ('0.0.0.0', '::')  # nosec

# The kind of host key the server makes for itself: every sandcat since 4.0 takes it, and it needs no SHA-1.
TEMPORARY_HOST_KEY = 'ecdsa-sha2-nistp256'
# The signatures by which the server proves its host key: all that the key can make, and the client chooses. Without this
# asyncssh leaves out RSA with SHA-1 (ssh-rsa), the only one that a 4.x agent takes from an RSA key. How clients sign in is
# another option of asyncssh, and stays at its default. A temporary second key would let those agents in too, but a client
# that remembers the keys of its servers could keep that one, and would refuse this server after its next start.
HOST_KEY_SIGNATURES = '*'

# What the tunnel leads to: the names a client may use for this server, the ports of the contacts that agents reach
# over TCP, and the address this server answers them at.
Contacts = namedtuple('Contacts', ['names', 'ports', 'address'])


class Tunnel(BaseWorld):
    """The SSH server through which agents can reach the contacts of this server. The contact service starts it; SSHServerTunnel serves each client."""

    def __init__(self, services):
        """Reads the account that agents sign in with from the configuration. The server starts to listen only with start().

        :param services: services of the server by name, handed to the server side of each client
        """
        self.name = 'ssh_tunneling'
        self.description = 'Accept tunneled SSH messages'
        self.log = self.create_logger('tunnel_ssh')
        self.services = services
        self._user_name = self.get_config('app.contact.tunnel.ssh.user_name')
        self._user_password = self.get_config('app.contact.tunnel.ssh.user_password')
        self._contacts = None

    async def start(self):
        """Let the SSH server listen at the address in app.contact.tunnel.ssh.socket. The contact service runs this in the background.

        If the host key of the settings cannot be read, a temporary one is made. An SSH server that does not start is only logged.
        """
        ssh_endpoint = self.get_config('app.contact.tunnel.ssh.socket')
        addr, port = ssh_endpoint.split(':')
        host_key_filename = self.get_config('app.contact.tunnel.ssh.host_key_file')
        host_key_filepath = os.path.join('conf', 'ssh_keys', host_key_filename)
        host_key_passphrase = self.get_config('app.contact.tunnel.ssh.host_key_passphrase')
        try:
            host_key = asyncssh.read_private_key(host_key_filepath, passphrase=host_key_passphrase)
        except Exception as e:
            self.log.warning('Generating temporary SSH private key. Was unable to use provided SSH private key: %s' % e)
            host_key = asyncssh.generate_private_key(TEMPORARY_HOST_KEY, comment='temporary key')
        try:
            self._contacts = self._read_contacts()
            # An agent signs in anew for each request and sends a result once, so none may be turned away because others
            # sign in at the same moment: no limit on them (None). asyncssh still ends a sign-in that takes too long.
            await asyncssh.create_server(self.server_factory, addr, int(port),
                                         server_host_keys=[host_key], server_host_key_algs=HOST_KEY_SIGNATURES,
                                         max_startups=None)
        except Exception as e:
            self.log.error('Error starting SSH server: %s' % e)

    def server_factory(self):
        """Make the SSHServerTunnel for a new client; asyncssh calls this for each connection."""
        return SSHServerTunnel(self.services, self._user_name, self._user_password, self._contacts)

    def _read_contacts(self):
        """Take the configuration -> the Contacts an agent may ask the tunnel for.

        An agent asks for 'localhost' if it was given one name for its server and for the tunnel, and for the name of
        its server if they differ. The port is that of its server: the web server, the address in app.contact.http
        when a proxy on this server stands in front of it, or the TCP contact.
        """
        host = (self.get_config('host') or ALL_ADDRESSES[0]).lower()
        endpoints = [(host, int(self.get_config('port')))]
        for setting in ('app.contact.http', 'app.contact.tcp'):
            if self.get_config(setting):
                endpoints.append(self._split_address(self.get_config(setting)))
        return Contacts(names={*LOOPBACK_NAMES, *(name for name, _ in endpoints if name)},
                        ports={port for _, port in endpoints},
                        address='localhost' if host in ALL_ADDRESSES else host)

    @staticmethod
    def _split_address(address):
        """Take 'https://server.example' or '0.0.0.0:7010' -> its host and port, by default the port of HTTP(S)."""
        parts = urlsplit(address if '://' in address else f'http://{address}')
        return parts.hostname, parts.port or (443 if parts.scheme == 'https' else 80)


class SSHServerTunnel(asyncssh.SSHServer):
    """The server side of one SSH client. The configured account signs in with its password and can then open
    connections through the tunnel to the agent contacts of this server; it gets no shell.

    asyncssh calls these methods and sets their names, parameters and the meaning of what they return.
    """

    def __init__(self, services, user_name, user_password, contacts):
        """Made by Tunnel.server_factory() for each client that connects.

        :param services: services of the server by name
        :param user_name: name of the only account that may sign in
        :param user_password: password of that account
        :param contacts: a Contacts tuple with the names, ports and address that the tunnel leads to
        """
        super().__init__()
        self.services = services
        self.log = BaseWorld.create_logger('ssh_server')
        self._account = (user_name, user_password)
        self._contacts = contacts
        self._conn = None
        self._client = None

    def password_auth_supported(self):
        return True

    def begin_auth(self, username):
        """Ask for a password, except from the configured account when its password is set to an empty text."""
        return (username, '') != self._account

    def validate_password(self, username, password):
        """True if username and password are those of the account in the settings, and the password is not empty."""
        return bool(password) and (username, password) == self._account

    def connection_requested(self, dest_host, dest_port, orig_host, orig_port):
        """Forward the connection if the client names this server and the port of an agent contact. It then goes to
        this server whatever the name stands for. The log leaves out the names the client sent."""
        names = {*self._contacts.names, self._conn.get_extra_info('sockname')[0]}
        own = dest_host.lower() in names
        if not own or dest_port not in self._contacts.ports:
            self.log.warning('SSH tunnel client %s was refused port %d of %s. The tunnel leads only to ports %s of this '
                             'server, named %s', self._client, dest_port, 'this server' if own else 'another host',
                             ', '.join(map(str, sorted(self._contacts.ports))), ', '.join(sorted(names)))
            return False
        self.log.debug('SSH tunnel client %s opens port %d of this server', self._client, dest_port)
        return self._conn.forward_connection(self._contacts.address, dest_port)

    def connection_made(self, conn):
        """Keep conn, the asyncssh connection of the client, and the address of the client for the log."""
        self._conn = conn
        self._client = conn.get_extra_info('peername')
        self.log.debug('SSH tunnel client %s connected', self._client)

    def connection_lost(self, exc):
        """Log that the client is gone. exc is the error that has ended the connection, or None if it was closed as usual."""
        if exc is None:
            self.log.debug('SSH tunnel client %s left', self._client)
        else:
            self.log.error('SSH tunnel client %s was cut off: %s', self._client, exc)
