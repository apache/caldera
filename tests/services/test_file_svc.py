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

import ast
import base64
import inspect
import itertools
import json
import logging
import os
import pytest
import re
import shutil
import struct
import subprocess
import uuid
import yaml

from aiohttp import web
from base64 import b64encode
from asyncio import Future
from unittest.mock import AsyncMock, MagicMock, Mock

import app
from app.data_encoders.base64_basic import Base64Encoder
from app.data_encoders.plain_text import PlainTextEncoder
from app.service.file_svc import FileSvc, MAX_FOLDER_NAME
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld
from app.utility.file_decryptor import decrypt


@pytest.fixture
def store_encoders(event_loop, data_svc):
    event_loop.run_until_complete(data_svc.store(PlainTextEncoder()))
    event_loop.run_until_complete(data_svc.store(Base64Encoder()))


@pytest.mark.usefixtures(
    'init_base_world',
    'store_encoders'
)
class TestFileService:

    @pytest.fixture
    def text_file(self, tmpdir):
        txt_str = 'Hello world!'
        f = tmpdir.mkdir('txt').join('test.txt')
        f.write(txt_str)
        assert f.read() == txt_str
        yield f

    def test_save_file(self, event_loop, file_svc, tmp_path):
        filename = "test_file.txt"
        payload = b'These are the file contents.'
        # Save temporary test file
        event_loop.run_until_complete(file_svc.save_file(filename, payload, tmp_path, encrypt=False))
        file_location = tmp_path / filename
        # Read file contents from saved file
        assert os.path.isfile(file_location)
        with open(file_location, "r") as file_contents:
            assert payload.decode("utf-8") == file_contents.read()

    @pytest.mark.parametrize('name', ['file', './file', '{folder}/file'])
    def test_save_file_keeps_an_existing_file(self, event_loop, file_svc, tmp_path, monkeypatch, name):
        """The new file goes into the first folder that has no file of this name, however the name is written."""
        monkeypatch.setattr('app.service.file_svc.itertools', MagicMock(chain=itertools.chain, count=lambda start: range(start, 10)))
        folder = tmp_path / 'folder'
        folder.mkdir()
        contents = {'folder': b'first', 'folder_2': b'second', 'folder_3': b'third'}
        for expected, content in contents.items():
            saved_in = event_loop.run_until_complete(
                file_svc.save_file(name.format(folder=folder), content, str(folder), encrypt=False, keep_existing=True))
            assert saved_in == str(tmp_path / expected)
        assert {path.parent.name: path.read_bytes() for path in tmp_path.rglob('file')} == contents

    def test_save_file_rejects_path_traversal(self, event_loop, file_svc, tmp_path):
        # save_file is reachable from the agent contact handlers (DNS, FTP, Gist,
        # Slack) with an attacker-controlled filename. A '../../...' basename
        # must NOT be allowed to escape target_dir, regardless of the encryption
        # setting. Regression test for the unauthenticated file-write primitive
        # that ended in pickle.loads on the next restart.
        payload = b'attacker bytes'
        # Avoid filesystem-resident paths like /etc/passwd as targets — the
        # post-condition guard would false-positive on any pre-existing system
        # file. Use names that cannot pre-exist by accident.
        traversal_attempts = [
            '../caldera-traversal-canary-1.bin',
            '../../caldera-traversal-canary-2.bin',
            '../../../../tmp/caldera-traversal-canary-3.bin',
        ]
        for evil in traversal_attempts:
            with pytest.raises(ValueError, match='escapes parent'):
                event_loop.run_until_complete(
                    file_svc.save_file(evil, payload, str(tmp_path), encrypt=False)
                )
            # Defense-in-depth: confirm the canary file the test name reserves
            # wasn't actually written (proves save_file rejected BEFORE the I/O,
            # not just that it raised after writing).
            resolved = os.path.realpath(os.path.join(str(tmp_path), evil))
            assert not os.path.exists(resolved), 'save_file wrote to %s before raising' % resolved

    def test_create_exfil_sub_directory(self, event_loop, file_svc):
        exfil_dir_name = 'unit-testing-Rocks'
        new_dir = event_loop.run_until_complete(file_svc.create_exfil_sub_directory(exfil_dir_name))
        assert os.path.isdir(new_dir)
        os.rmdir(new_dir)

    def test_read_write_result_file(self, tmpdir, file_svc):
        link_id = '12345'
        output = 'output testing unit'
        error = 'error testing unit'
        test_exit_code = '0'
        output_encoded = str(b64encode(json.dumps(dict(stdout=output, stderr=error, exit_code=test_exit_code)).encode()), 'utf-8')
        file_svc.write_result_file(link_id=link_id, output=output_encoded, location=tmpdir)

        expected_output = dict(stdout=output, stderr=error, exit_code=test_exit_code)
        output_data = file_svc.read_result_file(link_id=link_id, location=tmpdir)
        decoded_output_data = json.loads(base64.b64decode(output_data))
        assert decoded_output_data == expected_output

    def test_read_write_result_file_no_dict(self, tmpdir, file_svc):
        link_id = '12345'
        output = 'output testing unit'
        output_encoded = str(b64encode(output.encode()), 'utf-8')
        file_svc.write_result_file(link_id=link_id, output=output_encoded, location=tmpdir)

        expected_output = {'stdout': output, 'stderr': '', 'exit_code': ''}
        output_data = file_svc.read_result_file(link_id=link_id, location=tmpdir)
        decoded_output_data = json.loads(base64.b64decode(output_data))
        assert decoded_output_data == expected_output

    def test_read_write_result_file_no_base64(self, tmpdir, file_svc):
        link_id = '12345'
        output = 'output testing unit'
        file_svc.write_result_file(link_id=link_id, output=output, location=tmpdir)

        expected_output = {'stdout': output, 'stderr': '', 'exit_code': ''}
        output_data = file_svc.read_result_file(link_id=link_id, location=tmpdir)
        decoded_output_data = json.loads(base64.b64decode(output_data))
        assert decoded_output_data == expected_output

    def test_read_write_result_file_uuid_link_id(self, tmp_path, file_svc):
        """A result stored under a link id (a UUID) can be written and read back."""
        link_id = str(uuid.uuid4())
        output = 'output testing unit'
        file_svc.write_result_file(link_id=link_id, output=output, location=str(tmp_path))

        assert os.path.isfile(tmp_path / link_id)
        output_data = file_svc.read_result_file(link_id=link_id, location=str(tmp_path))
        decoded_output_data = json.loads(base64.b64decode(output_data))
        assert decoded_output_data == {'stdout': output, 'stderr': '', 'exit_code': ''}

    @pytest.mark.parametrize('link_id', [
        '../result-name-check',
        'nested/result-name-check',
        '..\\result-name-check',
        '',
        'result-name-check\x00',
        None,
        123,
    ])
    def test_write_result_file_requires_plain_file_name(self, tmp_path, file_svc, caplog, link_id):
        """A result whose name is not a plain file name is not written; a warning is logged."""
        results_dir = tmp_path / 'results'
        results_dir.mkdir()

        with caplog.at_level(logging.WARNING, logger='file_svc'):
            file_svc.write_result_file(link_id=link_id, output='output testing unit', location=str(results_dir))

        assert not (tmp_path / 'result-name-check').exists()
        assert list(results_dir.iterdir()) == []
        assert any(r.name == 'file_svc' and r.levelno == logging.WARNING for r in caplog.records)

    @pytest.mark.parametrize('link_id', [
        '../result-name-check',
        'nested/../../result-name-check',
        '',
        'result-name-check\x00',
        None,
        123,
        ('result-name-check',),
    ])
    def test_read_result_file_requires_plain_file_name(self, tmp_path, file_svc, caplog, link_id):
        """Reading a result whose name is not a plain file name raises FileNotFoundError."""
        results_dir = tmp_path / 'results'
        (results_dir / 'nested').mkdir(parents=True)
        (tmp_path / 'result-name-check').write_text('output testing unit')

        with caplog.at_level(logging.WARNING, logger='file_svc'):
            with pytest.raises(FileNotFoundError):
                file_svc.read_result_file(link_id=link_id, location=str(results_dir))

        assert any(r.name == 'file_svc' and r.levelno == logging.WARNING for r in caplog.records)

    def test_write_result_file_absolute_name_not_written(self, tmp_path, file_svc, caplog):
        """An absolute path given as a result name is not written; a warning is logged."""
        results_dir = tmp_path / 'results'
        results_dir.mkdir()
        target = tmp_path / 'result-name-check'

        with caplog.at_level(logging.WARNING, logger='file_svc'):
            file_svc.write_result_file(link_id=str(target), output='output testing unit', location=str(results_dir))

        assert not target.exists()
        assert list(results_dir.iterdir()) == []
        assert any(r.name == 'file_svc' and r.levelno == logging.WARNING for r in caplog.records)

    def test_read_result_file_absolute_name_not_read(self, tmp_path, file_svc, caplog):
        """An absolute path given as a result name is not read; a warning is logged."""
        results_dir = tmp_path / 'results'
        results_dir.mkdir()
        target = tmp_path / 'result-name-check'
        target.write_text('output testing unit')

        with caplog.at_level(logging.WARNING, logger='file_svc'):
            with pytest.raises(FileNotFoundError):
                file_svc.read_result_file(link_id=str(target), location=str(results_dir))

        assert any(r.name == 'file_svc' and r.levelno == logging.WARNING for r in caplog.records)

    def test_upload_decode_plaintext(self, event_loop, file_svc, data_svc):
        content = b'this will be encoded and decoded as plaintext'
        self._test_upload_file_with_encoding(event_loop, file_svc, data_svc, encoding='plain-text', upload_content=content,
                                             decoded_content=content)

    def test_upload_decode_b64(self, event_loop, file_svc, data_svc):
        original_content = b'this will be encoded and decoded as base64'
        upload_content = b64encode(original_content)
        self._test_upload_file_with_encoding(event_loop, file_svc, data_svc, encoding='base64', upload_content=upload_content,
                                             decoded_content=original_content)

    def test_download_plaintext_file(self, event_loop, file_svc, data_svc):
        payload_content = b'plaintext content'
        self._test_download_file_with_encoding(event_loop, file_svc, data_svc, encoding='plain-text',
                                               original_content=payload_content, encoded_content=payload_content)

    def test_download_base64_file(self, event_loop, file_svc, data_svc):
        payload_content = b'b64 content'
        self._test_download_file_with_encoding(event_loop, file_svc, data_svc, encoding='base64',
                                               original_content=payload_content,
                                               encoded_content=b64encode(payload_content))

    @pytest.fixture
    def payloads(self, data_svc, tmp_path, monkeypatch):
        """A file service of its own that finds real files, and nothing of what other tests replaced."""
        (tmp_path / 'payloads').mkdir()
        for path in ('payloads/payload.go', 'payloads/agent.go-linux', 'payloads/plain.txt.xored', 'outside'):
            (tmp_path / path).write_bytes(b'content')
        monkeypatch.chdir(tmp_path)
        monkeypatch.setitem(BaseService._services, 'file_svc', None)  # the service that is there now comes back after the test
        yield FileSvc()

    @staticmethod
    def _packer(rename):
        async def pack(name, contents):
            return rename(name), contents
        return MagicMock(Packer=lambda file_svc: MagicMock(pack=pack))

    @pytest.mark.parametrize('headers, expected', [
        (dict(file='special.go', name='chosen'), 'chosen'),
        (dict(file='special.go'), 'implant'),
        (dict(file='plain.txt.xored'), 'plain.txt'),
    ])
    async def test_get_file_keeps_the_requested_display_name(self, payloads, headers, expected):
        payloads.special_payloads['special.go'] = AsyncMock(return_value=('payload.go', 'implant'))
        assert (await payloads.get_file(headers))[2] == expected

    @pytest.mark.parametrize('implant_name', ['splunkd', 'another-name'])
    @pytest.mark.parametrize('file', ['agent.go', 'packer:agent.go'])
    async def test_an_agent_has_the_name_from_the_settings(self, payloads, app_svc, contact_svc, monkeypatch, file, implant_name):
        """Whatever the user sets as the name of an agent, a download gives it, packed or not."""
        monkeypatch.setitem(BaseWorld._app_configuration, 'agents', dict(BaseWorld.get_config(name='agents'), implant_name=implant_name))
        payloads.special_payloads['agent.go'] = lambda headers: app_svc.retrieve_compiled_file(headers['file'], headers['platform'], location='payloads')
        payloads.packers['packer'] = self._packer(lambda name: name)
        assert await payloads.get_file(dict(file=file, platform='linux')) == ('agent.go-linux', b'content', implant_name)

    @pytest.mark.parametrize('implant_name, expected', [
        ('splunkd', 'splunkd'),      # a plain name is used
        (1234, '1234'),              # a number the user set is used
        ('', 'agent.go-linux'),      # empty -> the name of the file itself
        (None, 'agent.go-linux'),    # the setting missing -> the name of the file itself
        ('../evil', 'agent.go-linux'),   # an unusable name -> the name of the file itself
    ])
    async def test_an_agent_download_works_for_any_setting(self, payloads, app_svc, contact_svc, monkeypatch, implant_name, expected):
        """Whatever the user set as an agent name, or nothing, a download still comes back with a usable file name."""
        agents = dict(BaseWorld.get_config(name='agents'))
        agents.pop('implant_name', None)
        if implant_name is not None:
            agents['implant_name'] = implant_name
        monkeypatch.setitem(BaseWorld._app_configuration, 'agents', agents)
        payloads.special_payloads['agent.go'] = lambda headers: app_svc.retrieve_compiled_file(headers['file'], headers['platform'], location='payloads')
        assert (await payloads.get_file(dict(file='agent.go', platform='linux')))[2] == expected

    async def test_get_file_keeps_a_uuid_obfuscation_name(self, payloads, monkeypatch):
        """A payload fetched by its id keeps its obfuscation name, not the name of the file on disk."""
        monkeypatch.setattr(payloads, 'is_uuid4', lambda p: p == 'the-id')
        monkeypatch.setattr(payloads, 'get_payload_name_from_uuid', lambda p: ('real.sh', 'shown.sh'))
        payloads.read_file = AsyncMock(side_effect=lambda name, location='payloads': (name, b''))
        assert (await payloads.get_file(dict(file='the-id')))[2] == 'shown.sh'

    @pytest.mark.parametrize('headers, expected', [(dict(), 'packed.exe'), (dict(name='chosen'), 'chosen')])
    async def test_a_packer_can_rename_a_file(self, payloads, headers, expected):
        payloads.packers['packer'] = self._packer(lambda name: 'packed.exe')
        assert await payloads.get_file(dict(file='packer:payload.go', **headers)) == ('packed.exe', b'content', expected)

    @pytest.mark.parametrize('name', ['my file', ' caf\u00e9 ', 'x.xored', '.xored', '..xored', '...xored', 'a;b', 'n' * MAX_FOLDER_NAME])
    async def test_get_file_returns_the_requested_name_unchanged(self, payloads, name):
        assert (await payloads.get_file(dict(file='payload.go', name=name)))[2] == name

    async def test_get_file_gives_one_file_name_whatever_a_header_holds(self, payloads, tmp_path):
        """Try every header that get_file reads: the name in the answer is always that of one file, or there is no answer."""
        read = set(re.findall(r"""headers(?:\.get\(|\[)['"]([^'"]+)['"]""", inspect.getsource(FileSvc.get_file)))
        assert {'file', 'name'} <= read
        refused = {header: 0 for header in read}
        texts = ['../outside', 'a/b', 'a\\b', str(tmp_path / 'outside'), '..', '.', 'a\x00b', 'a\nb', 'a\r\nb', 'a\tb', 'a\x7fb', 'a"b',
                 'a\udc80b', 'n' * (MAX_FOLDER_NAME + 1), '\u00e9' * MAX_FOLDER_NAME]
        for header, text in itertools.product(sorted(read), texts):
            try:
                name = (await payloads.get_file({'file': 'payload.go', header: text}))[2]
            except (ValueError, FileNotFoundError):
                refused[header] += 1
            else:
                assert name == 'payload.go', (header, text)
        assert refused['file'] == refused['name'] == len(texts)

    def test_pack_file(self, event_loop, mocker, tmpdir, file_svc, data_svc):
        payload = 'unittestpayload'
        payload_content = b'content'
        new_payload_content = b'new_content'
        packer_name = 'test'

        # create temp files
        file = tmpdir.join(payload)
        file.write(payload_content)

        # start mocking up methods
        packer = mocker.Mock(return_value=Future())
        packer.return_value = packer
        packer.pack = AsyncMock(return_value=(payload, new_payload_content))
        data_svc.locate = AsyncMock(return_value=[])
        module = mocker.Mock()
        module.Packer = packer
        file_svc.packers[packer_name] = module
        file_svc.data_svc = data_svc
        file_svc.read_file = AsyncMock(return_value=(payload, payload_content))

        file_path, content, display_name = event_loop.run_until_complete(file_svc.get_file(headers=dict(file='%s:%s' % (packer_name, payload))))

        packer.pack.assert_called_once()
        assert payload == file_path
        assert content == new_payload_content

    def test_xored_filename_removal(self, event_loop, mocker, tmpdir, file_svc, data_svc):
        payload = 'unittestpayload.exe.xored'
        payload_content = b'content'
        new_payload_content = b'new_content'
        packer_name = 'test_xored_filename_removal'
        expected_display_name = 'unittestpayload.exe'

        # create temp files
        file = tmpdir.join(payload)
        file.write(payload_content)

        # start mocking up methods
        packer = mocker.Mock(return_value=Future())
        packer.return_value = packer
        packer.pack = AsyncMock(return_value=(payload, new_payload_content))
        data_svc.locate = AsyncMock(return_value=[])
        module = mocker.Mock()
        module.Packer = packer
        file_svc.packers[packer_name] = module
        file_svc.data_svc = data_svc
        file_svc.read_file = AsyncMock(return_value=(payload, payload_content))

        file_path, content, display_name = event_loop.run_until_complete(file_svc.get_file(headers=dict(file='%s:%s' % (packer_name, payload))))

        packer.pack.assert_called_once()
        assert payload == file_path
        assert content == new_payload_content
        assert display_name == expected_display_name

    def test_upload_file(self, event_loop, file_svc):
        upload_dir = event_loop.run_until_complete(file_svc.create_exfil_sub_directory('test-upload'))
        upload_filename = 'uploadedfile.txt'
        upload_content = b'this is a test upload file'
        event_loop.run_until_complete(file_svc.save_file(upload_filename, upload_content, upload_dir, encrypt=False))
        uploaded_file_path = os.path.join(upload_dir, upload_filename)
        assert os.path.isfile(uploaded_file_path)
        with open(uploaded_file_path, 'rb') as file:
            written_data = file.read()
        assert written_data == upload_content
        os.remove(uploaded_file_path)
        os.rmdir(upload_dir)

    def test_multipart_upload_rejects_invalid_filename(self, event_loop, file_svc, tmp_path):
        """Regression test for #3267: save_multipart_file_upload must raise HTTPBadRequest
        when a field filename fails _validate_filename (e.g. path traversal attempt '../evil.txt').
        """
        # Build a fake multipart field with a path-traversal filename
        fake_field = MagicMock()
        fake_field.filename = '../evil.txt'
        fake_field.read = AsyncMock(return_value=b'evil content')

        # Build a fake multipart reader whose next() returns the bad field then None
        fake_reader = MagicMock()
        fake_reader.next = AsyncMock(side_effect=[fake_field, None])

        # Build a fake request whose multipart() returns the reader
        fake_request = MagicMock()
        fake_request.multipart = AsyncMock(return_value=fake_reader)
        fake_request.headers = {}

        with pytest.raises(web.HTTPBadRequest):
            event_loop.run_until_complete(
                file_svc.save_multipart_file_upload(fake_request, str(tmp_path))
            )

    def test_encrypt_upload(self, event_loop, file_svc):
        upload_dir = event_loop.run_until_complete(file_svc.create_exfil_sub_directory('test-encrypted-upload'))
        upload_filename = 'encryptedupload.txt'
        upload_content = b'this is a test upload file'
        event_loop.run_until_complete(file_svc.save_file(upload_filename, upload_content, upload_dir))
        uploaded_file_path = os.path.join(upload_dir, upload_filename)
        decrypted_file_path = upload_filename + '_decrypted'
        config_to_use = 'conf/default.yml'
        with open(config_to_use, encoding='utf-8') as conf:
            config = list(yaml.load_all(conf, Loader=yaml.FullLoader))[0]
        decrypt(uploaded_file_path, config, output_file=decrypted_file_path)
        assert os.path.isfile(decrypted_file_path)
        with open(decrypted_file_path, 'rb') as decrypted_file:
            decrypted_data = decrypted_file.read()
        assert decrypted_data == upload_content
        os.remove(uploaded_file_path)
        os.remove(decrypted_file_path)
        os.rmdir(upload_dir)

    def test_walk_file_path_exists_nonxor(self, event_loop, text_file, file_svc):
        ret = event_loop.run_until_complete(file_svc.walk_file_path(text_file.dirname, text_file.basename))
        assert ret == text_file

    def test_walk_file_path_notexists(self, event_loop, text_file, file_svc):
        ret = event_loop.run_until_complete(file_svc.walk_file_path(text_file.dirname, 'not-a-real.file'))
        assert ret is None

    def test_walk_file_path_xor_fn(self, event_loop, tmpdir, file_svc):
        f = tmpdir.mkdir('txt').join('xorfile.txt.xored')
        f.write("test")
        ret = event_loop.run_until_complete(file_svc.walk_file_path(f.dirname, 'xorfile.txt'))
        assert ret == f

    def test_remove_xored_extension(self, file_svc):
        test_value = 'example_file.exe.xored'
        expected_value = 'example_file.exe'
        ret = file_svc.remove_xored_extension(test_value)
        assert ret == expected_value

    def test_remove_xored_extension_to_non_xored_file(self, file_svc):
        test_value = 'example_file.exe'
        expected_value = 'example_file.exe'
        ret = file_svc.remove_xored_extension(test_value)
        assert ret == expected_value

    def test_add_xored_extension(self, file_svc):
        test_value = 'example_file.exe'
        expected_value = 'example_file.exe.xored'
        ret = file_svc.add_xored_extension(test_value)
        assert ret == expected_value

    def test_add_xored_extension_to_xored_file(self, file_svc):
        test_value = 'example_file.exe.xored'
        expected_value = 'example_file.exe.xored'
        ret = file_svc.add_xored_extension(test_value)
        assert ret == expected_value

    def test_is_extension_xored_true(self, file_svc):
        test_value = 'example_file.exe.xored'
        ret = file_svc.is_extension_xored(test_value)
        assert ret is True

    def test_is_extension_xored_false(self, file_svc):
        test_value = 'example_file.exe'
        ret = file_svc.is_extension_xored(test_value)
        assert ret is False

    def test_sanitize_ldflag_value(self, file_svc):
        safe_values = [
            'safevalue',
            'SAFE29VALUE',
            '_safe_',
            's-a-f-e.s_a_f_e.2',
            '1234567890'
        ]
        for value in safe_values:
            assert value == file_svc.sanitize_ldflag_value('contact', value)
            assert value == file_svc.sanitize_ldflag_value('group', value)
            assert value == file_svc.sanitize_ldflag_value('genericparam', value)

        safe_server_values = [
            'http://localhost',
            'https://localhost:8443',
            'https://127.0.0.1:8443/home.html',
            'https://some.domain.net:8443/home%20test.html',
            'https://_underscore.domain-with-dash.net:8443/home+test.html',
        ]
        for value in safe_server_values:
            assert value == file_svc.sanitize_ldflag_value('server', value)
            assert value == file_svc.sanitize_ldflag_value('http', value)

        safe_socket_values = [
            'localhost:1234',
            '10.10.10.10.:8888',
            'f.q.d.n:443',
            'domain-with-dash.net:443',
        ]
        for value in safe_socket_values:
            assert value == file_svc.sanitize_ldflag_value('socket', value)

        unsafe_values = [
            'unsafe with spaces',
            'unsafe,comma',
            'unsafe;semicolon',
            'unsafe!',
            'unsafe&&test',
            'unsafe||test',
            'unsafe>test',
            'unsafe<test',
            'unsafe$(test)',
            'unsafe~/test',
            'unsafe%test+',
        ]
        for value in unsafe_values:
            with pytest.raises(Exception) as e_info:
                file_svc.sanitize_ldflag_value('group', value)
            assert str(e_info.value) == 'Invalid characters in group LDFLAG value: {}'.format(value)

        unsafe_server_values = [
            'http://localhost||test',
            'https://localhost:8443 space',
            'https://localhost:8443@',
            'https://localhost:8443"test',
            'https://localhost:8443\'test',
            'https://127.0.0.1:8443/home.html$(test)',
            'https://some.domain.net:8443/home%20test.html && test',
            'https://_underscore.domain-with-dash.net:8443/home+test.html; test',
        ]
        for value in unsafe_server_values:
            with pytest.raises(Exception) as e_info:
                file_svc.sanitize_ldflag_value('server', value)
            assert str(e_info.value) == 'Invalid characters in server LDFLAG value: {}'.format(value)

            with pytest.raises(Exception) as e_info:
                file_svc.sanitize_ldflag_value('http', value)
            assert str(e_info.value) == 'Invalid characters in http LDFLAG value: {}'.format(value)

        unsafe_socket_values = [
            'localhost:8888||test',
            '127.0.0.1:8443 space',
            'domain.com:8443@',
            'localhost:8443"test',
            'localhost:8443\'test',
            '127.0.0.1:8443$(test)',
            'some.domain.net:8443 && test',
            'domain-with-dash.net:8443; test',
        ]
        for value in unsafe_socket_values:
            with pytest.raises(Exception) as e_info:
                file_svc.sanitize_ldflag_value('socket', value)
            assert str(e_info.value) == 'Invalid characters in socket LDFLAG value: {}'.format(value)

    def test_compile_go_does_not_leak_build_env_into_server(self, event_loop, file_svc, monkeypatch):
        """compile_go must build with a private copy of the environment: the Go
        build variables it sets (GOARCH, GOOS and any cflags) reach the build
        subprocess, but the running server's own os.environ is left untouched.
        This is the case that was reported.
        """
        # Start from a known state so the values below are genuinely new.
        for key in ('GOARCH', 'GOOS', 'CGO_ENABLED', 'CC'):
            monkeypatch.delenv(key, raising=False)

        captured = {}

        def fake_check_output(args, cwd=None, env=None):
            captured['args'] = list(args)
            captured['cwd'] = cwd
            captured['env'] = env
            return b''

        monkeypatch.setattr('subprocess.check_output', fake_check_output)

        before = dict(os.environ)
        try:
            event_loop.run_until_complete(
                file_svc.compile_go('windows', 'agent.exe', 'main.go', arch='386',
                                    cflags='CGO_ENABLED=1 CC=clang', loop=event_loop)
            )

            # The reporter's exact condition, plus the siblings compile_go sets.
            assert 'GOARCH' not in os.environ
            assert 'GOOS' not in os.environ
            assert 'CGO_ENABLED' not in os.environ
            assert 'CC' not in os.environ
            # Nothing else changed either: the server environment is identical.
            assert dict(os.environ) == before
            # The build still received its settings, through a private mapping.
            assert captured['env'] is not os.environ
            assert captured['env']['GOARCH'] == '386'
            assert captured['env']['GOOS'] == 'windows'
            assert captured['env']['CGO_ENABLED'] == '1'
            assert captured['env']['CC'] == 'clang'
        finally:
            # Undo any leak so a failing run here cannot contaminate later tests.
            for key in set(os.environ) - set(before):
                del os.environ[key]
            for key, value in before.items():
                if os.environ.get(key) != value:
                    os.environ[key] = value

    @pytest.mark.parametrize('of_server', [None, '0', '1'])
    @pytest.mark.parametrize('cflags', ['', 'CC=clang', 'CGO_ENABLED=0', 'CGO_ENABLED=1', 'CGO_ENABLED=1 CC=clang'])
    async def test_compile_go_uses_c_code_only_when_told(self, file_svc, monkeypatch, cflags, of_server):
        """The caller decides, then the environment of the server. If neither says anything, the program needs no C library."""
        monkeypatch.delenv('CGO_ENABLED', raising=False)
        if of_server is not None:
            monkeypatch.setenv('CGO_ENABLED', of_server)
        run = Mock(return_value=b'')
        monkeypatch.setattr('subprocess.check_output', run)
        for platform, arch in itertools.product(('linux', 'darwin', 'windows'), ('amd64', 'arm64')):
            await file_svc.compile_go(platform, 'agent', 'agent.go', arch=arch, cflags=cflags)
        asked = dict(flag.split('=') for flag in cflags.split()).get('CGO_ENABLED')
        assert [call.kwargs['env']['CGO_ENABLED'] for call in run.call_args_list] == [asked or of_server or '0'] * 6

    async def test_compile_go_builds_programs_that_need_no_c_library(self, file_svc, monkeypatch, tmp_path):
        """A real build of a program that uses the network, on a computer where Go would add C code."""
        monkeypatch.setenv('GOCACHE', str(tmp_path / 'cache'))
        monkeypatch.delenv('CGO_ENABLED', raising=False)
        asked = shutil.which('go') and subprocess.run(['go', 'env', 'GOHOSTOS', 'GOHOSTARCH', 'CGO_ENABLED'], capture_output=True, text=True).stdout.split()
        if not asked or (asked[0], asked[2]) != ('linux', '1'):
            pytest.skip('Go adds C code only to programs for the system it runs on, if that has a C compiler')
        (tmp_path / 'agent.go').write_text('package main\n\nimport "net"\n\nfunc main() { net.Dial("tcp", "localhost:1") }\n')
        await file_svc.compile_go('linux', str(tmp_path / 'agent'), 'agent.go', arch=asked[1], build_dir=str(tmp_path))
        program = (tmp_path / 'agent').read_bytes()
        table, (size, count) = struct.unpack_from('<Q', program, 32)[0], struct.unpack_from('<HH', program, 54)  # its program headers
        kinds = {struct.unpack_from('<I', program, table + size * number)[0] for number in range(count)}
        loaded, loader = 1, 3  # what goes into memory, and the program that finds the libraries
        assert loaded in kinds and loader not in kinds

    @staticmethod
    def _test_download_file_with_encoding(event_loop, file_svc, data_svc, encoding, original_content, encoded_content):
        filename = 'testencodedpayload.txt'
        file_svc.read_file = AsyncMock(return_value=(filename, original_content))
        file_svc.data_svc = data_svc
        file_path, content, display_name = event_loop.run_until_complete(
            file_svc.get_file(headers={'file': filename, 'x-file-encoding': encoding})
        )
        assert file_path == filename
        assert content == encoded_content
        assert display_name == filename

    @staticmethod
    def _test_upload_file_with_encoding(event_loop, file_svc, data_svc, encoding, upload_content, decoded_content):
        file_svc.data_svc = data_svc
        upload_dir = event_loop.run_until_complete(file_svc.create_exfil_sub_directory('testencodeduploaddir'))
        upload_filename = 'testencodedupload.txt'
        event_loop.run_until_complete(file_svc.save_file(upload_filename, upload_content, upload_dir, encrypt=False,
                                      encoding=encoding))
        uploaded_file_path = os.path.join(upload_dir, upload_filename)
        assert os.path.isfile(uploaded_file_path)
        with open(uploaded_file_path, 'rb') as file:
            written_data = file.read()
        assert written_data == decoded_content
        os.remove(uploaded_file_path)
        os.rmdir(upload_dir)


