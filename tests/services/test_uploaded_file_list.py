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
"""A file that a known agent uploads is kept, whatever the agent is called and whether an operation holds it. The files that
agents upload during an operation are in the list for this operation, and not in the list for an operation with other agents.
What is in a list can be downloaded.

The functions of app/ that keep an uploaded file are found in the code. A new one needs a line in UPLOADS. The states of an
operation come from Operation."""

import ast
import asyncio
import json
import logging
import ntpath
import os
import string
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from urllib.parse import quote

import aiohttp
import pytest
from dns import message
from yarl import URL

import app
from app.contacts import contact_dns, contact_ftp, contact_gist, contact_slack
from app.objects.c_adversary import Adversary
from app.objects.c_agent import Agent
from app.objects.c_operation import Operation
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld
from app.utility.config_util import MAX_NAME_BYTES

APP = Path(app.__file__).parent
HOST = 'a-host'
STATES = [state.value for state in Operation.States]
PAWS = ['abcdef', 'abc_2', 'abc', 'abcdefg', 'web-server-01', 'server-01', '01', 'name.with_dots', 'x' * 60]
# every character that a file name of Linux, macOS or Windows can refuse, alone and inside a name, and long names of 1 to 4 bytes a character
NAMES = ['', 'a name', '.', '..', '../../a', 'Straße 日本', None, 5] + [
    name % character for character in [*string.punctuation, *map(chr, range(32)), '\x7f', '\ud800', '\udcff', '\uffff', '\u0378']
    for name in ('%s', 'a%sb')] + [character * length for character in 'aü日😀' for length in (59, 64, 118, 128, 230, 236, 237, 255, 256, 5000)]
LARGE = 2 ** 19  # bytes: more than arrives at once, so that the server waits while it reads a file
DNS_REQUEST = '12345678'  # the number of an upload over DNS: the agent chooses it, so it can come twice
DNS_PIECE = 31  # bytes: a part of a DNS name has at most 63 characters, and a byte takes two


async def _by_route(client, folder, *contents):
    form = aiohttp.FormData()
    for content in contents or [b'content']:
        form.add_field('file', content, filename='file')
    async with client.post('/file/upload', data=form, headers={'X-Request-ID': folder}) as answer:
        assert answer.status == 200


def _contact(**attributes):
    return SimpleNamespace(file_svc=BaseService.get_service('file_svc'), log=mock.Mock(), logger=mock.Mock(), **attributes)


async def _dns_message(handler, kind, data):
    """Send all pieces of a message and check that the server has the whole of it: the address in its last answer is odd."""
    pieces = [data[start:start + DNS_PIECE].hex() for start in range(0, len(data), DNS_PIECE)]
    for index, piece in enumerate(pieces):
        name = '.'.join([DNS_REQUEST, kind.value, str(index), str(len(pieces)), piece, handler.domain])
        answer = message.from_wire(await handler.generate_dns_tunneling_response_bytes(message.make_query(name, 'A').to_wire()))
    assert int(answer.answer[0][0].address.split('.')[-1]) % 2


async def _by_dns(client, folder, *contents):
    services = BaseService.get_services()
    handler = services.setdefault('contact_dns', contact_dns.Contact(services)).handler  # one for each server
    await _dns_message(handler, handler.MessageType.FileUploadRequest, json.dumps(dict(file='file', paw='paw', directory=folder)).encode())
    for content in contents or [b'content']:
        await _dns_message(handler, handler.MessageType.FileUploadData, content)


async def _by_ftp(client, folder):
    await contact_ftp.FtpHandler.submit_uploaded_file(_contact(), folder, 'file-%s' % uuid.uuid4(), b'content')  # the agent adds the id


def _by_chunks(contact):
    async def upload(client, folder):
        whole = mock.Mock(filename='file', export_contents=lambda: b'content')
        upload_id = uuid.uuid4().hex
        await contact._submit_uploaded_file(_contact(pending_uploads={folder: {upload_id: whole}}), folder, upload_id)
    return upload


# the function that keeps the file -> (how to send it one, whether the agent says only its paw there)
UPLOADS = {
    'rest_api.RestApi.upload_file': (_by_route, False),
    'contact_dns.Handler._submit_uploaded_file': (_by_dns, False),
    'contact_ftp.FtpHandler.submit_uploaded_file': (_by_ftp, True),
    'contact_gist.Contact._submit_uploaded_file': (_by_chunks(contact_gist.Contact), True),
    'contact_slack.Contact._submit_uploaded_file': (_by_chunks(contact_slack.Contact), True),
}


