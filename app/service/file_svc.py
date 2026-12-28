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
import base64
import binascii
import contextlib
import itertools
import json
import os
import re
import subprocess
from datetime import datetime, timezone
from pathlib import PurePath
from typing import List, Optional

from aiohttp import web
from multidict import CIMultiDict
from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.backends import default_backend
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

from app.objects.c_agent import Agent
from app.objects.c_operation import Operation
from app.service.interfaces.i_file_svc import FileServiceInterface
from app.utility.base_service import BaseService
from app.utility.config_util import write_file
from app.utility.object_files import agent_folder
from app.utility.payload_encoder import xor_bytes

_SAFE_FILENAME_RE = re.compile(r'^[a-zA-Z0-9._\-]+$')
FILE_ENCRYPTION_FLAG = '%encrypted%'
MAX_FOLDER_NAME = 255  # characters of one byte: the longest name that the usual file systems of Linux, macOS and Windows take
URL_SANITIZATION_REGEX = re.compile(r'^[\w\-\.:%+/]+$')
ALLOWED_DEFAULT_LDFLAG_REGEX = re.compile(r'^[\w\-\.]+$')
ALLOWED_LDFLAG_REGEXES = {
    'server': URL_SANITIZATION_REGEX,
    'http': URL_SANITIZATION_REGEX,
    'socket': re.compile(r'^[\w\-\.:]+$')
}
USER_PAYLOAD_ENCRYPTION_FLAG = bytes('%userencryptedpayload%', encoding='utf-8')


class FileDecryptionError(Exception):
    """A stored file cannot be decrypted with the encryption key in use."""


