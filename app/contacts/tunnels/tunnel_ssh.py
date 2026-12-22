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

import asyncssh

from app.utility.base_world import BaseWorld


class Tunnel(BaseWorld):
    def __init__(self, services):
        self.name = 'ssh_tunneling'
        self.description = 'Accept tunneled SSH messages'
        self.log = self.create_logger('tunnel_ssh')
        self.services = services
        self._user_name = self.get_config('app.contact.tunnel.ssh.user_name')
        self._user_password = self.get_config('app.contact.tunnel.ssh.user_password')

    async def start(self):
        ssh_endpoint = self.get_config('app.contact.tunnel.ssh.socket')
        addr, port = ssh_endpoint.split(':')
        host_key_filename = self.get_config('app.contact.tunnel.ssh.host_key_file')
        host_key_filepath = os.path.join('conf', 'ssh_keys', host_key_filename)
        host_key_passphrase = self.get_config('app.contact.tunnel.ssh.host_key_passphrase')
        try:
            host_key = asyncssh.read_private_key(host_key_filepath, passphrase=host_key_passphrase)
        except Exception:
            self.log.info('Generating temporary SSH private key. Was unable to use provided SSH private key')
            host_key = asyncssh.generate_private_key('ssh-rsa', comment='temporary key')
        try:
            await asyncssh.create_server(self.server_factory, addr, int(port),
                                         server_host_keys=[host_key])
        except Exception as e:
            self.log.error('Error starting SSH server: %s' % e)

    def server_factory(self):
        return SSHServerTunnel(self.services, self._user_name, self._user_password)


class SSHServerTunnel(asyncssh.SSHServer):
    """The server side of one SSH client. The configured account signs in with its password and can then open
    connections through the tunnel to any address this server reaches; it gets no shell.

    asyncssh calls these methods and sets their names, parameters and the meaning of what they return.
    """

    def __init__(self, services, user_name, user_password):
        super().__init__()
        self.services = services
        self.log = BaseWorld.create_logger('ssh_server')
        self._account = (user_name, user_password)
        self._client = None

    def password_auth_supported(self):
        return True

    def begin_auth(self, username):
        """Ask for a password, except from the configured account when its password is set to an empty text."""
        return (username, '') != self._account

    def validate_password(self, username, password):
        return bool(password) and (username, password) == self._account

    def connection_requested(self, dest_host, dest_port, orig_host, orig_port):
        """Let asyncssh forward the connection to the address the client names."""
        self.log.debug('SSH tunnel client %s opens %s:%s for %s:%s', self._client, dest_host, dest_port,
                       orig_host, orig_port)
        return True

    def connection_made(self, conn):
        self._client = conn.get_extra_info('peername')
        self.log.debug('SSH tunnel client %s connected', self._client)

    def connection_lost(self, exc):
        if exc is None:
            self.log.debug('SSH tunnel client %s left', self._client)
        else:
            self.log.error('SSH tunnel client %s was cut off: %s', self._client, exc)
