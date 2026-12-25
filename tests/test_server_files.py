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

"""What the server writes in its folder when it starts and stops, and what happens if it may not.

server.py runs here from its first line until it has stopped again, in a new folder with the shipped settings. Stand-ins
take the place of what opens or calls a port. The files that it writes are found by looking into the folder, so a new one is tested
without a change here.
"""

import asyncio
import contextlib
import copy
import logging
import os
import re
import resource
import runpy
import signal
import sys
from functools import partial
from io import StringIO
from pathlib import Path
from unittest import mock

import pytest
import yaml
from aiohttp import web
from argon2 import PasswordHasher
from cryptography.fernet import Fernet

import app
from app.service.app_svc import AppService
from app.service.data_svc import DATA_FILE_GLOBS
from app.service.event_svc import EventService
from app.service.file_svc import FileSvc
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld
from app.utility.config_util import HASHED_OPTIONS, each_user, verify_hash

ROOT = Path(app.__file__).resolve().parents[1]
SHIPPED = yaml.safe_load((ROOT / 'conf' / 'default.yml').read_text())
QUICK_HASHER = partial(PasswordHasher, time_cost=1, memory_cost=8, parallelism=1)
# The options of a start with settings that are there already -> the file that holds them
STARTS = {(): 'conf/local.yml', ('--insecure',): 'conf/default.yml', ('-E', 'other'): 'conf/other.yml'}


@contextlib.contextmanager
def _read_only(folder):
    """The files and folders can be read, as in a folder that is mounted read-only or belongs to another user."""
    paths = [folder, *folder.rglob('*')]
    rights = {path: path.stat().st_mode for path in paths}
    for path in paths:
        path.chmod(rights[path] & 0o555)
    try:
        yield
    finally:
        for path in paths:
            path.chmod(rights[path])


@contextlib.contextmanager
def _full_disk(folder):
    """No file can get any content."""
    limits = resource.getrlimit(resource.RLIMIT_FSIZE)
    resource.setrlimit(resource.RLIMIT_FSIZE, (0, limits[1]))
    try:
        yield
    finally:
        resource.setrlimit(resource.RLIMIT_FSIZE, limits)


REFUSALS = [pytest.param(_read_only, marks=pytest.mark.skipif(os.geteuid() == 0, reason='root may write everywhere')),
            _full_disk]


def _in_docker_image(path):
    """Whether 'ADD . .' of the Dockerfile copies this file: the last line of .dockerignore that fits it, or a folder that it
    is in, decides."""
    copied = True
    for line in (ROOT / '.dockerignore').read_text().splitlines():
        if line.strip() and not line.startswith('#'):
            parts = re.split(r'(\*\*/|\*\*|\*|\?)', line.strip().lstrip('!').strip('/'))
            regex = ''.join({'**/': '(.*/)?', '**': '.*', '*': '[^/]*', '?': '[^/]'}.get(part, re.escape(part)) for part in parts)
            if re.fullmatch(regex + '(/.*)?', path):
                copied = line.startswith('!')
    return copied


class Installation:
    """A folder with the server in it, which is the current one."""

    def __init__(self, folder, monkeypatch):
        self.folder, self.monkeypatch = folder, monkeypatch
        self.at_start, self.settings = None, None  # the files and the main settings when the server was last ready
        for name in ('conf', 'data', 'plugins', 'static'):
            (folder / name).mkdir(parents=True)
        for name in ('agents', 'payloads'):
            (folder / 'conf' / (name + '.yml')).write_text((ROOT / 'conf' / (name + '.yml')).read_text())
        self.add_settings('conf/default.yml')

    def add_settings(self, path):
        """The shipped settings, with the passwords and keys in plain text."""
        outside = str(self.folder.parent / 'reports')
        config = dict(SHIPPED, exfil_dir=outside, reports_dir=outside, requirements={})
        (self.folder / path).write_text(yaml.safe_dump(config))

    def files(self):
        return {str(path.relative_to(self.folder)): path.read_bytes() for path in self.folder.rglob('*') if path.is_file()}

    def run(self, *options):
        """Starts the server and stops it when it is ready."""
        def stop_when_ready():
            self.at_start, self.settings = self.files(), copy.deepcopy(BaseWorld.get_config())
            raise KeyboardInterrupt

        self.at_start = self.settings = None
        BaseService._services.clear()
        BaseWorld.clear_config()
        with self.monkeypatch.context() as patch:
            patch.setattr(sys, 'argv', ['server.py', *options])
            patch.setattr(sys, 'path', list(sys.path))
            patch.setattr(sys, 'stdout', StringIO())  # shows the first passwords
            patch.setattr('app.ascii_banner.print_rich_banner', stop_when_ready)
            for target, name in ((AppService, 'register_contacts'), (EventService, 'fire_event'), (web.TCPSite, 'start')):
                patch.setattr(target, name, mock.AsyncMock())
            for target, name in ((signal, 'signal'), (logging, 'captureWarnings'), (logging.Logger, 'setLevel')):
                patch.setattr(target, name, mock.Mock())  # they would outlast the test
            runpy.run_path(str(ROOT / 'server.py'), run_name='__main__')


