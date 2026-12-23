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
"""The files that agents upload during an operation are in the list of the old API for this operation, and not in the list for
an operation with other agents.

The functions of app/ that keep an uploaded file are found in the code. A new one needs a line in UPLOADS."""

import ast
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import aiohttp
import pytest

import app
from app.contacts import contact_dns, contact_ftp, contact_gist, contact_slack
from app.objects.c_adversary import Adversary
from app.objects.c_agent import Agent
from app.objects.c_operation import Operation
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld

APP = Path(app.__file__).parent
HOST = 'a-host'
OLD = 'the list has no place for a file that is not in the folder of an operation, as in 5.3.0'


async def _by_route(client, folder):
    form = aiohttp.FormData()
    form.add_field('file', b'content', filename='file')
    async with client.post('/file/upload', data=form, headers={'X-Request-ID': folder}) as answer:
        assert answer.status == 200


def _contact(**attributes):
    return SimpleNamespace(file_svc=BaseService.get_service('file_svc'), log=mock.Mock(), logger=mock.Mock(), **attributes)


async def _by_dns(client, folder):
    await contact_dns.Handler._submit_uploaded_file(_contact(), 'paw', folder, 'file', b'content')


async def _by_ftp(client, folder):
    await contact_ftp.FtpHandler.submit_uploaded_file(_contact(), folder, 'file', b'content')


def _by_chunks(contact):
    async def upload(client, folder):
        whole = mock.Mock(filename='file', export_contents=lambda: b'content')
        await contact._submit_uploaded_file(_contact(pending_uploads={folder: {'id': whole}}), folder, 'id')
    return upload


# the function that keeps the file -> (how to send it one, whether the agent says only its paw there)
UPLOADS = {
    'rest_api.RestApi.upload_file': (_by_route, False),
    'contact_dns.Handler._submit_uploaded_file': (_by_dns, False),
    'contact_ftp.FtpHandler.submit_uploaded_file': (_by_ftp, True),
    'contact_gist.Contact._submit_uploaded_file': (_by_chunks(contact_gist.Contact), True),
    'contact_slack.Contact._submit_uploaded_file': (_by_chunks(contact_slack.Contact), True),
}
# all functions with each folder that an agent may name
CASES = [pytest.param(function, folder, id='%s-%s' % (function.split('.')[0], folder),
                      marks=[] if upload is _by_route else pytest.mark.xfail(strict=True, reason=OLD))
         for function, (upload, only_paw) in UPLOADS.items() for folder in (['%(paw)s'] if only_paw else ['%(host)s-%(paw)s', '%(paw)s'])]


@pytest.fixture
async def client(web_client):
    """Two operations run, each with an agent of its own. The host of the second has the name of the first agent."""
    for name, host in (('first', HOST), ('second', 'first1')):
        agent = Agent(paw=name.ljust(6, '1'), host=host)
        operation = Operation(id=name, name=name, agents=[agent], adversary=Adversary(adversary_id='x', name='x'), state='running')
        operation.set_start_details()
        for obj in (agent, operation):
            obj.access = BaseWorld.Access.RED
            await BaseService.get_service('data_svc').store(obj)
    return web_client


async def _listed(client, **search):
    """The paths in the list"""
    async with client.post('/api/rest', json=dict(index='exfil_files', **search)) as answer:
        assert answer.status == 200
        return {path for folders in (await answer.json()).values() for files in folders.values() for path in files.values()}


@pytest.mark.parametrize('function, folder', CASES)
async def test_uploaded_file_is_listed_for_its_operation(client, function, folder):
    files = {}
    for operation in await BaseService.get_service('data_svc').locate('operations'):
        before = set(Path(BaseWorld.get_config('exfil_dir')).rglob('file*'))
        await UPLOADS[function][0](client, folder % dict(host=operation.agents[0].host, paw=operation.agents[0].paw))
        [path] = set(Path(BaseWorld.get_config('exfil_dir')).rglob('file*')) - before
        files[operation.id] = {str(path)}
    assert await _listed(client) == set.union(*files.values())
    assert {operation: await _listed(client, operation_id=operation) for operation in files} == files


def test_uploads_match_the_app():
    found = set()
    for path in APP.rglob('*.py'):
        for cls in (node for node in ast.parse(path.read_text()).body if isinstance(node, ast.ClassDef)):
            for function in (node for node in cls.body if isinstance(node, ast.AsyncFunctionDef)):
                calls = [ast.unparse(node) for node in ast.walk(function) if isinstance(node, ast.Call)]
                if any('.create_exfil_sub_directory(' in call and 'reports_dir' not in call for call in calls):
                    found.add('%s.%s.%s' % (path.stem, cls.name, function.name))
    assert len(found) >= 5
    assert found == set(UPLOADS)
