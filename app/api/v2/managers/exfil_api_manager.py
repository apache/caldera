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

from app.api.v2.managers.base_api_manager import BaseApiManager
from app.api.v2.responses import JsonHttpNotFound
from app.service.file_svc import FileDecryptionError


class ExfilApiManager(BaseApiManager):
    """Lists and reads the files that agents have sent to the server, for ExfilApi. The work is done in a thread, so that other requests go on."""

    async def list_files(self, operation_id: str = None) -> dict:
        """List the files that agents have sent.

        :param operation_id: id of an operation, to list only the files of its agents; without it all files are listed
        :return: names and paths of the files in the form of FileSvc.list_collected_files
        :raises JsonHttpNotFound: there is no such operation
        """
        agents = None
        if operation_id:
            operation = self.find_object('operations', {'id': operation_id})
            if operation is None:
                raise JsonHttpNotFound(f'Operation not found: {operation_id}')
            agents = list(operation.agents)
        return await self._run(self._file_svc.list_collected_files, agents)

    async def read_file(self, name: str) -> bytes:
        """Read a file that an agent has sent.

        :param name: folders and name of the file with '/' between them, as list_files has them
        :return: the content, decrypted
        :raises JsonHttpNotFound: there is no such file, or the server cannot decrypt it
        """
        try:
            return await self._run(self._file_svc.read_collected_file, name)
        except (FileNotFoundError, FileDecryptionError) as e:
            raise JsonHttpNotFound(str(e))

    @staticmethod
    async def _run(work, *args):
        """The folder can have many files, and a file can be big."""
        return await asyncio.get_running_loop().run_in_executor(None, work, *args)