class FileSvc(FileServiceInterface, BaseService):
    """The service that reads and writes the files of the server: payloads, results, and what agents send. It encrypts and decrypts them, and builds Go programs for plugins."""

    def __init__(self):
        self.log = self.add_service('file_svc', self)
        self.data_svc = self.get_service('data_svc')
        self.special_payloads = dict()
        self.encryptor = self._get_encryptor()
        self.encrypt_output = False if self.get_config('encrypt_files') is False else True
        self.packers = dict()

    async def get_file(self, headers):
        """Get a payload for an agent, made or changed as the request asks.

        The headers can also have 'name', the name for the download, 'xor_key' and 'x-file-encoding', which change the content, and what the maker of a payload reads,
        such as 'platform'.

        :param headers: 'file' is the name or id of the payload, with 'packer:' before it to have it packed
        :return: tuple of the name of the file, its content and the name for the download
        :raises KeyError: there is no 'file'
        :raises FileNotFoundError: there is no such payload
        :raises ValueError: 'name' is not a single file name
        :raises FileDecryptionError: the file was encrypted with another key
        """
        headers = CIMultiDict(headers)
        if 'file' not in headers:
            raise KeyError('File key was not provided')

        packer = None
        display_name = payload = headers.get('file')
        if ':' in payload:
            _, display_name = packer, payload = payload.split(':')
            headers['file'] = payload
        if any(payload.endswith(x) for x in [y for y in self.special_payloads if y.startswith('.')]):
            payload, display_name = await self._operate_extension(payload, headers)
        if self.is_uuid4(payload):
            payload, display_name = self.get_payload_name_from_uuid(payload)
        if payload in self.special_payloads:
            payload, display_name = await self.special_payloads[payload](headers)
        file_path, contents = await self.read_file(payload)
        if packer:
            if packer in self.packers:
                packed_path, contents = await self.get_payload_packer(packer).pack(file_path, contents)
                if packed_path != file_path:
                    file_path = display_name = packed_path
            else:
                self.log.warning('packer not available for payload, returning unpacked')
        if headers.get('xor_key'):
            xor_key = headers['xor_key']
            contents = xor_bytes(contents, xor_key.encode())
        # Keep the resolved name (the name header, the setting of an agent, a payload's obfuscation name)
        # when it is one usable file name; otherwise fall back to the name the file has, so a download always works.
        resolved = '' if display_name is None else str(display_name)
        if not self._is_plain_file_name(resolved):
            resolved = file_path
        display_name = self.remove_xored_extension(resolved)
        if headers.get('name'):
            display_name = headers.get('name')
            if not self._is_plain_file_name(display_name):
                raise ValueError('The name header has to be a single file name')
        contents = await self._perform_data_encoding(headers, contents)
        return file_path, contents, display_name

    async def save_file(self, filename, payload, target_dir, encrypt=True, encoding=None, keep_existing=False):
        """Write a file, encrypted if the server encrypts its files.

        :param filename: name of the file, or its path below target_dir
        :param payload: content as bytes
        :param target_dir: folder for the file; empty for the folder in which the server runs
        :param encrypt: False to write the content as it is
        :param encoding: name of the data encoder that the content went through; it is decoded first
        :param keep_existing: True to keep a file of the same name; the new one then goes into a folder beside it, whose name ends with a number
        :return: the folder that was used
        :raises ValueError: the file would be outside of target_dir
        """
        if encoding:
            payload = await self._decode_contents(payload, encoding)
        full_path = os.path.join(target_dir, filename)
        # Containment check — the resolved final path must not escape its parent.
        # save_file has two legitimate call modes:
        #   (1) target_dir + basename — sink mode, used by agent contact handlers
        #       (DNS, FTP, Gist, Slack) that take filename from upload metadata.
        #   (2) ''  + relative path  — path mode, used by ability/source managers
        #       that assemble paths from sanitised IDs.
        # Either mode is broken by a filename containing '..'. Resolving the final
        # path and checking it stays under the parent rejects both classes with one
        # check, without needing callers to know which mode they are using.
        parent = os.path.realpath(target_dir) if target_dir else os.path.realpath(os.getcwd())
        final = os.path.realpath(full_path)
        if final != parent and not final.startswith(parent + os.sep):
            raise ValueError('save_file: path %r escapes parent %r (filename=%r, target_dir=%r)'
                             % (final, parent, filename, target_dir))
        if keep_existing:  # nothing waits between this look and the write, so no other file can take the name
            name = os.path.relpath(final, parent)
            target_dir = self._folder_without(target_dir, name)
            full_path = os.path.join(target_dir, name)
        self._save(full_path, payload, encrypt)
        return target_dir

    async def create_exfil_sub_directory(self, dir_name):
        path = os.path.join(self.get_config('exfil_dir'), dir_name)
        if not os.path.exists(path):
            os.makedirs(path)
        return path

    def find_uploading_agent(self, sender: str) -> Optional[str]:
        """
        Find the known agent that sends a file. A host name and a paw may both hold a '-', so the text is not split.
        :param sender: how the agent names itself: '<host>-<paw>', or only its paw
        :return: the paw, or None if no agent of the server or of an operation fits
        """
        ram = self.data_svc.ram
        known = {(a.host, a.paw) for agents in (ram['agents'], *(op.agents for op in ram['operations'])) for a in agents}
        fitting = [(sender in (paw, '%s-%s' % (host, paw)), len(paw), paw) for host, paw in known
                   if sender == paw or sender.endswith('-%s' % paw)]
        return max(fitting)[-1] if fitting else None

    async def create_exfil_operation_directory(self, dir_name, agent_name):
        """
        Create the folder for a file of an agent: '<name>_<start>' of the running operation that holds the agent, or
        'no_running_operation_<now>'. A name that no folder can have is cut and gets a '_' for each character that is not ASCII.
        :param dir_name: the folder of the agent
        :param agent_name: the paw of the agent
        :return: the path of the folder
        """
        operation = self.find_running_operation(agent_name)
        name, start = (operation.name, operation.start) if operation else ('no_running_operation', datetime.now(timezone.utc))
        name = str(name).translate({ord(c): '_' for c in ':<>"/\\|?*\0'})
        end = start.strftime('_%Y-%m-%d_%H%M%SZ')
        path = os.path.join(dir_name, name + end)
        try:
            os.makedirs(path, exist_ok=True)
        except (OSError, UnicodeEncodeError):  # which names a folder can have depends on the file system
            path = os.path.join(dir_name, re.sub('[^ -~]', '_', name)[:MAX_FOLDER_NAME - len(end)] + end)
            os.makedirs(path, exist_ok=True)
        return path

    def find_running_operation(self, paw: str) -> Optional[Operation]:
        """
        Find the operation that the files of an agent belong to
        :param paw: the paw of the agent
        :return: the first operation that is not over and holds the agent, or None
        """
        return next((operation for operation in self.data_svc.ram['operations'] if operation.state not in operation.get_finished_states()
                     and paw in [agent.paw for agent in operation.agents]), None)

    @staticmethod
    def _validate_filename(name):
        """Validate that a filename contains only safe characters.
        Returns True if valid, False otherwise.
        """
        if not name or len(name) > 255:
            return False
        if '\x00' in name:
            return False
        if name == '.' or '..' in name or '/' in name or '\\' in name:
            return False
        if not _SAFE_FILENAME_RE.fullmatch(name):
            return False
        return True

    @staticmethod
    def _is_plain_file_name(name: str) -> bool:
        """Tell whether a text is the name of one file, which a download can give back unchanged.

        Spaces and accents are fine. A quotation mark is not: the answer to a download has the name between two of them.
        """
        if not isinstance(name, str):
            return False
        try:
            size = len(name.encode('utf-8'))
        except UnicodeEncodeError:
            return False
        return 0 < size <= MAX_FOLDER_NAME and name not in ('.', '..') and not re.search(r'[\x00-\x1f\x7f"/\\]', name)

    @staticmethod
    def _folder_without(folder, filename):
        """Get the folder, or the first of '<folder>_2', '<folder>_3' ..., that has no file of this name. It is created if needed."""
        for path in itertools.chain([folder], ('%s_%d' % (folder, number) for number in itertools.count(2))):
            if not os.path.lexists(os.path.join(path, filename)):
                os.makedirs(path, exist_ok=True)
                return path

    async def save_multipart_file_upload(self, request, target_dir, encrypt=True, keep_existing=False):
        """Save every file of a multipart request, as agents send them.

        :param request: the request; its header x-file-encoding names the data encoder that the files went through
        :param target_dir: folder for the files
        :param encrypt: False to write the files as they are
        :param keep_existing: True to keep files of the same name, see save_file()
        :return: an empty response, or None if something went wrong, which only the log shows
        :raises aiohttp.web.HTTPBadRequest: the name of a file has characters that are not allowed
        """
        try:
            reader = await request.multipart()
            headers = CIMultiDict(request.headers)
            while True:
                field = await reader.next()
                if not field:
                    break
                if not self._validate_filename(field.filename):
                    self.log.warning('Invalid filename rejected: %r', field.filename)
                    raise web.HTTPBadRequest(reason='Invalid filename: disallowed characters or path traversal')
                _, filename = os.path.split(field.filename)
                folder = await self.save_file(filename, bytes(await field.read()), target_dir, encrypt=encrypt,
                                              encoding=headers.get('x-file-encoding'), keep_existing=keep_existing)
                self.log.debug('Uploaded file %s/%s' % (folder, filename))
            return web.Response()
        except web.HTTPException:
            raise
        except Exception as e:
            self.log.debug('Exception uploading file: %s' % e)

    async def find_file_path(self, name, location=''):
        for plugin in await self.data_svc.locate('plugins', match=dict(enabled=True)):
            for subd in ['', 'data']:
                file_path = await self.walk_file_path(os.path.join('plugins', plugin.name, subd, location), name)
                if file_path:
                    return plugin.name, file_path
        file_path = await self.walk_file_path(os.path.join('data', location), name)
        if file_path:
            return None, file_path
        return None, await self.walk_file_path('%s' % location, name)

    async def read_file(self, name, location='payloads'):
        """Find a file by its name, in the enabled plugins first, and read it.

        :param name: name of the file; one that is stored with the ending .xored is found too
        :param location: folder to look in with its subfolders: first below each plugin and its data folder, then below the data folder, then by itself
        :return: tuple of the name and the content as bytes, readable whatever way it is stored
        :raises FileNotFoundError: there is no such file
        :raises FileDecryptionError: the file was encrypted with another key
        """
        _, file_name = await self.find_file_path(name, location=location)
        if file_name:
            return name, self._read_plain(file_name)
        raise FileNotFoundError

    def read_result_file(self, link_id, location='data/results'):
        """Read the stored output of a command. Output in another form is put into the form of today.

        :param link_id: id of the link, which is the name of the file
        :param location: folder with the results
        :return: base64 text of JSON with stdout, stderr and exit_code
        :raises FileNotFoundError: there is no result, or the id cannot be the name of a file
        :raises FileDecryptionError: the file was encrypted with another key
        """
        if not isinstance(link_id, str) or not self._validate_filename(link_id):
            self.log.warning('Result file name is not a plain file name, not reading: %.100r', link_id)
            raise FileNotFoundError('No result file for link id %.100r' % (link_id,))
        buf = self._read(os.path.join(location, link_id))
        decoded_buf = buf.decode('utf-8')
        try:
            json.loads(self.decode_bytes(decoded_buf))
            return decoded_buf
        except json.JSONDecodeError:
            results = json.dumps(dict(
                stdout=self.decode_bytes(decoded_buf, strip_newlines=False), stderr='', exit_code=''))
            return self.encode_string(str(results))
        except binascii.Error:
            results = json.dumps(dict(stdout=decoded_buf, stderr='', exit_code=''))
            return self.encode_string(str(results))

    def write_result_file(self, link_id, output, location='data/results'):
        """Store the output of a command, encrypted if the server encrypts its files. With an id that cannot be the name of a file, nothing is written and the log says so.

        :param link_id: id of the link, which becomes the name of the file
        :param output: base64 text, as read_result_file() returns it
        :param location: folder with the results
        """
        if not isinstance(link_id, str) or not self._validate_filename(link_id):
            self.log.warning('Result file name is not a plain file name, not writing: %.100r', link_id)
            return
        output = bytes(output, encoding='utf-8')
        self._save(os.path.join(location, link_id), output)

    async def add_special_payload(self, name, func):
        """
        Call a special function when specific payloads are downloaded

        :param name:
        :param func:
        :return:
        """
        if callable(func):  # Check to see if the passed function is already a callable function
            self.special_payloads[name] = func

    async def compile_go(self, platform, output, src_fle, arch='amd64', ldflags='-s -w', cflags='', buildmode='',
                         build_dir='.', loop=None):
        """Build a Go program without holding up the server. If the build fails, only the log shows it, and there is no new file.

        :param platform: operating system to build for, as Go names it (GOOS)
        :param output: path of the program to write
        :param src_fle: path of the Go source file, seen from build_dir
        :param arch: processor to build for, as Go names it (GOARCH)
        :param ldflags: options for the linker, as one text
        :param cflags: environment variables for the build, such as 'CGO_ENABLED=1 CC=clang', with one space between them
        :param buildmode: a whole option for the build, such as '-buildmode=c-shared'
        :param build_dir: folder in which the build runs
        :param loop: event loop to use instead of the current one
        :raises OSError: Go is not installed, or build_dir does not exist
        """
        # Build with a private copy of the environment. A shallow copy of
        # os.environ (copy.copy) stays bound to the process, so setting GOARCH,
        # GOOS or cflags on it would leak those into the running server; a plain
        # dict is detached from the process environment.
        env = dict(os.environ)
        # Go adds C code of its own when this computer has a C compiler. The program then starts only where the C library
        # is as new as here. A caller that needs C code says so in cflags.
        env.setdefault('CGO_ENABLED', '0')
        env['GOARCH'] = arch
        env['GOOS'] = platform
        if cflags:
            for cflag in cflags.split(' '):
                name, value = cflag.split('=')
                env[name] = value

        args = ['go', 'build']
        if buildmode:
            args.append(buildmode)
        if ldflags:
            args.extend(['-ldflags', "{}".format(ldflags)])

        args.extend(['-o', output, src_fle])

        loop = loop if loop else asyncio.get_event_loop()
        try:
            await loop.run_in_executor(None, lambda: subprocess.check_output(args, cwd=build_dir, env=env))
        except subprocess.CalledProcessError as e:
            self.log.warning('Problem building golang executable {}: {} '.format(src_fle, e))

    @staticmethod
    def sanitize_ldflag_value(param, value):
        """
        Validate that the specified LDFLAG value for the given parameter
        only contains safe characters.
        Raises a ValueError if disallowed characters are found.
        """
        if not ALLOWED_LDFLAG_REGEXES.get(param, ALLOWED_DEFAULT_LDFLAG_REGEX).fullmatch(value):
            raise ValueError('Invalid characters in %s LDFLAG value: %s' % (param, value))
        return value

    def get_payload_name_from_uuid(self, payload):
        """Find the payload that has an id in the payload configuration.

        :param payload: id of the payload
        :return: tuple of its name and the name to show, which is its obfuscation name if it has one; the id twice if no payload has it
        """
        for t in ['standard_payloads', 'special_payloads']:
            for k, v in self.get_config(prop=t, name='payloads').items():
                if isinstance(v, dict) and v.get('id') == payload:
                    if v.get('obfuscation_name'):
                        return k, v['obfuscation_name'][0]
                    return k, k
        return payload, payload

    def get_payload_packer(self, packer):
        return self.packers[packer].Packer(self)

    def list_exfilled_files(self, startdir=None):
        if not startdir:
            startdir = self.get_config('exfil_dir')
        if not os.path.exists(startdir):
            return dict()
        exfil_files = dict()
        exfil_list = [x for x in os.walk(startdir) if x[2]]
        for d in exfil_list:
            agent_path = d[0]
            exfil_agent_key = d[0].split(os.sep)[-2]
            exfil_subdir = d[0].split(os.sep)[-1]
            if exfil_agent_key not in exfil_files:
                exfil_files[exfil_agent_key] = dict()
            for file in d[-1]:
                if exfil_subdir not in exfil_files[exfil_agent_key]:
                    exfil_files[exfil_agent_key][exfil_subdir] = dict()
                if file not in exfil_files[exfil_agent_key][exfil_subdir]:
                    exfil_files[exfil_agent_key][exfil_subdir][file] = os.path.join(agent_path, file)
        return exfil_files

    def list_collected_files(self, agents: List[Agent] = None) -> dict:
        """
        List the files that agents have sent to the server
        :param agents: the agents whose files are listed, None for all files
        :return: {folder of an agent: {folder in it, as that of an operation: {name: path of the file}}}. Without a folder in it: {folder of an agent: {name: path}}
        """
        start, files = self.get_config('exfil_dir'), {}
        own = set()
        for name in (name for agent in agents or () for name in ('%s-%s' % (agent.host, agent.paw), agent.paw)):
            with contextlib.suppress(ValueError):  # no folder can have this name, so there are no files in it
                own.add(agent_folder(name))
        for path, _, names in os.walk(start) if start else ():
            folder = PurePath(path).relative_to(start).parts
            if names and (agents is None or self._is_folder_of(own, folder)):
                place = files
                for part in filter(None, (*folder[:1], '/'.join(folder[1:]))):
                    place = place.setdefault(part, {})
                place.update((name, os.path.join(path, name)) for name in names)
        return files

    def _is_folder_of(self, own, folder):
        """Tell whether a folder, given by its parts, is one of `own`, is in one, or is the '<own>_2' that _folder_without() made."""
        return any(path in own or re.sub(r'_\d+\Z', '', path) in own and self.find_uploading_agent(path) is None
                   for path in itertools.accumulate(folder, '{}/{}'.format))

    def read_collected_file(self, name: str) -> bytes:
        """
        Read a file that an agent has sent to the server
        :param name: the names that list_collected_files() has on the way to the file, with '/' between them
        :return: the content of the file
        :raises: FileNotFoundError if there is no such file, FileDecryptionError if the file was encrypted with another key
        """
        start = self.get_config('exfil_dir')
        if start and '\0' not in name:
            folder = os.path.realpath(start)
            path = os.path.realpath('%s/%s' % (folder, name))
            if path.startswith(os.path.join(folder, '')) and os.path.isfile(path):
                return self._read_plain(path)
        raise FileNotFoundError('No collected file has this name: %s' % name)

    @staticmethod
    async def walk_file_path(path, target):
        for root, _, files in os.walk(path):
            if target in files:
                return os.path.join(root, target)
            xored_target = FileSvc.add_xored_extension(target)
            if xored_target in files:
                return os.path.join(root, xored_target)
        return None

    @staticmethod
    def remove_xored_extension(filename):
        if FileSvc.is_extension_xored(filename):
            return filename.replace('.xored', '')
        return filename

    @staticmethod
    def is_extension_xored(filename):
        return filename.endswith('.xored')

    @staticmethod
    def add_xored_extension(filename):
        if FileSvc.is_extension_xored(filename):
            return filename
        return '%s.xored' % filename

    def append_record(self, path: str, record: list):
        """Add a record to a file of records. Each has a line of its own, encrypted as other files are. It starts with the line
        break, so a record that was cut off spoils no other one.

        :param path: The file, which is made if it does not exist
        :param record: Any list that JSON can hold
        :raises OSError: the record could not be written
        """
        with open(path, 'ab') as f:
            f.write(b'\n' + self._encrypt(json.dumps(record).encode('utf-8')))

    def read_records(self, path: str) -> tuple:
        """Read a file of records.

        :param path: The file, which may be missing
        :return: The records, and the number of lines that are not a record that this server can read
        :raises OSError: the file could not be read
        """
        records, unreadable, flag = [], 0, FILE_ENCRYPTION_FLAG.encode('utf-8')
        if not os.path.exists(path):
            return records, unreadable
        with open(path, 'rb') as f:
            lines = [line for line in f.read().split(b'\n') if line]
        for line in lines:
            try:
                record = json.loads(self.encryptor.decrypt(line[len(flag):]) if line.startswith(flag) else line)
            except (InvalidToken, ValueError, RecursionError):
                record = None
            if isinstance(record, list):
                records.append(record)
            else:
                unreadable += 1
        return records, unreadable

    def _encrypt(self, content):
        """Return content (bytes) encrypted with the key of the server and marked as such, or as it is when `encrypt_files` is off."""
        if self.encryptor and self.encrypt_output:
            return bytes(FILE_ENCRYPTION_FLAG, 'utf-8') + self.encryptor.encrypt(content)
        return content

    def _save(self, filename, content, encrypt=True):
        """Write a file whole or not at all.

        :param filename: path of the file
        :param content: bytes of the file; text is only possible with encrypt=False
        :param encrypt: whether to encrypt the content, if the settings allow it
        :raises OSError: the file could not be written
        """
        if encrypt:
            content = self._encrypt(content)
        write_file(filename, content)

    def _read_plain(self, filename):
        """Return the content of the file at the path filename, decrypted, and decoded if its name says that it is xored."""
        contents = self._read(filename)
        return xor_bytes(contents) if self.is_extension_xored(filename) else contents

    def _read(self, filename):
        """Return the content of a file as bytes, decrypted if it was stored encrypted.

        :param filename: path of the file
        :raises FileDecryptionError: the file was encrypted with another key
        :raises OSError: the file cannot be opened
        """
        with open(filename, 'rb') as f:
            buf = f.read()
        if buf.startswith(USER_PAYLOAD_ENCRYPTION_FLAG):
            # Handle encrypted user-uploaded payloads
            buf = buf[len(USER_PAYLOAD_ENCRYPTION_FLAG):]
            key = buf[0:32]
            iv = buf[32:48]
            ciphertext = buf[48:]
            cipher = Cipher(algorithms.AES(key), modes.CTR(iv))
            decryptor = cipher.decryptor()
            buf = decryptor.update(ciphertext) + decryptor.finalize()
        elif self.encryptor and buf.startswith(bytes(FILE_ENCRYPTION_FLAG, encoding='utf-8')):
            try:
                buf = self.encryptor.decrypt(buf[len(FILE_ENCRYPTION_FLAG):])
            except InvalidToken:
                self.log.error('Failed to decrypt %s with the encryption key in use' % filename)
                raise FileDecryptionError('The file cannot be decrypted with the encryption key in use')
        return buf

    def _get_encryptor(self):
        generated_key = PBKDF2HMAC(algorithm=hashes.SHA256(),
                                   length=32,
                                   salt=bytes(self.get_config('crypt_salt'), 'utf-8'),
                                   iterations=2 ** 20,
                                   backend=default_backend())
        return Fernet(base64.urlsafe_b64encode(generated_key.derive(bytes(self.get_config('encryption_key'), 'utf-8'))))

    async def _operate_extension(self, payload, headers):
        """Have the function for a file ending, such as '.donut', make the payload that an agent asks for.

        :param payload: name of the payload, with an ending that is in special_payloads
        :param headers: headers of the request, passed on to the function
        :return: name of the payload file and name to show, as the function gives them; None if it failed, which is logged
        """
        try:
            target = '.' + payload.split('.')[-1]
            return await self.special_payloads[target](self.get_services(), headers)
        except Exception as e:
            self.log.error('Error loading extension handler=%s, %r' % (payload, e))

    async def _perform_data_encoding(self, headers, contents):
        requested_encoding = headers.get('x-file-encoding')
        if requested_encoding:
            return await self._encode_contents(contents, requested_encoding)
        return contents

    async def _get_encoder_by_name(self, encoding):
        if encoding:
            encoders = await self.data_svc.locate('data_encoders', match=dict(name=encoding))
            if encoders:
                return encoders[0]
        self.log.error('Could not find the requested data encoder %s' % encoding)

    async def _encode_contents(self, contents, encoder_name):
        self.log.debug('Encoding file contents using %s encoding' % encoder_name)
        encoder = await self._get_encoder_by_name(encoder_name)
        if encoder:
            return encoder.encode(contents)
        else:
            self.log.error('Failed to encode contents. Returning original contents')
            return contents

    async def _decode_contents(self, contents, encoder_name):
        self.log.debug('Decoding file contents using %s encoding' % encoder_name)
        encoder = await self._get_encoder_by_name(encoder_name)
        if encoder:
            return encoder.decode(contents)
        else:
            self.log.error('Failed to decode contents. Returning original contents')
            return contents


def _go_vars(arch, platform):
    return '%s GOARCH=%s %s GOOS=%s' % (_get_header(), arch, _get_header(), platform)


def _get_header():
    return 'SET' if os.name == 'nt' else ''
