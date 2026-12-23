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

"""Whenever a write of the settings ends or fails, conf/ holds whole settings, with the owner and rights they had. Only
the owner of the folder can read a new file.

The settings are written when a server starts for the first time, when it starts with passwords in plain text, when a plugin
is turned on or off and when it stops. Each test runs all of them in a new folder and looks at every file that it finds
there, so another settings file, or another step of the writing, is tested without a change here.
"""

import asyncio
import errno
import os
import resource
import sys
from io import StringIO
from pathlib import Path
from unittest import mock

import pytest
import yaml
from argon2 import PasswordHasher

import app
from app.service.app_svc import AppService
from app.service.plugin_svc import PluginService
from app.utility.base_world import BaseWorld
from app.utility.config_util import ensure_local_config, write_config_file

APP = str(Path(app.__file__).parent)
PLAIN = {'api_key_red': 'red-key', 'users': {'red': {'red': 'red-password'}}, 'plugins': ['one', 'two']}


def _start(environment):
    """What server.py does with the settings when it starts."""
    if environment == 'local':
        ensure_local_config()
    path = 'conf/%s.yml' % environment
    BaseWorld.apply_config('main', BaseWorld.strip_yml(path)[0], apply_hash=True, overwrite_path=path)


def _stop():
    """What a server that stops does with them. A setting that cannot be saved is logged and does not raise."""
    app_svc = AppService(None)
    for name in ('agents', 'payloads'):
        BaseWorld.apply_config(name, {'new': name})
    BaseWorld.apply_config('main', dict(PLAIN, new='main'))
    loop = asyncio.new_event_loop()
    try:
        loop.run_until_complete(app_svc._save_configurations(main_config_file='local'))
    finally:
        loop.close()


def _switch_a_plugin(environment):
    """What a running server does with them when a plugin is turned on. It saves the settings again when it stops."""
    BaseWorld.apply_config('main', dict(PLAIN))
    PluginService(config_path='conf/%s.yml' % environment)._write_plugins(['one', 'two', 'three'])


# The files that are there before -> what writes the settings
WRITERS = {
    'first-start': (['default'], lambda: _start('local')),
    'start-with-plain-passwords': (['default', 'other'], lambda: _start('other')),
    'plugin-switched': (['default', 'other'], lambda: _switch_a_plugin('other')),
    'stop': (['default', 'local', 'agents', 'payloads'], _stop),
}


class Settings:
    """A folder conf/ with settings, and what writes some of them."""

    def __init__(self, names, write):
        self.names, self._write = names, write
        self.make()

    def make(self):
        """The settings as they are before."""
        for path in Path('conf').iterdir():
            path.unlink()
        for name in self.names:
            Path('conf/%s.yml' % name).write_text(yaml.safe_dump(PLAIN))

    def write(self):
        with mock.patch.object(sys, 'stdout', StringIO()):  # shows the first passwords
            self._write()

    @staticmethod
    def read():
        """{name: text} of the settings files. A file .new_* is one that is not finished."""
        return {path.name: path.read_text() for path in Path('conf').iterdir() if not path.name.startswith('.new_')}

    def changed(self):
        """The files that the writing makes or changes -> their new text."""
        self.make()
        before = self.read()
        self.write()
        return {name: text for name, text in self.read().items() if text != before.get(name)}


@pytest.fixture(params=WRITERS.values(), ids=WRITERS)
def settings(request, tmp_path, monkeypatch):
    (tmp_path / 'conf').mkdir()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(BaseWorld, '_app_configuration', {})
    monkeypatch.setattr(PasswordHasher, 'hash', lambda self, password: '$argon2id$' + password)  # the same each time
    monkeypatch.setattr('secrets.token_urlsafe', lambda: 'made-up')
    return Settings(*request.param)


def test_every_writer_changes_a_file(settings):
    assert settings.changed()


def test_a_kill_at_any_moment_leaves_whole_settings(settings):
    """The files that are there at each call of the app are those that a kill at this moment would leave."""
    def watch(frame, event, called):
        if event != 'return' and frame.f_code.co_filename.startswith(APP):
            files = settings.read()
            if files != states[-1]:
                states.append(files)

    new = settings.changed()
    settings.make()
    before = settings.read()
    states = [before]
    try:
        sys.setprofile(watch)
        settings.write()
    finally:
        sys.setprofile(None)
    assert len(states) > len(new)  # each change was seen
    for files in states:
        assert before.keys() <= files.keys()
        assert {name for name, text in files.items() if text not in (before.get(name), new.get(name))} == set()


@pytest.mark.parametrize('size', [0, 20])
def test_a_full_disk_changes_nothing(settings, size):
    """No file can grow beyond this size. A file that is smaller is written."""
    new = settings.changed()
    settings.make()
    before, limits = settings.read(), resource.getrlimit(resource.RLIMIT_FSIZE)
    try:
        resource.setrlimit(resource.RLIMIT_FSIZE, (size, limits[1]))
        settings.write()
    except OSError as e:
        assert e.errno == errno.EFBIG
    finally:
        resource.setrlimit(resource.RLIMIT_FSIZE, limits)
    assert settings.read() == {**before, **{name: text for name, text in new.items() if len(text) <= size}}
    assert not list(Path('conf').glob('.new_*'))