def _walk(files, *folders):
    for name, value in files.items():
        yield from _walk(value, *folders, name) if isinstance(value, dict) else [(value, (*folders, name))]


async def _listed(client, search):
    async with client.get('/api/v2/exfil_files', params=search) as answer:
        assert answer.status == 200
        return dict(_walk(await answer.json()))


async def _download(client, names):
    address = '/'.join(quote(name, safe='', errors='surrogateescape') for name in names)
    async with client.get(URL('/api/v2/exfil_files/' + address, encoded=True)) as answer:
        return answer.status, await answer.read()


# all functions with each folder that an agent may name
CASES = [pytest.param(function, folder, id='%s-%s' % (function.split('.')[0], folder))
         for function, (_, only_paw) in UPLOADS.items() for folder in (['%(paw)s'] if only_paw else ['%(host)s-%(paw)s', '%(paw)s'])]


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


async def _shown(client, **search):
    """{path: content} of the files in the list. The content is what the API gives for a download."""
    answers = {path: await _download(client, names) for path, names in (await _listed(client, search)).items()}
    assert {status for status, _ in answers.values()} <= {200}, answers
    return {path: content for path, (_, content) in answers.items()}


@pytest.fixture(params=[os.name, 'nt'], ids=['this system', 'names of Windows'])
def system(request, monkeypatch):
    """All modules of app/ get os.name and os.path.normpath() of the system. The files stay on this computer."""
    if request.param != os.name:
        path = SimpleNamespace(**{**vars(os.path), 'normpath': ntpath.normpath})
        other = SimpleNamespace(**{**vars(os), 'name': request.param, 'path': path})
        modules = [module for name, module in list(sys.modules.items()) if name.startswith('app.') and getattr(module, 'os', None) is os]
        assert len(modules) >= 10
        for module in modules:
            monkeypatch.setattr(module, 'os', other)
    return request.param


@pytest.mark.parametrize('function, folder', CASES)
async def test_uploaded_file_is_listed_for_its_operation(client, system, function, folder):
    files = {}
    for operation in await BaseService.get_service('data_svc').locate('operations'):
        before = set(Path(BaseWorld.get_config('exfil_dir')).rglob('file*'))
        await UPLOADS[function][0](client, folder % dict(host=operation.agents[0].host, paw=operation.agents[0].paw))
        [path] = set(Path(BaseWorld.get_config('exfil_dir')).rglob('file*')) - before
        files[operation.id] = {str(path): b'content'}
    assert await _shown(client) == files['first'] | files['second'] == _kept()
    assert {operation: await _shown(client, operation_id=operation) for operation in files} == files


async def _store(agent, state='running', name='op', deleted=False, id=None):
    """Keep an agent on the server, unless it was deleted, and in an operation, unless the state is None."""
    data_svc = BaseService.get_service('data_svc')
    objects = [] if deleted else [agent]
    if state:
        objects.append(Operation(id=id or name, name=name, agents=[agent], adversary=Adversary(adversary_id='x', name='x'), state=state))
        objects[-1].set_start_details()
    for obj in objects:
        obj.access = BaseWorld.Access.RED
        await data_svc.store(obj)


def _kept():
    """{path: content} of the files on the disk"""
    file_svc = BaseService.get_service('file_svc')
    return {str(path): file_svc._read(path) for path in Path(BaseWorld.get_config('exfil_dir')).rglob('*') if path.is_file()}


@pytest.mark.parametrize('state', [None, *STATES])
@pytest.mark.parametrize('function', UPLOADS)
async def test_file_of_every_known_agent_is_kept(web_client, function, state):
    upload, only_paw = UPLOADS[function]
    for paw in PAWS:
        await _store(Agent(paw=paw, host=HOST), state, name='op-' + paw)
    for paw in PAWS:
        before = set(_kept())
        await upload(web_client, paw if only_paw else '%s-%s' % (HOST, paw))
        [new] = set(_kept()) - before
        assert _kept()[new] == b'content'
        assert await _shown(web_client) == _kept()
        assert not state or await _shown(web_client, operation_id='op-' + paw) == {new: b'content'}
        if upload is _by_route:
            of_operation = state and state not in Operation.get_finished_states()
            assert Path(new).parent.name.startswith('op-%s_' % paw if of_operation else 'no_running_operation_')
    assert len(STATES) >= 6


