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
import itertools
import logging
import os
import pathlib
import re
import uuid
from io import IOBase
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from typing import Optional

import aiohttp_apispec
from aiohttp import web

from app.api.v2.handlers.base_api import BaseApi
from app.api.v2.responses import JsonHttpBadRequest
from app.api.v2.schemas.payload_schemas import PayloadQuerySchema, PayloadSchema, PayloadCreateRequestSchema, \
    PayloadDeleteRequestSchema
from app.service.file_svc import USER_PAYLOAD_ENCRYPTION_FLAG
from app.utility.config_util import MAX_NAME_BYTES
from app.utility.object_files import can_be_file_name

PAYLOAD_API_LOGGER_NAME = 'payload_api_handler'


class PayloadApi(BaseApi):
    """The requests below /api/v2/payloads: list the payload files of the users and plugins, and upload or delete those of the users."""

    def __init__(self, services):
        super().__init__(auth_svc=services['auth_svc'])
        self.data_svc = services['data_svc']
        self.file_svc = services['file_svc']

    def add_routes(self, app: web.Application):
        router = app.router
        router.add_get('/payloads', self.get_payloads)
        router.add_post("/payloads", self.post_payloads)
        router.add_delete("/payloads/{name}", self.delete_payloads)

    @aiohttp_apispec.docs(tags=['payloads'],
                          summary='Retrieve payloads',
                          description='Retrieves all stored payloads. Supports optional filtering by name '
                                      '(case-insensitive substring match via the `name` query parameter).')
    @aiohttp_apispec.querystring_schema(PayloadQuerySchema)
    @aiohttp_apispec.response_schema(PayloadSchema(),
                                     description='Returns a list of all payloads in PayloadSchema format.')
    async def get_payloads(self, request: web.Request):
        """Answer with the names of the payload files in data/payloads and in the folders of the enabled plugins. Hidden files and symbolic links are left out.

        :param request: the request; its query can have `name` (a part of the name), `sort`, `add_path` and `exclude_plugins`
        :return: json response with a list of names, or of paths with add_path
        """
        sort: bool = request['querystring'].get('sort')
        exclude_plugins: bool = request['querystring'].get('exclude_plugins')
        add_path: bool = request['querystring'].get('add_path')
        name_filter: Optional[str] = request['querystring'].get('name')

        cwd = pathlib.Path.cwd()
        payload_dirs = [cwd / 'data' / 'payloads']

        if not exclude_plugins:
            payload_dirs.extend(cwd / 'plugins' / plugin.name / 'payloads'
                                for plugin in await self.data_svc.locate('plugins') if plugin.enabled)

        payloads = {
            str(p.parent.relative_to(cwd) / self.file_svc.remove_xored_extension(p.name))
            if add_path
            else self.file_svc.remove_xored_extension(p.name)
            for p in itertools.chain.from_iterable(p_dir.glob('[!.]*') for p_dir in payload_dirs)
            if p.is_file() and not p.is_symlink() and not p.name.startswith('.')
        }

        payloads = list(payloads)

        if name_filter:
            name_filter_lower = name_filter.lower()
            payloads = [p for p in payloads if name_filter_lower in pathlib.PurePath(p).name.lower()]

        if sort:
            payloads.sort()

        return web.json_response(payloads)

    @aiohttp_apispec.docs(
        tags=['payloads'],
        summary='Create a payload',
        description='Uploads a payload.')
    @aiohttp_apispec.form_schema(PayloadCreateRequestSchema)
    @aiohttp_apispec.response_schema(
        PayloadSchema(),
        description="The created payload in a list in PayloadSchema format (with name changed in case of a duplicate).")
    async def post_payloads(self, request: web.Request):
        """Store an uploaded file in data/payloads, encrypted. If its name is taken, the new file gets a number at the end of its name.

        :param request: the request, with the upload in its form field `file`
        :return: json response with the name of the stored file in the list `payloads`
        :raises JsonHttpBadRequest: the name is too long for a file
        """
        # As aiohttp_apispec.form_schema already calls request.multipart(),
        # accessing the file using the prefilled request["form"] dictionary.
        file_field: web.FileField = request["form"]["file"]

        # Sanitize the file name to prevent directory traversal
        sanitized_filename = self.sanitize_filename(file_field.filename)

        # Save the file to a temporary location first, with a name that no payload and no other upload has
        temp_file_path = pathlib.Path('data/payloads') / f".upload-{uuid.uuid4()}"
        loop: asyncio.AbstractEventLoop = asyncio.get_event_loop()
        try:
            await loop.run_in_executor(None, self._save_file, str(temp_file_path), file_field.file)

            # Validate the saved file to ensure it is not a symbolic link
            if temp_file_path.is_symlink():
                raise web.HTTPBadRequest(reason="Uploaded file is a symbolic link and is not allowed.")

            # Move the validated file to the final destination. The name is chosen only now, so that no other upload gets it too.
            file_name, file_path = await self.__generate_file_name_and_path(sanitized_filename)
            temp_file_path.rename(file_path)
        finally:
            temp_file_path.unlink(missing_ok=True)

        body: dict[list[str]] = {"payloads": [file_name]}
        return web.json_response(body)

    @aiohttp_apispec.docs(
        tags=['payloads'],
        summary='Delete a payload',
        description='Deletes a given payload.',
        responses={
            204: {"description": "Payload has been properly deleted."},
            404: {"description": "Payload not found."},
        })
    @aiohttp_apispec.match_info_schema(PayloadDeleteRequestSchema)
    async def delete_payloads(self, request: web.Request):
        """Delete the payload that has the name in the address, as get_payloads lists it. The answer is 204, or 404 if data/payloads has none."""
        file_name: str = request.match_info.get("name")

        # Filename Input Validation
        if not file_name:
            return web.HTTPBadRequest(reason="File name is required.")

        try:
            # The folder has to hold exactly this name. It may have characters that new uploads no longer get.
            payload_dir = pathlib.Path('data/payloads').resolve()
            stored = os.listdir(payload_dir)
            if file_name not in stored:  # get_payloads lists an encoded payload without the ending of its file
                file_name = self.file_svc.add_xored_extension(file_name)
            if file_name not in stored or not (payload_dir / file_name).is_file():
                raise FileNotFoundError
            if (payload_dir / file_name).is_symlink():
                raise ValueError("The payload is a symbolic link.")
            os.remove(payload_dir / file_name)
            response = web.HTTPNoContent()
        except ValueError as e:
            response = web.HTTPNotFound(reason=str(e))
        except FileNotFoundError:
            response = web.HTTPNotFound()
        except PermissionError:
            response = web.HTTPForbidden(reason="Permission denied.")
        return response

    @classmethod
    async def __generate_file_name_and_path(cls, sanitized_filename: str) -> [str, str]:
        """
        Finds whether an uploaded file already exists in the payload directory.
        In the case, generates a new file name with an incremental suffix to avoid overriding the existing one.
        Otherwise, the original file name is used.

        :param sanitized_filename: The sanitized file name.
        :return: A tuple containing the generated file name and path for future storage.
        """
        file_name_candidate: str = sanitized_filename
        file_path: str = os.path.join('data/payloads/', file_name_candidate)
        suffix: int = 1

        # Generating a file suffix in the case it already exists.
        while os.path.exists(file_path):
            file_name_candidate = f"{pathlib.Path(sanitized_filename).stem}_" \
                                  f"{suffix}{pathlib.Path(sanitized_filename).suffix}"
            file_path = os.path.join('data/payloads/', file_name_candidate)
            suffix += 1
        if not can_be_file_name(file_name_candidate):
            raise JsonHttpBadRequest(f'The file cannot be stored with the name {file_name_candidate}. A name can have {MAX_NAME_BYTES} bytes at most.')
        file_name: str = file_name_candidate
        return file_name, file_path

    @staticmethod
    def _save_file(target_file_path: str, io_base_src: IOBase):
        """
        Save an uploaded file content into a targeted file path.
        To prevent unintended server-side execution of payloads, user-provided
        payloads will be encrypted using a randomly generated key and IV.

        The on-disk file format is as follows:
        USER_PAYLOAD_ENCRYPTION_FLAG + key + IV + ciphertext

        Note this method calls blocking methods and must be run into a dedicated thread.

        :param target_file_path: The destination path to write to.
        :param io_base_src: The stream with file content to read from.
        """
        size: int = 0
        read_chunk: bool = True
        key = os.urandom(32)
        iv = os.urandom(16)
        cipher = Cipher(algorithms.AES(key), modes.CTR(iv))
        encryptor = cipher.encryptor()

        with open(target_file_path, 'wb') as buffered_io_base_dest:
            # Write flag, key, and IV prior to ciphertext.
            buffered_io_base_dest.write(USER_PAYLOAD_ENCRYPTION_FLAG + key + iv)

            # Encrypt each chunk prior to appending it to the file
            # We use CTR mode to take advantage of the stream cipher.
            while read_chunk:
                chunk: bytes = io_base_src.read(8192)
                if chunk:
                    size += len(chunk)
                    buffered_io_base_dest.write(encryptor.update(chunk))
                else:
                    read_chunk = False
            buffered_io_base_dest.write(encryptor.finalize())
        logging.getLogger(PAYLOAD_API_LOGGER_NAME).debug(
            f'Encrypted {size} bytes of user payload and wrote to disk at {target_file_path}'
        )

    @staticmethod
    def sanitize_filename(filename: str) -> str:
        """
        Sanitizes a file name to remove potentially dangerous characters.

        :param filename: The original file name.
        :return: A sanitized file name.
        """
        return re.sub(r'[^\w\.-]', '_', filename)
