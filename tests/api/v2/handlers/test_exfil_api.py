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

"""The list of the files that agents have sent, and their download. The names on the way to a file in the list are its address, whatever
these names are and however deep the file lies.

More about both: tests/services/test_uploaded_file_list.py sends the files as agents do, tests/security/test_exfil_folder.py asks for
files beside the folder."""

import os
import string
from http import HTTPStatus
from pathlib import Path
from urllib.parse import quote

import pytest
from cryptography.fernet import Fernet
from yarl import URL

from app.service.auth_svc import HEADER_API_KEY
from app.utility.base_world import BaseWorld
from tests.api.v2.changes_page import KEYS

LIST = '/api/v2/exfil_files'
NAMES = [name % character for character in [*string.punctuation.replace('/', ''), *map(chr, range(1, 32)), '\x7f', ' ', 'ü', '日', '😀', '%2F', '%', '..']
         for name in ('%s.txt', 'a%sb', 'a%s')] + ['a' * 255, '日' * 85, '.a', 'a.xored.txt']
DEPTHS = (0, 1, 2, 3, 4, 300)  # folders on the way to a file. A contact makes one or two, but an agent may have '/' in its name


@pytest.fixture
def write():
    """Puts a file with its own name as its content below the folder of these files -> its path."""
    def _write(name):
        path = os.path.join(BaseWorld.get_config('exfil_dir'), name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'wb') as file:
            file.write(os.fsencode(name))
        return path
    return _write


def _walk(files, *folders):
    for name, value in files.items():
        yield from _walk(value, *folders, name) if isinstance(value, dict) else [(value, folders, name)]


async def _download(server, *names):
    address = URL('/'.join([LIST, *(quote(name, safe='') for name in names)]), encoded=True)
    async with server.client.get(address, headers={HEADER_API_KEY: KEYS['red']}) as answer:
        return answer, await answer.read()


async def test_every_listed_file_has_its_names_as_address(server, write):
    paths = {write('/'.join(['host-paw', *['f'] * (depth - 1)][:depth] + [name])) for depth in DEPTHS for name in (NAMES if depth < 3 else NAMES[:9])}
    assert len(paths) >= 300
    status, files = await server.request('GET', LIST)
    found = {path: (folders, name) for path, folders, name in _walk(files)}
    assert (status, set(found)) == (HTTPStatus.OK, paths)
    for path, (folders, name) in found.items():
        assert len(folders) <= 2 and '/'.join((*folders, name)) == os.path.relpath(path, BaseWorld.get_config('exfil_dir'))
        answer, content = await _download(server, *folders, name)
        assert (answer.status, content) == (HTTPStatus.OK, Path(path).read_bytes()), path
        assert (answer.content_type, answer.content_disposition.type, answer.content_disposition.filename) == ('application/octet-stream', 'attachment', name)


async def test_each_byte_of_an_address_reaches_the_disk(server, monkeypatch):
    """A file name on Linux can hold bytes that are no text. In the list Python writes them as it reads them from the disk."""
    monkeypatch.setattr(server.services['file_svc'], 'read_collected_file', os.fsencode)
    for byte in range(1, 256):
        async with server.client.get(URL(LIST + '/a/b%%%02X' % byte, encoded=True), headers={HEADER_API_KEY: KEYS['red']}) as answer:
            assert (answer.status, await answer.read()) == (HTTPStatus.OK, b'a/b' + bytes([byte]))
            assert answer.headers['Content-Disposition'].isascii()


async def test_the_name_of_a_download_for_programs_that_read_only_ascii(server, write):
    write('red/a "b"\\ü%.txt')
    answer, _ = await _download(server, 'red', 'a "b"\\ü%.txt')
    assert answer.headers['Content-Disposition'] == 'attachment; filename="a _b____.txt"; filename*=UTF-8\'\'a%20%22b%22%5C%C3%BC%25.txt'


async def test_what_is_no_file_is_not_found(server, write):
    path = Path(write('red/folder/file')).resolve()
    for address in ('red', 'red/folder', 'red/', 'red/file', 'red/folder/file2', 'red/folder/file%00', 'a' * 5000, '%2e', '%2e%2e', '%FF', quote(str(path), safe='')):
        status, answer = await server.request('GET', URL(LIST + '/' + address, encoded=True))
        assert (status, 'No collected file' in answer['error']) == (HTTPStatus.NOT_FOUND, True), address


async def test_a_file_of_another_encryption_key_is_not_found_and_says_why(server, write):
    service = server.services['file_svc']
    service._save(write('red/file'), b'content')
    assert (await _download(server, 'red', 'file'))[1] == b'content'
    service.encryptor = Fernet(Fernet.generate_key())
    status, answer = await server.request('GET', LIST + '/red/file')
    assert status == HTTPStatus.NOT_FOUND and 'encryption key' in answer['error']


@pytest.mark.parametrize('setting', ['exfil', '', None])
async def test_without_a_folder_there_are_no_files(server, monkeypatch, setting):
    """Also not those of the folder in which the server was started."""
    Path('red').mkdir()
    Path('red/file').write_text('of the server')
    monkeypatch.setitem(BaseWorld._app_configuration['main'], 'exfil_dir', setting)
    assert await server.request('GET', LIST) == (HTTPStatus.OK, {})
    assert (await server.request('GET', LIST + '/red/file'))[0] == HTTPStatus.NOT_FOUND


async def test_files_of_one_operation(server, write):
    """The server has an operation red with the agent red on the host red, and the same for blue. A folder with a number is made when
    the first one has a file of this name already."""
    own = {write(name) for name in ('red/file', 'red-red/operation/file', 'red-red_2/file', 'red_3/x/y/z')}
    agent = server.get('agents', 'blue')
    agent.paw, agent.host = 'red_4', 'any'
    others = {write(name) for name in ('red_4/file', 'any-red_4/file', 'red2/file', 'any-red/file', 'reds/red/file', 'file', 'Red_/file')}
    for search, expected in (('?operation_id=red', own), ('?operation_id=', own | others), ('', own | others)):
        status, files = await server.request('GET', LIST + search)
        assert (status, {path for path, _, _ in _walk(files)}) == (HTTPStatus.OK, expected), search
    status, answer = await server.request('GET', LIST + '?operation_id=unknown')
    assert (status, answer['error']) == (HTTPStatus.NOT_FOUND, 'Operation not found: unknown')