@pytest.mark.parametrize('state', STATES)
async def test_file_of_a_deleted_agent_of_an_operation_is_kept(web_client, state):
    await _store(Agent(paw='abcdef', host=HOST), state, deleted=True)
    await _by_route(web_client, HOST + '-abcdef')
    assert list(_kept().values()) == [b'content']


@pytest.mark.parametrize('function', UPLOADS)
async def test_file_is_kept_whatever_the_operation_is_called(web_client, function):
    """It can be downloaded, and the file of a later operation with the same name does not replace it."""
    upload, only_paw = UPLOADS[function]
    folders = {}
    for number, name in enumerate(NAMES):
        paw = 'paw%d' % number
        await _store(Agent(paw=paw, host=HOST), name=name, id=paw)
        await upload(web_client, paw if only_paw else '%s-%s' % (HOST, paw))
        [path] = Path(BaseWorld.get_config('exfil_dir'), paw if only_paw else '%s-%s' % (HOST, paw)).rglob('file*')
        folders[name] = path.parent.name
        assert await _shown(web_client, operation_id=paw) == {str(path): b'content'}, name
        if upload is _by_route:
            assert path.parent.parent.name == '%s-%s' % (HOST, paw)
            [operation] = await BaseService.get_service('data_svc').locate('operations', match=dict(id=paw))
            operation.start += timedelta(days=1)
            await upload(web_client, '%s-%s' % (HOST, paw))
            assert len(list(path.parent.parent.rglob('file'))) == 2, name
    assert len(folders) == len(set(NAMES)) >= 100
    if upload is _by_route:  # a name that a folder can have stays as it is, and of any other name the beginning stays
        assert folders['a name'].startswith('a name_2') and folders['Straße 日本'].startswith('Straße 日本_2')
        assert folders['a' * 5000].startswith('a' * 200) and folders['a\0b'].startswith('a_b_2')


@pytest.mark.parametrize('state', [None, *STATES])
@pytest.mark.parametrize('function', UPLOADS)
async def test_file_with_the_same_name_does_not_replace_another(web_client, monkeypatch, function, state):
    """Also in the same second. Only the route has a folder for each operation: there it replaces a file of a running one."""
    upload, only_paw = UPLOADS[function]
    await _store(Agent(paw='abcdef', host=HOST), state)
    replaces = upload is _by_route and state and state not in Operation.get_finished_states()
    for second in (0, 0, 0, 1):
        now = datetime(2030, 1, 1, second=second, tzinfo=timezone.utc)
        monkeypatch.setattr('app.service.file_svc.datetime', mock.Mock(now=mock.Mock(return_value=now)))
        await upload(web_client, 'abcdef' if only_paw else HOST + '-abcdef')
    assert len(_kept()) == (1 if replaces else 4)
    assert await _shown(web_client) == _kept()
    assert not state or await _shown(web_client, operation_id='op') == _kept()


async def test_data_that_arrives_twice_over_dns_is_one_file(web_client):
    """A question is asked again when its answer is lost. The next upload gets a folder of its own, for its repeated data too."""
    for content in (b'first', b'second', b'third'):
        await _by_dns(web_client, HOST + '-abcdef', content, content)
    folder = Path(BaseWorld.get_config('exfil_dir'), HOST + '-abcdef')
    assert _kept() == {'%s%s/file-%s' % (folder, end, DNS_REQUEST): content
                       for end, content in (('', b'first'), ('_2', b'second'), ('_3', b'third'))}


async def test_files_with_the_same_name_sent_together_are_all_kept(web_client):
    await _store(Agent(paw='abcdef', host=HOST), None)
    sent = [[text % number for text in (b'%d', b'%d again')] for number in range(10)]
    await asyncio.gather(*(_by_route(web_client, HOST + '-abcdef', *(content.ljust(LARGE) for content in contents)) for contents in sent))
    kept = _kept()
    assert {len(content) for content in kept.values()} == {LARGE}
    assert sorted(content.rstrip() for content in kept.values()) == sorted(sum(sent, []))
    assert await _shown(web_client) == kept


async def test_file_with_the_same_name_replaces_the_first_during_an_operation(web_client):
    await _store(Agent(paw='abcdef', host=HOST))
    for content in (b'first', b'second'):
        await _by_route(web_client, HOST + '-abcdef', content)
    assert list(_kept().values()) == [b'second']


