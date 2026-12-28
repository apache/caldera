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

"""Contacts that read the files of agents from a service on the internet keep each file in the folder of the agent that sent it."""
import importlib
from unittest.mock import AsyncMock, Mock

import pytest

from tests.contacts.contact_settings import CONTACTS

CONTENT = b'the file'
READERS = [contact for name in CONTACTS for contact in [importlib.import_module('app.contacts.' + name).Contact] if hasattr(contact, 'handle_uploads')]


def test_contacts_are_found():
    assert READERS


@pytest.mark.parametrize('paw', ['abcdef', 'my-host', '-a-b-'])
@pytest.mark.parametrize('contact_class', READERS, ids=lambda contact_class: contact_class.__module__.rpartition('.')[-1])
async def test_file_is_kept_in_the_folder_of_its_agent(contact_class, paw):
    file_svc = Mock(create_exfil_sub_directory=AsyncMock(return_value='folder'), save_file=AsyncMock(), decode_bytes=Mock(return_value='a.txt'))
    contact = contact_class(dict(file_svc=file_svc, contact_svc=Mock()))

    await contact.handle_uploads([(CONTENT, 'upload:1234:YS50eHQ=:1:1', 'upload-' + paw)])

    file_svc.create_exfil_sub_directory.assert_awaited_once_with(dir_name=paw)
    file_svc.save_file.assert_awaited_once_with('a.txt-1234', CONTENT, 'folder')
