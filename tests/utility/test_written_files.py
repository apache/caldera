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

"""A file that the server writes and reads again is whole at any moment: old or new. So write_file writes them all.

The places that write a file or move one are found in the code. One that does not use write_file is in ELSEWHERE, with the number
of its calls and the reason why no half file can take the place of a whole one there. A library that gets only a path, and writes
to it, is not found. How the API saves objects is tested in tests/api/v2/test_object_files.py,
the settings in test_config_files.py.
"""

import ast
import errno
import os
import re
import resource
import sys
from collections import Counter
from pathlib import Path
from unittest import mock

import pytest

import app
from app.service.file_svc import FileSvc
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld
from app.utility.config_util import MAX_NAME_BYTES, put_in_place, write_file
from tests.watched_swaps import watched_swaps

ROOT = Path(app.__file__).resolve().parents[1]
ELSEWHERE = {
    'app/api/v2/handlers/payload_api.py _save_file': (1, 'a new file with a name of its own, which is renamed when it is complete'),
    'app/api/v2/handlers/payload_api.py post_payloads': (1, 'the complete new file gets a name that no other file has'),
    'app/api/v2/managers/ability_api_manager.py _make_abilities': (1, 'new files in a folder of their own, which are moved when all are complete'),
    'app/api/v2/managers/ability_api_manager.py _store_all_or_none': (1, 'complete new files, which never take the place of another one'),
    'app/contacts/contact_ftp.py stor_worker': (1, 'the file stays empty, what an agent sends is not read from it'),
    'app/contacts/contact_ftp.py write_file': (1, 'an answer to an agent, which the server does not load'),
    'app/contacts/contact_tcp.py _exchange': (1, 'no file: a connection'),
    'app/contacts/contact_tcp.py _greet': (1, 'no file: a connection'),
    'app/contacts/contact_tcp.py refresh': (1, 'no file: a connection'),
    'app/service/app_svc.py note_commands_given': (1, 'it is empty, only its name counts'),
    'app/service/data_svc.py _back_up': (1, 'a new file, which is deleted if it is not complete'),
    'app/service/data_svc.py _save_owners': (1, 'written beside the old one, which it replaces when it is complete'),
    'app/service/file_svc.py append_record': (1, 'it only adds a record, and one that is cut off spoils no other'),
    'app/service/plugin_svc.py _held_by_saved_state': (1, 'nothing is kept'),
    'app/utility/config_util.py _open_for_owner': (1, 'a part of write_file'),
    'app/utility/config_util.py _write_beside': (1, 'a part of write_file'),
    'app/utility/config_util.py put_in_place': (2, 'a complete file takes the place of another one'),
    'app/utility/config_util.py write_file': (2, 'write_file itself'),
    'app/utility/file_decryptor.py decrypt': (1, 'a tool for the command line: the server does not read the file'),
    'app/utility/payload_encoder.py xor_file': (1, 'a tool for the command line: the server does not read the file'),
    'app/utility/support_bundle.py write_bundle': (3, 'a new file for the user'),
}
WRITING = {'write_text', 'write_bytes', 'copyfile', 'copyfileobj', 'copy2', 'copytree', 'move', 'rename', 'touch', 'truncate', 'extractall',
           'NamedTemporaryFile', 'TemporaryFile', 'mkstemp', 'FileHandler', 'RotatingFileHandler', 'TimedRotatingFileHandler'}
WRITING_CALLS = {'os.replace', 'sqlite3.connect'}  # other things have methods of these names


def _writes(call):
    """Whether a call can write or move a file. A mode or a flag that is not a plain text counts as one that writes."""
    name = getattr(call.func, 'attr', getattr(call.func, 'id', None))
    given = len(call.args) + len(call.keywords)
    if name in ('open', 'fdopen', 'ZipFile'):
        if any(isinstance(arg, ast.Starred) for arg in call.args) or any(keyword.arg is None for keyword in call.keywords):
            return True
        is_method = isinstance(call.func, ast.Attribute) and getattr(call.func.value, 'id', None) not in ('io', 'os', 'codecs', 'tarfile', 'gzip', 'zipfile')
        modes = call.args[0 if is_method else 1:][:1] + [keyword.value for keyword in call.keywords if keyword.arg in ('mode', 'flags')]
        return any(not isinstance(mode, ast.Constant) or re.search('[wax+]', str(mode.value)) for mode in modes)
    # copy.copy and Path.replace take one value, shutil.copy and the replace of a text take two
    return name in WRITING or ast.unparse(call.func) in WRITING_CALLS or (name == 'copy' and given > 1) or (name == 'replace' and given == len(call.args) == 1)


