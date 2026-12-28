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

import asyncio
import io
import os
import pathlib
import tempfile
import threading
from aiohttp import FormData
from http import HTTPStatus
from unittest import mock
from urllib.parse import quote

from app.api.v2.handlers.payload_api import PayloadApi
from app.service.data_svc import DataService
from app.utility.base_service import BaseService

import pytest


@pytest.fixture
def expected_payload_file_paths():
    """
    Generates (and deletes) real dummy files because the payload API looks for payload files in
    "data/payloads" and/or in "plugins/<plugin-name>/payloads".
    :return: A set of relative paths of dummy payloads.
    """
    directory = "data/payloads"
    os.makedirs(directory, exist_ok=True)

    file_paths = set()
    current_working_dir = os.getcwd()

    try:
        for _ in range(3):
            fd, file_path = tempfile.mkstemp(prefix="payload_", dir=directory)
            os.close(fd)
            relative_path = os.path.relpath(file_path, start=current_working_dir)
            file_paths.add(relative_path)
        yield file_paths
    finally:
        for file_path in file_paths:
            os.remove(file_path)


@pytest.fixture
def expected_payload_file_names(expected_payload_file_paths):
    return {os.path.basename(path) for path in expected_payload_file_paths}


# Return n 0x01 bytes
def _mock_urandom(n):
    return b'\x01' * n


