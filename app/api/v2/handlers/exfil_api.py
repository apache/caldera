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

import os
import re
from urllib.parse import quote, unquote

import aiohttp_apispec
from aiohttp import hdrs, web

from app.api.v2.handlers.base_api import BaseApi
from app.api.v2.managers.exfil_api_manager import ExfilApiManager
from app.api.v2.schemas.exfil_schemas import ExfilFileRequestSchema, ExfilFilesQuerySchema


class ExfilApi(BaseApi):
    """The routes below /api/v2/exfil_files: list and download the files that agents have sent to the server."""

    def __init__(self, services):
        """Take the authentication, data and file service from services, a mapping of service name to service."""
        super().__init__(auth_svc=services['auth_svc'])
        self._api_manager = ExfilApiManager(data_svc=services['data_svc'], file_svc=services['file_svc'])

    def add_routes(self, app: web.Application):
        """Register the routes for the files of agents.

        :param app: the web application of the v2 API, whose paths begin below /api/v2
        """
        router = app.router
        router.add_get('/exfil_files', self.get_exfil_files)
        router.add_get('/exfil_files/{name:(?s:.+)}', self.download_exfil_file)

    @aiohttp_apispec.docs(tags=['exfil_files'],
                          summary='Retrieve the list of exfiltrated files',
                          description='Lists the files that agents have sent to the server. The answer has an object for the folder of each agent. '
                                      'In it stands an object for each operation, with the name of each file and its path on the server. A contact '
                                      'that has no folders for operations puts its files directly into the folder of the agent: there the name of '
                                      'the file stands beside the operations. Folders in the folder of an operation are part of its name, with a `/` '
                                      'between them.',
                          responses={200: {'description': '`{"host-paw": {"operation": {"file.txt": "path"}}, "paw": {"file.txt": "path"}}`'},
                                     404: {'description': 'There is no operation with this id.'}})
    @aiohttp_apispec.querystring_schema(ExfilFilesQuerySchema)
    async def get_exfil_files(self, request: web.Request):
        """List the files that agents have sent.

        :param request: its query can have an operation_id, for only the files of the agents of that operation
        :return: response with the names of the files and their paths, below the folders of their agents
        :raises JsonHttpNotFound: there is no such operation
        """
        return web.json_response(await self._api_manager.list_files(request['querystring'].get('operation_id')))

    @aiohttp_apispec.docs(tags=['exfil_files'],
                          summary='Download an exfiltrated file',
                          description='Returns the content of a file that an agent has sent to the server.',
                          produces=['application/octet-stream'],
                          responses={200: {'description': 'The content of the file.'}, 404: {'description': 'There is no such file.'}})
    @aiohttp_apispec.match_info_schema(ExfilFileRequestSchema)
    async def download_exfil_file(self, request: web.Request):
        """Send the content of a file that an agent has sent.

        :param request: its address ends with the names that get_exfil_files() has on the way to the file, with '/' between them
        :return: response with the decrypted content, as a download
        :raises JsonHttpNotFound: there is no such file, or it was encrypted with another key
        """
        # Not from match_info: a file name can hold bytes that are no text, and aiohttp leaves these as they are in the address
        address = request.match_info.route.resource.canonical
        name = unquote(request.rel_url.raw_path.split('/', address.count('/'))[-1], errors='surrogateescape')
        return web.Response(body=await self._api_manager.read_file(name),
                            headers={hdrs.CONTENT_DISPOSITION: self._as_download(name.rpartition('/')[-1])})

    @staticmethod
    def _as_download(name):
        """The header that names a download: for old programs without the characters that they cannot read, then the whole name (RFC 6266)."""
        return 'attachment; filename="%s"; filename*=UTF-8\'\'%s' % (re.sub(r'[^ -~]|["%\\]', '_', name), quote(os.fsencode(name), safe=''))