def _writers(source):
    """The functions of a module that can write a file, and how many of their calls can."""
    def search(node, function):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.Call) and _writes(child):
                found[function] += 1
            search(child, child.name if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) else function)

    found = Counter()
    search(ast.parse(source), 'the module')
    return found


def test_every_place_that_writes_a_file_is_known():
    """Use write_file for a file that the server reads again. Anything else needs its reason in ELSEWHERE."""
    files = [ROOT / 'server.py', *sorted((ROOT / 'app').rglob('*.py'))]
    found = {'%s %s' % (path.relative_to(ROOT).as_posix(), name): calls
             for path in files for name, calls in _writers(path.read_text(encoding='utf-8')).items()}
    assert found == {place: calls for place, (calls, reason) in ELSEWHERE.items()}


@pytest.mark.parametrize('code', [
    'open(p, "w")', 'open(p, mode="wb")', 'open(p, "r+")', 'open(p, "a")', 'open(p, "x")', 'open(p, mode)', 'io.open(p, "w")', 'os.open(p, flags)',
    'os.fdopen(d, "wb")', 'p.open("w")', 'Path(p).open(mode="w")', 'p.write_text(t)', 'Path(p).write_bytes(b)', 'shutil.copyfile(a, b)',
    'shutil.copy(a, b)', 'shutil.move(a, b)', 'tarfile.open(p, "w:gz")',
    'open(p, **options)', 'open(*values)', 'copy(a, b)', 'copy(a, dst=b)', 'zipfile.ZipFile(p, "w")', 'ZipFile(p, mode="a")', 'archive.extractall(p)',
    'tempfile.NamedTemporaryFile("w")', 'NamedTemporaryFile()', 'tempfile.mkstemp()', 'logging.FileHandler(p)', 'os.truncate(p, 0)', 'f.truncate()',
    'sqlite3.connect(p)', 'p.touch()', 'os.replace(a, b)', 'os.rename(a, b)', 'p.rename(q)', 'p.replace(q)'])
def test_a_place_that_writes_is_found(code):
    for source in (code, 'with %s as f:\n  pass' % code, 'def g():\n  return [%s for p in q]' % code):
        assert list(_writers(source).values()) == [1]


@pytest.mark.parametrize('code', [
    'open(p)', 'open(p, "r")', 'open(p, "rb")', 'open("w")', 'open(p, encoding="utf-8")', 'open(p, mode="rb")', 'p.open()', 'p.open("rb")',
    'tarfile.open(p)', 'tarfile.open(p, "r:gz")', 'write_file(p, t)', 'copy.copy(p)', 'shutil.copymode(a, b)',
    'text.replace("a", "b")', 'time.replace(tzinfo=zone)', 'agent.replace(text, file_svc=service)', 'zipfile.ZipFile(p)', 'ZipFile(p, "r")', 'values.copy()', 'server.connect(p)'])
def test_a_place_that_reads_is_not(code):
    assert not _writers(code)


WRITERS = {
    'text': lambda path, text: write_file(path, text),
    'bytes': lambda path, text: write_file(path, text.encode()),
    'file service': lambda path, text: FileSvc()._save(str(path), text.encode(), encrypt=False),
    'encrypted': lambda path, text: FileSvc()._save(str(path), text.encode()),
}


@pytest.fixture(params=WRITERS.values(), ids=WRITERS)
def write(request, monkeypatch):
    monkeypatch.setattr(BaseService, '_services', {})
    monkeypatch.setattr(BaseWorld, '_app_configuration', dict(main={}, payloads={}))
    monkeypatch.setattr(FileSvc, '_get_encryptor', lambda self: mock.Mock(encrypt=lambda content: content[::-1]))
    return request.param


@pytest.fixture
def path(tmp_path):
    path = tmp_path / 'saved.yml'
    path.write_text('old')
    return path


def _names(path):
    return [found.name for found in path.parent.iterdir()]


def _watched(look, write, path):
    """Writes the file, and looks at each call, also in a library: what is there then is what a kill at that moment leaves."""
    def watch(frame, event, called):
        if event != 'return':
            look()

    sys.setprofile(watch)
    try:
        write(path, 'new')
    finally:
        sys.setprofile(None)


