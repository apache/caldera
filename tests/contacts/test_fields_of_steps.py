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
"""What core says about a step reaches the agent, or the result of the step, whichever contact the agent uses.

The contacts are found in app/contacts and the fields in the schema of an instruction. Each field is changed by itself, and then
something has to change in what the contact sends to the agent, in its pause or in the result. The planned step is made here, and
core's own code turns it into the instruction for the agent. Replaced are the outside, that is the agent and the web pages of others
that some contacts write to, and the search for the steps of an agent."""
import asyncio
import importlib
import json
import re
import socket
from pathlib import Path
from unittest import mock

import aiohttp_jinja2
import jinja2
import marshmallow as ma
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from app.contacts.contact_tcp import FETCH
from app.contacts.utility.c_tcp_session import TCPSession
from app.objects.c_ability import Ability
from app.objects.c_agent import Agent
from app.objects.secondclass.c_executor import Executor
from app.objects.secondclass.c_instruction import InstructionSchema
from app.objects.secondclass.c_link import Link
from app.service.app_svc import AppService
from app.service.contact_svc import ContactService
from app.service.data_svc import DataService
from app.service.file_svc import FileSvc
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld

ROOT = Path(__file__).resolve().parents[2]
CONTACTS = sorted(path.stem.partition('_')[2] for path in (ROOT / 'app' / 'contacts').glob('contact_*.py'))
FIELDS = sorted(InstructionSchema().fields)
FEWEST = dict(contacts=9, fields=9)  # as many as there were on 23 December 2026
LIMIT = 30  # seconds for an answer, on a busy machine
UUID = re.compile('[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}')  # new in every message, whatever it says
VALUES = {  # two different ones for each type of a field; a text is a name of a file and, as a command is, in base64
    ma.fields.String: [BaseWorld.encode_string(word) for word in ('one', 'two')],
    ma.fields.Integer: [1, 2],
    ma.fields.Boolean: [False, True],
    ma.fields.List: [['one.txt'], ['two.txt']],
}
BEACON = dict(paw='agent1', platform='linux')

GIVES_NO_STEPS = {'websocket': 'it carries what a user types in the terminal window'}
LOSES_STEPS = {'udp': 'it answers every report in the same way, so a step for its agent counts as given but never arrives, and never ends'}
KEPT_BACK = {
    ('tcp', 'deadman'): 'only an agent that says it can do so gets such a step, and a terminal agent does not',
    ('tcp', 'executor'): 'a terminal agent runs every step in its first shell',
    ('tcp', 'timeout'): 'an answer that comes later is still the answer to the command, so the contact waits for it',
    ('tcp', 'uploads'): 'a terminal agent is not asked for files yet',
}


async def _web_page(contact, services, sent):
    app = web.Application()
    contact.app_svc = AppService(app)
    aiohttp_jinja2.setup(app, loader=jinja2.FunctionLoader(lambda name: '{{ instructions }}'))
    await contact.start()
    [address] = {route.resource.canonical for route in app.router.routes()}
    async with TestClient(TestServer(app, host='127.0.0.1')) as client:
        answer = await client.post(address, data=BaseWorld.encode_string(json.dumps(BEACON)))
        assert answer.status == 200
        sent.append(await answer.text())


async def _ftp(contact, services, sent):
    contact.set_up_server()
    await contact.server.handle_agent_file([BEACON['paw'], 'Alive.txt'], json.dumps(BEACON).encode())
    sent += [path.read_text() for path in Path(contact.server.ftp_server_dir).rglob('*') if path.is_file()]


async def _page_of_others(contact, services, sent):
    """The contact writes to a service on the internet. Here nothing leaves this machine"""
    class Session:
        def __init__(self, **_):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            pass

        def _answer(self, text):
            answer = mock.MagicMock()
            answer.__aenter__.return_value.text = mock.AsyncMock(return_value=text)
            return answer

        def get(self, url):
            return self._answer(json.dumps([] if contact.name == 'gist' else dict(messages=[])))

        def post(self, url, json=None, data=None):
            sent.append(json or data)
            return self._answer('')

    with mock.patch('aiohttp.ClientSession', Session), mock.patch('aiohttp.TCPConnector'):
        await contact.handle_beacons([dict(BEACON)])


async def _dns(contact, services, sent):
    sent.append(await contact.handler._get_beacon_response(dict(BEACON)))


async def _tcp(contact, services, sent):
    """The agent has every file and does what it is told"""
    reader, writer = asyncio.StreamReader(), mock.Mock(is_closing=lambda: False)

    def write(line):
        sent.append(line)
        reader.feed_data(json.dumps(dict(response='good', status=int(line.decode().strip() == FETCH), pwd='/folder')).encode())  # no file named, so not done

    async def pause(session, seconds):
        sent.append('pause of %s' % seconds)

    writer.write = write
    contact.tcp_handler.sessions.append(TCPSession(id=1, paw=BEACON['paw'], reader=reader, writer=writer))
    with mock.patch.object(TCPSession, 'pause', pause):
        await asyncio.wait_for(contact.handle_sessions(), LIMIT)


