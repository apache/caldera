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

import abc
from typing import List, Optional

from app.objects.c_agent import Agent
from app.objects.c_operation import Operation


class FileServiceInterface(abc.ABC):
    """What the file service has to offer to core and plugins; FileSvc implements it."""

    @abc.abstractmethod
    def get_file(self, headers):
        """
        Retrieve file
        :param headers: headers dictionary. The `file` key is REQUIRED.
        :type headers: dict or dict-equivalent
        :return: File contents and optionally a display_name if the payload is a special payload
        :raises: KeyError if file key is not provided, FileNotFoundError if file cannot be found, FileDecryptionError if file was encrypted with another key
        """
        raise NotImplementedError

    @abc.abstractmethod
    def save_file(self, filename, payload, target_dir, encrypt=True, encoding=None, keep_existing=False):
        """
        Save a file on the server
        :param filename:
        :param payload: The content of the file.
        :param target_dir: The path of the directory to save the file to.
        :param encrypt: Whether to encrypt the file if the server encrypts its files.
        :param encoding: The encoding that the payload arrived in. It is removed before the file is saved.
        :param keep_existing: Whether a file of the same name stays: the new one then goes into '<target_dir>_2', '<target_dir>_3' ...
        :return: the path of the directory that holds the file
        :raises: ValueError if the file name leads out of target_dir
        """
        raise NotImplementedError

    @abc.abstractmethod
    def create_exfil_sub_directory(self, dir_name):
        raise NotImplementedError

    @abc.abstractmethod
    def find_uploading_agent(self, sender: str) -> Optional[str]:
        """
        Find the known agent that sends a file
        :param sender: how the agent names itself: '<host>-<paw>', or only its paw
        :return: the paw, or None if no agent of the server or of an operation fits
        """
        raise NotImplementedError

    @abc.abstractmethod
    def find_running_operation(self, paw: str) -> Optional[Operation]:
        """
        Find the operation that the files of an agent belong to
        :param paw: the paw of the agent
        :return: the first operation that is not over and holds the agent, or None
        """
        raise NotImplementedError

    @abc.abstractmethod
    def save_multipart_file_upload(self, request, target_dir, encrypt=True, keep_existing=False):
        """
        Accept a multipart file via HTTP and save it to the server
        :param request:
        :param target_dir: The path of the directory to save the uploaded file to.
        :param encrypt: Whether to encrypt the file if the server encrypts its files.
        :param keep_existing: Whether a file of the same name stays: the new one then goes into '<target_dir>_2', '<target_dir>_3' ...
        """
        raise NotImplementedError

    @abc.abstractmethod
    def find_file_path(self, name, location):
        """
        Find the location on disk of a file by name.
        :param name:
        :param location:
        :return: a tuple: the plugin the file is found in & the relative file path
        """
        raise NotImplementedError

    @abc.abstractmethod
    def read_file(self, name, location):
        """
        Open a file and read the contents
        :param name:
        :param location:
        :return: a tuple (file_path, contents)
        """
        raise NotImplementedError

    @abc.abstractmethod
    def list_collected_files(self, agents: List[Agent] = None) -> dict:
        """
        List the files that agents have sent to the server
        :param agents: the agents whose files are listed, None for all files
        :return: {folder of an agent: {folder in it, as that of an operation: {name: path of the file}}}. Without a folder in it: {folder of an agent: {name: path}}
        """
        raise NotImplementedError

    @abc.abstractmethod
    def read_collected_file(self, name: str) -> bytes:
        """
        Read a file that an agent has sent to the server
        :param name: the names that list_collected_files() has on the way to the file, with '/' between them
        :return: the content of the file
        :raises: FileNotFoundError if there is no such file, FileDecryptionError if the file was encrypted with another key
        """
        raise NotImplementedError

    @abc.abstractmethod
    def append_record(self, path, record):
        """
        Add a list to a file that has one on each line, encrypted if file encryption is enabled
        :param path:
        :param record:
        :raises OSError: the record could not be written
        """
        raise NotImplementedError

    @abc.abstractmethod
    def read_records(self, path):
        """
        Read what append_record wrote
        :param path:
        :return: a tuple (list of records, number of lines that cannot be read)
        :raises OSError: the file could not be read
        """
        raise NotImplementedError

    @abc.abstractmethod
    def read_result_file(self, link_id, location):
        """
        Read a result file. If file encryption is enabled, this method will return the plaintext
        content.  Returns contents as a base64 encoded dictionary.
        :param link_id: The id of the link to return results from.
        :param location: The path to results directory.
        :return:
        :raises FileNotFoundError: no result file, or link_id is not a plain file name in the results directory
        """
        raise NotImplementedError

    @abc.abstractmethod
    def write_result_file(self, link_id, output, location):
        """
        Writes the results of a link execution to disk. If file encryption is enabled,
        the results file will contain ciphertext. If link_id is not a plain file name inside
        the results directory, nothing is written and a warning is logged.
        :param link_id: The link id of the result being written.
        :param output: The content of the link's output.
        :param location: The path to the results directory.
        :return:
        """
        raise NotImplementedError

    @abc.abstractmethod
    def add_special_payload(self, name, func):
        """
        Call a special function when specific payloads are downloaded
        :param name:
        :param func:
        :return:
        """
        raise NotImplementedError

    @abc.abstractmethod
    def compile_go(self, platform, output, src_fle, arch, ldflags, cflags, buildmode, build_dir, loop):
        """
        Dynamically compile a go file
        :param platform:
        :param output:
        :param src_fle:
        :param arch: Compile architecture selection (defaults to AMD64)
        :param ldflags: A string of ldflags to use when building the go executable
        :param cflags: Variables for the go compiler, such as 'CGO_ENABLED=1 CC=clang'. Without CGO_ENABLED, neither here nor in the environment, there is no C code
        :param buildmode: GO compiler buildmode flag
        :param build_dir: The path to build should take place in
        :return:
        """
        raise NotImplementedError

    @abc.abstractmethod
    def get_payload_name_from_uuid(self, payload):
        raise NotImplementedError