@pytest.fixture
def installation(tmp_path, monkeypatch):
    key, policy = Fernet(Fernet.generate_key()), asyncio.get_event_loop_policy()
    folder = tmp_path / 'server'
    folder.mkdir()
    monkeypatch.chdir(folder)
    monkeypatch.setattr('app.utility.config_util.PasswordHasher', QUICK_HASHER)
    monkeypatch.setattr(FileSvc, '_get_encryptor', lambda self: key)  # each takes a second
    monkeypatch.setattr(BaseService, '_services', {})
    monkeypatch.setattr(BaseWorld, '_app_configuration', {})
    asyncio.set_event_loop_policy(type(policy)())
    try:
        yield Installation(folder, monkeypatch)
    finally:
        asyncio.set_event_loop_policy(policy)


class TestRefusedWrites:
    @pytest.mark.parametrize('refuse', REFUSALS)
    @pytest.mark.parametrize('options, path', STARTS.items(), ids=STARTS.values())
    def test_the_server_starts_with_the_settings_it_has(self, installation, caplog, options, path, refuse):
        """It works with them as usual, says which file it could not write, and writes it at the next start. Its exit code says that
        the state was not saved."""
        installation.add_settings(path)
        before = installation.files()
        with refuse(installation.folder), pytest.raises(SystemExit) as end:
            installation.run(*options)
        assert installation.settings, 'the server was not ready'
        assert end.value.code == 1  # at the end it could not save its state
        assert installation.settings.keys() == yaml.safe_load(before[path]).keys()
        for option in HASHED_OPTIONS:
            assert verify_hash(installation.settings[option], SHIPPED[option])
        users = {(group, name): password for group, name, password in each_user(installation.settings['users'])}
        assert users.keys() == {(group, name) for group, name, _ in each_user(SHIPPED['users'])}
        assert all(verify_hash(users[group, name], password) for group, name, password in each_user(SHIPPED['users']))
        after = installation.files()
        assert {name: after.get(name) for name in before} == before
        warnings = [record.getMessage() for record in caplog.records if record.levelno == logging.WARNING]

        installation.run(*options)
        written = {name for name, content in installation.at_start.items() if content != after.get(name)}
        assert {path, 'data/cookie_storage'} <= written
        assert {name for name in written if not any(name in text for text in warnings)} == set()

    @pytest.mark.parametrize('refuse', REFUSALS)
    def test_a_first_start_ends(self, installation, refuse):
        """Its keys are made up. If they cannot be kept, the next start could not read what this one saves."""
        before = installation.files()
        with refuse(installation.folder), pytest.raises(OSError):
            installation.run()
        assert installation.settings is None
        assert installation.files() == before


class TestDockerImage:
    """An image that is built in the folder of a used server is a new server, without the keys and data of the other."""

    def test_the_files_that_the_server_makes_stay_out(self, installation):
        """The second start also makes a backup."""
        def swap(source, target):
            made.add(os.path.relpath(source))  # it stays if the server is killed now
            replace(source, target)

        shipped, made, replace = installation.files().keys(), set(), os.replace
        for options in ((), ('--fresh',)):
            with mock.patch.object(os, 'replace', swap):
                installation.run(*options)
            made |= (installation.at_start.keys() | installation.files().keys()) - shipped
        assert {'conf/local.yml', 'data/cookie_storage', 'data/object_store', 'data/fact_store'} <= made
        assert [name for name in made if name.startswith('data/backup/')]
        assert {'data/new_object_store', 'data/new_fact_store'} <= made
        assert [name for name in made if name.startswith('conf/.new_local.yml.')]
        assert {name for name in made if _in_docker_image(name)} == set()

    def test_the_data_that_a_fresh_start_removes_stays_out(self):
        assert len(DATA_FILE_GLOBS) >= 9
        assert {path for path in DATA_FILE_GLOBS if _in_docker_image(path.replace('*', 'name'))} == set()

    def test_the_shipped_files_are_in_it(self):
        for name in ('server.py', 'conf/default.yml', 'conf/agents.yml', 'conf/payloads.yml', 'app/service/data_svc.py'):
            assert (ROOT / name).is_file() and _in_docker_image(name)