@pytest.mark.parametrize('sender, paw', [
    ('a-host-abcdef', 'abcdef'), ('abcdef', 'abcdef'), ('renamed-host-abcdef', 'abcdef'),
    ('host-web-01', 'web-01'), ('other-web-01', '01'), ('unknown-web-01', 'web-01'),  # the host decides, then the longer name
    ('a-host-01', '01'), ('', None), ('-', None), ('a-host', None), ('a-host-', None), ('a-host-unknown', None),
    ('a-host-xabcdef', None), ('a-host-ABCDEF', None), ('a-host-abcdef-1', None)])
async def test_agent_is_found_by_its_whole_name(web_client, sender, paw):
    for agent in (Agent(paw='abcdef', host='a-host'), Agent(paw='web-01', host='host'), Agent(paw='01', host='other-web')):
        await _store(agent, None)
    assert BaseService.get_service('file_svc').find_uploading_agent(sender) == paw


@pytest.mark.parametrize('headers', [{}, {'X-Request-ID': ''}, {'X-Request-ID': 'a-host-unknown'}])
async def test_file_without_a_known_sender_is_refused_with_a_reason(web_client, caplog, headers):
    await _store(Agent(paw='abcdef', host=HOST))
    form = aiohttp.FormData()
    form.add_field('file', b'content', filename='file')
    with caplog.at_level(logging.WARNING, logger='rest_api'):
        async with web_client.post('/file/upload', data=form, headers=headers) as answer:
            assert answer.status == 400
            assert 'X-Request-Id' in await answer.text()
    assert not Path(BaseWorld.get_config('exfil_dir')).exists()
    assert repr(headers.get('X-Request-ID', '')) in caplog.text


@pytest.mark.parametrize('too_long', [0, 1])
@pytest.mark.parametrize('host, paw', [('a' * (MAX_NAME_BYTES - len('-abcdef')), 'abcdef'), ('', 'b' * MAX_NAME_BYTES), ('', 'folder/' + 'b' * MAX_NAME_BYTES)])
async def test_an_agent_with_a_long_name(web_client, host, paw, too_long):
    """The folder for its files gets the name. If no folder can have it, the file is refused with the reason and no folder is made."""
    host, paw = (host + 'a' * too_long, paw) if host else (host, paw + 'b' * too_long)
    await _store(Agent(paw=paw, host=host))
    form = aiohttp.FormData()
    form.add_field('file', b'content', filename='file')
    name = '%s-%s' % (host, paw) if host else paw
    async with web_client.post('/file/upload', data=form, headers={'X-Request-ID': name}) as answer:
        assert answer.status == (400 if too_long else 200)
        assert ('too long' in await answer.text()) == bool(too_long)
    folder = Path(BaseWorld.get_config('exfil_dir'))
    assert folder.exists() != bool(too_long) and (too_long or (folder / name).is_dir())


@pytest.mark.parametrize('system', ['nt'], indirect=True)
@pytest.mark.parametrize('function', UPLOADS)
async def test_file_is_refused_if_windows_has_no_folder_for_it(web_client, system, tmp_path, function):
    """No folder is made for it, and the files of the other agents are still listed."""
    upload, only_paw = UPLOADS[function]
    paws = ['C:\\x', 'C:x', '\\\\host\\x', '..\\..\\x', 'a:b', 'CON', 'good']
    for paw in paws:
        await _store(Agent(paw=paw, host='..\\' if paw != 'good' else HOST), name='op', id=paw)
    for paw in paws[:-1]:
        before = set(tmp_path.rglob('*'))
        with pytest.raises((ValueError, AssertionError)):  # an answer other than 200 is an AssertionError
            await upload(web_client, paw)
        assert set(tmp_path.rglob('*')) == before, paw
        assert await _shown(web_client, operation_id=paw) == {}
    await upload(web_client, 'good')
    assert await _shown(web_client) == await _shown(web_client, operation_id='good') == _kept()
    assert len(_kept()) == 1


def test_uploads_match_the_app():
    found = set()
    for path in APP.rglob('*.py'):
        for cls in (node for node in ast.parse(path.read_text()).body if isinstance(node, ast.ClassDef)):
            for function in (node for node in cls.body if isinstance(node, ast.AsyncFunctionDef)):
                calls = [ast.unparse(node) for node in ast.walk(function) if isinstance(node, ast.Call)]
                if any('.create_exfil_sub_directory(' in call and 'reports_dir' not in call
                       or '.save_file(' in call and 'contacts' in path.parts for call in calls):
                    found.add('%s.%s.%s' % (path.stem, cls.name, function.name))
    assert len(found) >= 5
    assert found == set(UPLOADS)