def test_killed_at_any_moment(write, path):
    """An unfinished file is no file that something loads by its ending."""
    def look():
        seen.add(path.read_bytes())
        names.update(_names(path))

    seen, names = set(), set()
    _watched(look, write, path)
    assert len(seen) == 2 and seen == {b'old', path.read_bytes()}
    unfinished, = names - {path.name}
    assert unfinished.startswith('.new_') and not unfinished.endswith(path.suffix)
    assert _names(path) == [path.name]


def test_the_disk_has_it_before_the_old_file_goes(write, path):
    with watched_swaps() as swaps:
        write(path, 'new')
    assert swaps == [(os.path.relpath(path), True)]


@pytest.mark.parametrize('rights', [0o400, 0o600, 0o664])
def test_a_finished_file_is_put_in_place(write, path, rights):
    """The caller has written it beside the old one, which can be another one's or read-only."""
    new_path = path.with_name('new_saved')
    write(new_path, 'new')
    path.chmod(rights)
    with watched_swaps() as swaps:
        put_in_place(new_path, path)
    assert swaps == [(os.path.relpath(path), True)]
    assert path.read_text() != 'old' and path.stat().st_mode & 0o777 == rights
    assert _names(path) == [path.name]


@pytest.mark.parametrize('size', [0, 2])
@pytest.mark.parametrize('is_there', [True, False])
def test_a_full_disk(write, path, size, is_there):
    """A new file is not there at all then."""
    if not is_there:
        path.unlink()
    limits = resource.getrlimit(resource.RLIMIT_FSIZE)
    resource.setrlimit(resource.RLIMIT_FSIZE, (size, limits[1]))
    try:
        with pytest.raises(OSError) as error:
            write(path, 'new')
    finally:
        resource.setrlimit(resource.RLIMIT_FSIZE, limits)
    assert error.value.errno == errno.EFBIG
    assert {name: (path.parent / name).read_text() for name in _names(path)} == ({path.name: 'old'} if is_there else {})


@pytest.mark.parametrize('rights', [0o600, 0o640, 0o664])
def test_the_rights_and_links_stay(write, path, rights):
    """At no moment can anybody read more of an unfinished file than of the old one."""
    link, found = path.with_name('link'), set()
    path.chmod(rights)
    link.symlink_to(path.name)
    _watched(lambda: found.update(file.stat().st_mode & 0o777 for file in path.parent.glob('.new_*')), write, link)
    assert link.is_symlink() and path.read_text() != 'old'
    assert rights in found and found <= {rights, 0o600} and path.stat().st_mode & 0o777 == rights


@pytest.mark.parametrize('umask', [0o022, 0o077])
def test_a_new_file_has_the_usual_rights(write, path, umask):
    path.unlink()
    before = os.umask(umask)
    try:
        write(path, 'new')
    finally:
        os.umask(before)
    assert path.stat().st_mode & 0o777 == 0o666 & ~umask


@pytest.mark.parametrize('name', ['a' * MAX_NAME_BYTES, '\u00e9' * (MAX_NAME_BYTES // 2), '.new_saved.yml', 'a b%s.yml'], ids=['long', 'long and accents', 'dot', 'signs'])
def test_any_name_that_a_file_can_have(write, path, name):
    path = path.with_name(name)
    for text in ('one', 'two'):
        write(path, text)
        assert sorted(_names(path)) == sorted([name, 'saved.yml'])


def test_a_file_that_looks_like_an_unfinished_one_stays(write, path):
    """An agent can choose the name of a file that it sends."""
    others = {'.new_saved.yml', '.new_saved.yml.part'}
    for name in others:
        path.with_name(name).write_text('mine')
    write(path, 'new')
    assert {path.with_name(name).read_text() for name in others} == {'mine'}


@pytest.mark.parametrize('error', [errno.EBUSY, errno.EXDEV, errno.EPERM, errno.EACCES])
def test_a_file_that_cannot_be_replaced_is_written_in_place(write, path, error):
    """A file that is mounted into a container by itself, or that something else has open on Windows."""
    with mock.patch.object(os, 'replace', side_effect=OSError(error, 'mock error')):
        write(path, 'new')
    assert path.read_text() in ('new', '%encrypted%wen')
    assert _names(path) == [path.name]
