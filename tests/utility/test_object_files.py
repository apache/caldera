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

import ntpath
import os
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.utility.config_util import MAX_NAME_BYTES
from app.utility import object_files
from app.utility.object_files import agent_folder, can_be_file_name, find_object_file


@pytest.fixture
def file_svc(tmp_path):
    async def find_file_path(name, location=''):
        path = tmp_path / location / name
        return None, str(path) if path.is_file() else None

    (tmp_path / 'planners').mkdir()
    return Mock(find_file_path=find_file_path)


class TestFindObjectFile:
    @pytest.mark.parametrize('files, found', [
        ({'one.yml': 'id: one.yml'}, 'one.yml'),
        ({'one.yml': '- id: one.yml'}, 'one.yml'),
        ({'one.yml': 'id: one', 'one.yml.yml': 'id: one.yml'}, 'one.yml.yml'),
        ({'one.yml': 'id: one'}, None),
        ({'one.yml': '{'}, None),
        ({}, None),
    ])
    async def test_id_with_the_ending_of_a_file(self, tmp_path, file_svc, files, found):
        for name, content in files.items():
            (tmp_path / 'planners' / name).write_text(content)
        assert await find_object_file(file_svc, 'one.yml', 'planners') == (found and str(tmp_path / 'planners' / found))


@pytest.mark.parametrize('name, possible', [
    ('one.yml', True), (' .one two', True), ('caf\u00e9', True), ('a\\b', True), ('a' * MAX_NAME_BYTES, True), ('\u00e9' * (MAX_NAME_BYTES // 2), True),
    ('a' * (MAX_NAME_BYTES + 1), False), ('\u00e9' * (MAX_NAME_BYTES // 2 + 1), False),
    ('', False), ('.', False), ('..', False), ('a/b', False), ('a/', False), ('a\0', False), ('half a pair \ud800', False),
])
def test_what_can_be_the_name_of_a_file(tmp_path, name, possible):
    """The file system of this computer agrees: a file with this name can be made in a folder, and is found under it."""
    assert can_be_file_name(name) == possible
    if possible:
        (tmp_path / name).write_text('content')
        assert len(list(tmp_path.iterdir())) == 1


# how an agent names itself -> the folder for its files on Linux and macOS, and on Windows (None: no folder can have the name)
AGENT_FOLDERS = {
    **{name: (name, name) for name in ('host-paw', 'a.b_c-01', ' two words', 'Stra\u00dfe \u65e5\u672c', 'x' * 5000, 'a/b', 'CONSOLE', 'COM10', 'my-CON', '.hidden')},
    '': ('', ''), '.': ('', ''), '..': ('', ''), '/': ('', ''), '../../a': ('a', 'a'), 'a/../../b': ('b', 'b'), '//host//x/': ('host/x', 'host/x'), './a/.': ('a', 'a'),
    **{name: (name, None) for name in (
        'C:\\x', 'C:x', 'C:', 'C:/x', '\\\\host\\x', '\\x', 'a\\b', '..\\..', '..\\..\\x', 'a/..\\..\\..\\x', '\\\\?\\C:\\x', 'a:stream', 'a\0b', 'a\nb', 'a*', 'a?', 'a<b', 'a|b',
        '"', 'a.', 'a ', '...', ' ', 'CON', 'con', 'a/NUL', 'nul.txt', 'Aux .x', 'COM1', 'lpt\u00b9', 'CONIN$', 'prn/a')},
}


@pytest.fixture(params=['posix', 'nt'])
def system(request, monkeypatch):
    """The value of os.name on the system that the function takes this computer for"""
    monkeypatch.setattr(object_files, 'os', SimpleNamespace(name=request.param, path=ntpath if request.param == 'nt' else os.path))
    return request.param


@pytest.mark.parametrize('name', AGENT_FOLDERS, ids=ascii)
def test_folder_of_an_agent(system, name):
    expected = AGENT_FOLDERS[name][system == 'nt']
    if expected is None:
        with pytest.raises(ValueError):
            agent_folder(name)
    else:
        assert agent_folder(name) == expected


@pytest.mark.parametrize('system', ['nt'], indirect=True)
@pytest.mark.parametrize('base', ['C:\\caldera\\files', '/tmp/caldera', 'files', '\\\\server\\share\\files'])
def test_folder_of_an_agent_stays_inside_on_windows(system, base):
    """Joined as Windows does it, whatever the parts of the name are."""
    parts = ['', '.', '..', '...', 'a', 'C:', 'C:x', '\\', '/', '\\\\host', '..\\', '../', ' ', ':']
    folders = 0
    for name in (a + b + c + d for a in parts for b in parts for c in parts for d in parts):
        try:
            folder = agent_folder(name)
        except ValueError:
            continue
        folders += 1
        assert ntpath.normpath(ntpath.join(base, folder)) == '\\'.join([ntpath.normpath(base), *filter(None, folder.split('/'))]), name
    assert folders >= 100
