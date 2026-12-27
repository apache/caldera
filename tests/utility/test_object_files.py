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

from unittest.mock import Mock

import pytest

from app.utility.config_util import MAX_NAME_BYTES
from app.utility.object_files import can_be_file_name, find_object_file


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