def _app_source_files():
    """Every .py file of the installed app package, discovered at run time."""
    root = os.path.dirname(os.path.abspath(app.__file__))
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d != '__pycache__']
        for filename in filenames:
            if filename.endswith('.py'):
                yield os.path.join(dirpath, filename)


class _ProcessEnvironmentLeakFinder(ast.NodeVisitor):
    """Flags source that aliases or mutates the live process environment.

    The only safe way to build a child-process environment is a plain-dict
    copy -- dict(os.environ) or os.environ.copy(). A shallow copy
    (copy.copy / copy.deepcopy), a bare name bound to os.environ, or an
    in-place mutation of os.environ all stay tied to the running server and
    leak settings into it.
    """

    _MUTATING_METHODS = frozenset({'update', 'pop', 'popitem', 'setdefault', 'clear'})

    def __init__(self):
        self.findings = []

    @staticmethod
    def _is_os_environ(node):
        return (isinstance(node, ast.Attribute) and node.attr == 'environ'
                and isinstance(node.value, ast.Name) and node.value.id == 'os')

    def visit_Call(self, node):
        func = node.func
        if (isinstance(func, ast.Attribute) and func.attr in ('copy', 'deepcopy')
                and isinstance(func.value, ast.Name) and func.value.id == 'copy'
                and node.args and self._is_os_environ(node.args[0])):
            self.findings.append((node.lineno, 'copy.%s(os.environ) stays bound to the process environment' % func.attr))
        if (isinstance(func, ast.Attribute) and func.attr in self._MUTATING_METHODS
                and self._is_os_environ(func.value)):
            self.findings.append((node.lineno, 'os.environ.%s(...) mutates the process environment' % func.attr))
        self.generic_visit(node)

    def visit_Assign(self, node):
        for target in node.targets:
            if isinstance(target, ast.Subscript) and self._is_os_environ(target.value):
                self.findings.append((node.lineno, 'os.environ[...] = ... mutates the process environment'))
            if isinstance(target, ast.Name) and self._is_os_environ(node.value):
                self.findings.append((node.lineno, 'binding os.environ to a name aliases the process environment'))
        self.generic_visit(node)

    def visit_AugAssign(self, node):
        if isinstance(node.target, ast.Subscript) and self._is_os_environ(node.target.value):
            self.findings.append((node.lineno, 'os.environ[...] <op>= ... mutates the process environment'))
        self.generic_visit(node)

    def visit_Delete(self, node):
        for target in node.targets:
            if isinstance(target, ast.Subscript) and self._is_os_environ(target.value):
                self.findings.append((node.lineno, 'del os.environ[...] mutates the process environment'))
        self.generic_visit(node)


class TestProcessEnvironmentIsolation:
    """Type-level guard for a class of bug: core code that
    spawns a build or child process must copy os.environ into a private mapping,
    never alias or mutate the live process environment (which would leak build
    settings into the running server). Discovers every app module at run time
    and scans its syntax tree, so it also covers code added later.
    """

    def test_no_core_module_aliases_or_mutates_process_environment(self):
        offenders = []
        for path in _app_source_files():
            with open(path, encoding='utf-8') as handle:
                tree = ast.parse(handle.read(), filename=path)
            finder = _ProcessEnvironmentLeakFinder()
            finder.visit(tree)
            offenders.extend('%s:%d: %s' % (path, lineno, reason) for lineno, reason in finder.findings)
        assert not offenders, 'process-environment leak(s) found:\n' + '\n'.join(offenders)