async def _udp(contact, services, sent):
    with socket.socket(type=socket.SOCK_DGRAM) as agent:
        agent.bind(('127.0.0.1', 0))
        agent.setblocking(False)
        message = dict(BEACON, tag='beacon', callback=agent.getsockname()[1])
        contact.handler.datagram_received(json.dumps(message).encode(), ('127.0.0.1', 0))
        sent.append(await asyncio.wait_for(asyncio.get_running_loop().sock_recv(agent, 65536), LIMIT))


async def _websocket(contact, services, sent):
    """It asks for no steps: an agent never talks to it"""
    connection = mock.MagicMock()
    connection.request.path = '/' + BEACON['paw']
    await contact.handler.handle(connection)


ASK = {'dns': _dns, 'ftp': _ftp, 'gist': _page_of_others, 'html': _web_page, 'http': _web_page, 'slack': _page_of_others, 'tcp': _tcp, 'udp': _udp, 'websocket': _websocket}


@pytest.fixture
def services(tmp_path, monkeypatch):
    settings = {name: BaseWorld.strip_yml(ROOT / 'conf' / file)[0] for name, file in dict(main='default.yml', agents='agents.yml', payloads='payloads.yml').items()}
    monkeypatch.setattr(BaseWorld, '_app_configuration', settings)
    monkeypatch.setattr(BaseService, '_services', {})
    monkeypatch.setattr(FileSvc, '_get_encryptor', lambda self: None)  # nothing here is a secret, and it needs a second
    monkeypatch.chdir(tmp_path)
    (tmp_path / 'data' / 'payloads').mkdir(parents=True)
    for [name] in VALUES[ma.fields.List]:
        (tmp_path / 'data' / 'payloads' / name).write_text('the content of ' + name)
    for service in (lambda: AppService(None), DataService, ContactService, FileSvc):
        service()
    return BaseService.get_services()


def _planned(fields):
    """A step of an operation from which core makes an instruction with these fields"""
    executor = Executor(name=fields['executor'], platform=BEACON['platform'], timeout=fields['timeout'], payloads=fields['payloads'], uploads=fields['uploads'])
    return Link(id=fields['id'], paw=BEACON['paw'], command=fields['command'], jitter=fields['sleep'], deadman=fields['deadman'], executor=executor,
                ability=Ability(delete_payload=fields['delete_payload']))


async def _seen(contact_name, services, fields):
    """An agent asks for its steps, and there is one with these fields -> whether core counts it as given, and all that comes out of the contact"""
    contact = importlib.import_module('app.contacts.contact_' + contact_name).Contact(services)
    agent, step, sent = Agent(paw=BEACON['paw'], platform=BEACON['platform'], sleep_min=1, sleep_max=1), _planned(fields), []

    async def heartbeat(results=(), **_):
        sent.extend(results)
        return agent, [] if results else [services['contact_svc']._convert_link_to_instruction(step)]

    with mock.patch.object(services['contact_svc'], 'handle_heartbeat', heartbeat):
        await ASK[contact_name](contact, services, sent)
    return bool(step.collect), UUID.sub('', repr(sent))


def _values(number):
    return {name: next(values for kind, values in VALUES.items() if isinstance(field, kind))[number] for name, field in InstructionSchema().fields.items()}


def _known(reason):
    return [pytest.mark.xfail(strict=True, raises=AssertionError, reason=reason)] if reason else []


def _pairs():
    for contact in CONTACTS:
        for field in FIELDS if contact not in {**GIVES_NO_STEPS, **LOSES_STEPS} else ():
            yield pytest.param(contact, field, marks=_known(KEPT_BACK.get((contact, field))))


@pytest.mark.parametrize('contact', [pytest.param(contact, marks=_known(LOSES_STEPS.get(contact))) for contact in CONTACTS])
async def test_step_that_counts_as_given_arrives(services, contact):
    given, first = await _seen(contact, services, _values(0))
    assert not given or first != (await _seen(contact, services, _values(1)))[1], 'the %s contact sends the same, whatever the step is' % contact


@pytest.mark.parametrize('contact, field', _pairs())
async def test_each_field_of_a_step_makes_a_difference(services, contact, field):
    first, second = _values(0), _values(1)
    before = await _seen(contact, services, first)
    assert await _seen(contact, services, first) == before, 'something else changes too'
    assert await _seen(contact, services, {**first, field: second[field]}) != before, 'the %s contact does not pass on "%s"' % (contact, field)


@pytest.mark.parametrize('contact', GIVES_NO_STEPS)
async def test_contact_without_steps_still_takes_none(services, contact):
    given, _ = await _seen(contact, services, _values(0))
    assert not given


def test_tables_match_core():
    assert sorted(ASK) == CONTACTS and len(CONTACTS) >= FEWEST['contacts']
    assert len(FIELDS) >= FEWEST['fields']
    assert {contact for contact, _ in KEPT_BACK} | {*GIVES_NO_STEPS, *LOSES_STEPS} <= set(CONTACTS)
    assert {field for _, field in KEPT_BACK} <= set(FIELDS)