class TestPayloadsApi:
    async def test_get_payloads(self, api_v2_client, api_cookies, expected_payload_file_names):
        resp = await api_v2_client.get('/api/v2/payloads', cookies=api_cookies)
        payload_file_names = await resp.json()
        assert len(payload_file_names) >= len(expected_payload_file_names)

        filtered_payload_file_names = {  # Excluding any other real files in data/payloads...
            file_name for file_name in payload_file_names
            if file_name in expected_payload_file_names
        }

        assert filtered_payload_file_names == expected_payload_file_names

    @pytest.mark.parametrize('query_name', ['payload_', 'PAYLOAD_'])
    async def test_get_payloads_name_filter(self, api_v2_client, api_cookies, expected_payload_file_names, query_name):
        resp = await api_v2_client.get(f'/api/v2/payloads?name={query_name}', cookies=api_cookies)
        assert resp.status == HTTPStatus.OK
        payload_file_names = await resp.json()

        # All expected payloads should be present
        assert expected_payload_file_names <= set(payload_file_names)
        # Every returned payload must match the filter (no false positives)
        assert all('payload_' in pathlib.PurePath(p).name.lower() for p in payload_file_names)

    async def test_get_payloads_name_filter_no_match(self, api_v2_client, api_cookies):
        resp = await api_v2_client.get('/api/v2/payloads?name=__no_match_xyzzy__', cookies=api_cookies)
        assert resp.status == HTTPStatus.OK
        assert await resp.json() == []

    async def test_get_payloads_name_filter_with_sort_and_add_path(
            self, api_v2_client, api_cookies, expected_payload_file_names):
        resp = await api_v2_client.get('/api/v2/payloads?name=payload_&sort=true&add_path=true', cookies=api_cookies)
        assert resp.status == HTTPStatus.OK
        payload_paths = await resp.json()

        # Results should be sorted
        assert payload_paths == sorted(payload_paths)
        # Every returned path's filename must match the filter
        assert all('payload_' in pathlib.PurePath(p).name.lower() for p in payload_paths)
        # Results should contain paths (not bare filenames)
        assert all(os.sep in p or '/' in p for p in payload_paths)

    async def test_unauthorized_get_payloads(self, api_v2_client):
        resp = await api_v2_client.get('/api/v2/payloads')
        assert resp.status == HTTPStatus.UNAUTHORIZED

    @mock.patch.object(pathlib.Path, 'rename')
    async def test_post_payloads(self, mock_rename, api_v2_client, api_cookies):
        file_data = bytes([0x01, 0x23, 0x45, 0x67, 0x89, 0xab, 0xcd, 0xef])
        header_data = b'%userencryptedpayload%' + (b'\x01' * 48)  # 32-byte key + 16-byte IV
        ciphertext = bytes([0x9d, 0x8f, 0xd1, 0xa1, 0x3d, 0x2e, 0xac, 0x17])
        with tempfile.TemporaryFile(mode='w+b') as tmp_file:
            tmp_file.write(file_data)
            tmp_file.flush()
            tmp_file.seek(0)

            m = mock.mock_open()
            with mock.patch.object(os, 'urandom', wraps=_mock_urandom):
                with mock.patch('builtins.open', m):
                    upload_data = FormData()
                    upload_data.add_field('file', tmp_file, filename='testpostpayload')
                    resp = await api_v2_client.post('/api/v2/payloads',
                                                    data=upload_data)
            assert resp.status == HTTPStatus.OK
            assert await resp.json() == dict(payloads=['testpostpayload'])
            mock_rename.assert_called_with('data/payloads/testpostpayload')
            (temp_path, mode), _ = m.call_args
            assert (os.path.dirname(temp_path), mode) == ('data/payloads', 'wb')
            m().write.assert_any_call(header_data)
            m().write.assert_any_call(ciphertext)
            m().write.assert_called_with(b'')

    async def test_uploads_at_the_same_time_are_all_kept(self, api_v2_client, api_cookies, tmp_path, monkeypatch):
        """All have the same name, and the server has written each of them before it answers the first."""
        def save_file(path, file):
            save(path, file)
            all_written.wait(timeout=30)

        monkeypatch.chdir(tmp_path)
        (tmp_path / 'data/payloads').mkdir(parents=True)
        save, all_written = PayloadApi._save_file, threading.Barrier(3)
        contents = [b'one', b'two', b'three']
        with mock.patch.object(PayloadApi, '_save_file', staticmethod(save_file)):
            responses = await asyncio.gather(*(self._upload(api_v2_client, 'tool', content) for content in contents))
        names = [(await response.json())['payloads'][0] for response in responses]
        assert {name: self._content(tmp_path, name) for name in names} == dict(zip(names, contents))
        assert set(names) == {'tool', 'tool_1', 'tool_2'} == {path.name for path in (tmp_path / 'data/payloads').iterdir()}

    async def test_an_upload_that_is_cut_off_changes_nothing(self, api_v2_client, api_cookies, tmp_path, monkeypatch):
        """Meanwhile, the payloads and their list are as before."""
        def save_half(path, file):
            save(path, io.BytesIO(file.read()[:2]))
            files.update({path.name: path.read_bytes() for path in folder.iterdir()})
            raise OSError('mock error')

        monkeypatch.chdir(tmp_path)
        folder, files, save = tmp_path / 'data/payloads', {}, PayloadApi._save_file
        folder.mkdir(parents=True)
        before = {name: name.encode() for name in ('tool', 'temp_tool', 'temp_tool_1')}
        for name, content in before.items():
            (folder / name).write_bytes(content)
        with mock.patch.object(PayloadApi, '_save_file', staticmethod(save_half)):
            assert (await self._upload(api_v2_client, 'tool', b'new')).status == 500
        assert {path.name: path.read_bytes() for path in folder.iterdir()} == before

        assert before.items() < files.items()
        for name, content in files.items():  # the server ends at this moment and starts again
            (folder / name).write_bytes(content)
        resp = await api_v2_client.get('/api/v2/payloads?exclude_plugins=true')
        assert set(await resp.json()) == set(before)
        await DataService.destroy()
        assert not list(folder.iterdir())

    @staticmethod
    async def _upload(client, name, content):
        data = FormData()
        data.add_field('file', content, filename=name)
        return await client.post('/api/v2/payloads', data=data)

    @staticmethod
    def _content(folder, name):
        return BaseService.get_service('file_svc')._read(folder / 'data/payloads' / name)

    def test_save_file(self):
        original_data = os.urandom(24*1024)
        with tempfile.NamedTemporaryFile() as fp:
            PayloadApi._save_file(fp.name, io.BytesIO(original_data))
            decrypted = BaseService.get_service('file_svc')._read(fp.name)
            assert decrypted == original_data

    async def test_delete_payloads(self, api_v2_client, api_cookies, tmp_path, monkeypatch):
        want_path = tmp_path.resolve() / 'data/payloads/testtodelete'
        want_path.parent.mkdir(parents=True)
        want_path.touch()
        monkeypatch.chdir(tmp_path)
        with mock.patch.object(os, 'remove') as mock_remove:
            resp = await api_v2_client.delete('/api/v2/payloads/testtodelete')
            mock_remove.assert_called_once_with(want_path)
            assert resp.status == 204

        # Test ValueError
        with mock.patch.object(os, 'remove', side_effect=ValueError('testvalueerror')) as mock_remove:
            resp = await api_v2_client.delete('/api/v2/payloads/testtodelete')
            assert resp.status == 404
            assert resp.reason == 'testvalueerror'

        # Test FileNotFoundError
        with mock.patch.object(os, 'remove', side_effect=FileNotFoundError()) as mock_remove:
            resp = await api_v2_client.delete('/api/v2/payloads/testtodelete')
            assert resp.status == 404
            assert resp.reason == 'Not Found'

        # Test PermissionError
        with mock.patch.object(os, 'remove', side_effect=PermissionError()) as mock_remove:
            resp = await api_v2_client.delete('/api/v2/payloads/testtodelete')
            assert resp.status == 403
            assert resp.reason == 'Permission denied.'

    @pytest.mark.parametrize('name', ['my tool.exe', 'my-tool(1).exe', 'My_tool.exe', 'mon outil é.exe', 'link', 'folder', '..', 'folder/inside'])
    async def test_delete_removes_only_the_payload_with_this_name(self, api_v2_client, api_cookies, tmp_path, monkeypatch, name):
        monkeypatch.chdir(tmp_path)
        payloads = tmp_path / 'data/payloads'
        (payloads / 'folder').mkdir(parents=True)
        (payloads / 'folder/inside').touch()
        for other in ('my_tool.exe', 'my-tool_1_.exe', 'mon_outil_é.exe', 'inside'):
            (payloads / other).touch()
        (payloads / 'link').symlink_to(payloads / 'my_tool.exe')
        before = set(payloads.rglob('*'))

        resp = await api_v2_client.delete('/api/v2/payloads/' + quote(name, safe=''))
        assert resp.status == 404
        assert set(payloads.rglob('*')) == before

        if name.endswith('.exe') and not (payloads / name).exists():  # some disks take my_tool.exe and My_tool.exe for the same
            (payloads / name).touch()  # as an older version stored it
            resp = await api_v2_client.delete('/api/v2/payloads/' + quote(name, safe=''))
            assert resp.status == 204
            assert set(payloads.rglob('*')) == before

    @pytest.mark.parametrize('stored', [['tool.exe.xored'], ['tool.exe', 'tool.exe.xored']])
    async def test_every_name_in_the_list_can_be_deleted(self, api_v2_client, api_cookies, tmp_path, monkeypatch, stored):
        """The list has the name of an encoded payload without the ending .xored. Of two files with one name in the list, the one with exactly this name goes first."""
        folder = tmp_path / 'data' / 'payloads'
        folder.mkdir(parents=True)
        for name in stored:
            (folder / name).touch()
        monkeypatch.chdir(tmp_path)

        for number in range(len(stored)):
            assert sorted(os.listdir(folder)) == stored[number:]
            resp = await api_v2_client.get('/api/v2/payloads', cookies=api_cookies, params=dict(exclude_plugins='true'))
            [name] = await resp.json()
            resp = await api_v2_client.delete('/api/v2/payloads/' + quote(name, safe=''), cookies=api_cookies)
            assert resp.status == HTTPStatus.NO_CONTENT
        assert os.listdir(folder) == []