@pytest.mark.parametrize('rights', [0o600, 0o640])
def test_nobody_else_can_read_the_settings_at_any_moment(settings, rights):
    """A file that was there keeps its rights, a new or unfinished one is for its owner only."""
    def watch(frame, event, called):
        if event != 'return' and frame.f_code.co_filename.startswith(APP):
            for path in Path('conf').iterdir():
                found.setdefault(path.name, set()).add(path.stat().st_mode & 0o777)

    found, before = {}, settings.read()
    for name in before:
        (Path('conf') / name).chmod(rights)
    umask = os.umask(0)
    try:
        sys.setprofile(watch)
        settings.write()
    finally:
        sys.setprofile(None)
        os.umask(umask)
    assert found.keys() > before.keys()  # an unfinished file was seen
    assert {name: seen for name, seen in found.items() if not seen <= ({rights} if name in before else {0o600, rights})} == {}
    made = settings.read().keys() - before.keys()
    assert all((Path('conf') / name).stat().st_mode & 0o777 == 0o600 for name in made)


def test_the_rights_and_links_stay(settings):
    new = settings.changed()
    settings.make()
    paths = [Path('conf') / name for name in settings.read()]
    for path in paths:
        path.chmod(0o640)
        path.rename(path.name)
        path.symlink_to(Path('..') / path.name)
    settings.write()
    assert settings.read().items() >= new.items()
    assert all(path.is_symlink() for path in paths)
    assert {path.stat().st_mode & 0o777 for path in paths} == {0o640}


@pytest.mark.parametrize('may_give', [True, False])
def test_every_file_belongs_to_the_owner_of_the_folder(settings, may_give):
    """Somebody else owns conf/ and all in it. The server runs as root, or it may not give a file away."""
    folder, real_stat = Path('conf'), os.stat
    before = {path.name: path.open() for path in folder.iterdir()}  # open, so that no new file gets the same number
    server = os.geteuid()
    owners = {real_stat(path).st_ino: (server + 1, server + 1) for path in [folder, *folder.iterdir()]}

    def stat(*args, **kwargs):
        found = real_stat(*args, **kwargs)
        more = found.__reduce__()[1][1]  # what is not in the sequence; Python 3.13 takes no name twice
        return os.stat_result([*found[:4], *owners.get(found.st_ino, found[4:6]), *found[6:]], more)

    def chown(path, uid, gid, **kwargs):
        if not may_give:
            raise PermissionError(errno.EPERM, 'mock error')
        owners[real_stat(path).st_ino] = (uid, gid)

    with mock.patch.object(os, 'stat', stat), mock.patch.object(os, 'chown', chown), \
            mock.patch.object(os, 'replace', wraps=os.replace) as replace:
        settings.write()
        found = {path.name: path.stat().st_uid for path in folder.iterdir()}
    for file in before.values():
        file.close()
    made = found.keys() - before.keys()
    assert found == {name: server if name in made and not may_give else server + 1 for name in [*before, *made]}
    assert made <= {Path(call.args[1]).name for call in replace.call_args_list}  # not written in place


@pytest.mark.parametrize('error', [errno.EBUSY, errno.EXDEV, errno.EPERM])
def test_a_file_that_cannot_be_replaced_is_written_in_place(settings, error):
    """A file that is mounted into a container by itself, for example."""
    new = settings.changed()
    settings.make()
    with mock.patch.object(os, 'replace', side_effect=OSError(error, 'mock error')):
        settings.write()
    assert settings.read().items() >= new.items()
    assert not list(Path('conf').glob('.new_*'))


@pytest.mark.skipif(os.geteuid() == 0, reason='root may write everywhere')
class TestWithoutTheRight:
    def test_a_folder_that_cannot_be_changed(self, tmp_path):
        """The file itself can be written."""
        path = tmp_path / 'local.yml'
        path.write_text('old')
        tmp_path.chmod(0o500)
        try:
            write_config_file(path, 'new')
        finally:
            tmp_path.chmod(0o700)
        assert path.read_text() == 'new'

    def test_a_file_that_is_read_only_stays(self, tmp_path):
        path = tmp_path / 'local.yml'
        path.write_text('old')
        path.chmod(0o400)
        with pytest.raises(PermissionError):
            write_config_file(path, 'new')
        assert path.read_text() == 'old'
        assert [path.name for path in tmp_path.iterdir()] == ['local.yml']

    def test_an_owner_that_cannot_be_kept(self, tmp_path):
        """The file stays the same file, with its owner."""
        path = tmp_path / 'local.yml'
        path.write_text('old')
        number, real_stat = path.stat().st_ino, os.stat

        def of_somebody_else(name, *args, **kwargs):
            found = real_stat(name, *args, **kwargs)
            return os.stat_result([*found[:4], 0, *found[5:]]) if str(name) == str(path) else found

        with mock.patch.object(os, 'stat', of_somebody_else):
            write_config_file(path, 'new')
        assert (path.read_text(), path.stat().st_ino) == ('new', number)
        assert [path.name for path in tmp_path.iterdir()] == ['local.yml']


def test_other_settings_files_of_the_user_stay(settings):
    settings.make()
    others = {'new_%s.yml' % name: 'mine' for name in settings.names} | {'new_local.yml': 'mine'}
    for name, text in others.items():
        Path('conf', name).write_text(text)
    settings.write()
    assert {name: settings.read().get(name) for name in others} == others
