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

"""What the tests of all contacts share: the contacts themselves, and settings under which each may be started here."""

import glob
import os
import re
import socket

import pytest
import yaml

CONTACT_DIR = os.path.join(os.path.dirname(__file__), '..', '..', 'app', 'contacts')
SHIPPED_SETTINGS = os.path.join(os.path.dirname(__file__), '..', '..', 'conf', 'default.yml')
AGENTS_AT_ONCE = 40  # well above the number of logins at which an SSH server usually starts to turn clients away
HOST_PORT = re.compile(r'^[\w.\-]+:\d+$')


def _names_in(*folder):
    """The modules in a folder below app/contacts. The server loads each of them (app_svc), so the tests check each."""
    return sorted(os.path.basename(path)[:-3] for path in glob.glob(os.path.join(CONTACT_DIR, *folder, '*.py')))


CONTACTS, TUNNELS = _names_in(), _names_in('tunnels')


def free_port():
    """A port that is free for TCP and for UDP: the settings do not say which of them a contact uses."""
    for _ in range(100):
        with socket.socket() as tcp, socket.socket(type=socket.SOCK_DGRAM) as udp:
            tcp.bind(('127.0.0.1', 0))
            try:
                udp.bind(tcp.getsockname())
            except OSError:
                continue  # taken for UDP
            return tcp.getsockname()[1]
    pytest.fail('Found no port that is free for TCP and for UDP')


class LocalSettings(dict):
    """The settings the server ships with, each place where a contact listens moved to this machine and a free port, and each
    folder a contact names to one folder in the test's own temporary folder (contacts take folders relative to where the
    server runs). Read from the file, so tests that ran before and changed the settings do not matter.

    `places` are the settings that say where to listen, `read` the settings somebody asked for."""

    def __init__(self):
        with open(SHIPPED_SETTINGS) as f:
            super().__init__(yaml.safe_load(f))
        self.places, self.read = set(), set()
        for name, value in [item for item in self.items() if item[0].startswith('app.contact.')]:
            if isinstance(value, str) and HOST_PORT.match(value):
                self[name] = '127.0.0.1:%d' % free_port()
            elif name.endswith('.host'):
                self[name] = '127.0.0.1'
            elif name.endswith('.port'):
                self[name] = free_port()
            elif name.endswith('.dir'):
                self[name] = 'contact_files'
                continue
            else:
                continue
            self.places.add(name)

    def get(self, name, default=None):
        self.read.add(name)
        return super().get(name, default)
