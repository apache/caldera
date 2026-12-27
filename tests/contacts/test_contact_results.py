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
"""A result is kept if Caldera knows its link, wherever the command came from and whichever contact brings the result. The
others are counted in one line of the log.

The contacts and routes are found at run time. A new contact needs a line in SENDERS that says how a message of an agent
reaches it."""
import asyncio
import inspect
import json
import logging
import re
import socket
from base64 import b64encode
from contextlib import suppress
from pathlib import Path
from unittest import mock

import pytest
import yaml
from dns import message as dns_message

from app.contacts.utility.c_tcp_session import TCPSession
from app.objects.c_ability import Ability
from app.objects.c_adversary import Adversary
from app.objects.c_agent import AgentFieldsSchema
from app.objects.c_obfuscator import Obfuscator
from app.objects.c_operation import Operation
from app.objects.c_source import Source
from app.objects.secondclass.c_executor import Executor
from app.objects.secondclass.c_instruction import Instruction
from app.objects.secondclass.c_link import Link, LinkSchema
from app.objects.secondclass.c_result import Result
from app.service.data_svc import DataService
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld
from tests.wrong_kinds import KINDS

PAW = 'results-agent'
RESULTS = Path('data/results')
SHORT = 250  # characters, enough for a line of the log that quotes at most 100 of an agent


def _encoded(message):
    return b64encode(json.dumps(message).encode()).decode()


def _result(link_id, output='text'):
    return dict(id=link_id, output=b64encode(output.encode()).decode(), stderr='', exit_code='0', pid='1', status='0')


class _Server:
    """The services and web application of a running server, in an empty folder, with one agent."""

    def __init__(self, client):
        self.client = client
        self.events = []

    def __getattr__(self, name):
        return BaseService.get_service(name)

    async def start(self, profile):
        for folder in ('data/results', 'data/exfil', 'data/payloads'):
            Path(folder).mkdir(parents=True)
        await self._until_contacts_are_ready()
        await self.data_svc.store(Obfuscator(name='plain-text', description='', module='app.obfuscators.plain_text'))
        await self.event_svc.register_global_event_listener(
            lambda event, **about: self.events.append((event, about.get('link_id'))))
        await self.contact_svc.handle_heartbeat(**profile)
        return self

    async def _until_contacts_are_ready(self):
        """The contacts that listen on a port of their own start in the background. Events need one of them."""
        [ftp] = [contact for contact in self.contact_svc.contacts if contact.name == 'ftp']
        for _ in range(600):
            try:
                await self.event_svc.fire_event(exchange='test', queue='ready')
                if ftp.server:
                    return
            except OSError:
                pass
            await asyncio.sleep(0.05)
        raise TimeoutError('the contacts did not start')

    async def agent(self):
        return (await self.data_svc.locate('agents', dict(paw=PAW)))[0]

    async def ability(self, name, **kwargs):
        executor = Executor(name='sh', platform='linux', command='echo %s' % name, **kwargs)
        return await self.data_svc.store(Ability(ability_id=name, name=name, tactic='test', technique_id='T0000',
                                                 technique_name='test', executors=[executor], access=BaseWorld.Access.RED))

    async def operation(self, name):
        return await self.data_svc.store(Operation(name=name, id=name, agents=[await self.agent()], state='running',
                                                   adversary=Adversary(name=name, adversary_id=name),
                                                   source=Source(id=name, name=name, facts=[]),
                                                   access=BaseWorld.Access.RED))

    async def known_link(self):
        """A link that the agent has, and that no contact hands out."""
        agent = await self.agent()
        [link] = await agent.task([await self.ability('known')], 'plain-text')
        link.collect = link.decide
        return link

    async def send(self, results):
        return await self.contact_svc.handle_heartbeat(paw=PAW, results=results)

    def completed(self):
        return [link_id for event, link_id in self.events if event == 'link/completed']

    def kept(self):
        """What a message can leave behind: files, events and stored objects."""
        return dict(files=sorted(str(path) for path in Path('.').rglob('*') if path.is_file()),
                    events=self.completed(),
                    objects={name: len(stored) for name, stored in self.data_svc.ram.items()})


@pytest.fixture
def shared_state():
    """Puts the services and settings back that all tests share."""
    services, settings = dict(BaseService._services), dict(BaseWorld._app_configuration)
    yield
    BaseService._services.clear()
    BaseService._services.update(services)
    BaseWorld._app_configuration = settings


def _ports(config):
    """The settings of the contacts that name a port to listen on -> this port"""
    found = {name: re.fullmatch(r'(?:[\d.]+:)?(\d+)', str(value)) for name, value in config.items()
             if name.startswith('app.contact.')}
    return {name: int(port[1]) for name, port in found.items() if port}


def _bind(port, kind):
    sock = socket.socket(type=kind)
    try:
        sock.bind(('0.0.0.0', port))
    except OSError:
        sock.close()
        raise
    return sock


def _free_ports(number):
    """Different ports that are free for TCP and for UDP"""
    ports, held = set(), []
    while len(ports) < number:
        held.append(_bind(0, socket.SOCK_STREAM))
        port = held[-1].getsockname()[1]
        with suppress(OSError):
            held.append(_bind(port, socket.SOCK_DGRAM))
            ports.add(port)
    for sock in held:
        sock.close()
    return ports


def _is_taken(port):
    try:
        for kind in (socket.SOCK_STREAM, socket.SOCK_DGRAM):
            _bind(port, kind).close()
    except OSError:
        return True
    return False


@pytest.fixture
def free_ports(monkeypatch):
    """The contacts listen on free ports, because another program, or the test before, may still have the usual ones."""
    apply_config = BaseWorld.apply_config

    def apply_with_free_ports(name, config, **kwargs):
        usual = _ports(config)
        for (setting, port), free in zip(usual.items(), _free_ports(len(usual))):
            config[setting] = free if config[setting] == port else config[setting].replace(':%d' % port, ':%d' % free)
        apply_config(name, config, **kwargs)

    monkeypatch.setattr(BaseWorld, 'apply_config', apply_with_free_ports)


@pytest.fixture
def usual_ports():
    """The ports of the shipped settings. All of them are taken."""
    ports = _ports(yaml.safe_load((Path(__file__).parents[2] / 'conf' / 'default.yml').read_text()))
    held = []
    for port in ports.values():
        for kind in (socket.SOCK_STREAM, socket.SOCK_DGRAM):
            with suppress(OSError):  # another program has it
                held.append(_bind(port, kind))
                if kind == socket.SOCK_STREAM:
                    held[-1].listen()
    yield ports
    for sock in held:
        sock.close()


@pytest.fixture
async def server(shared_state, free_ports, api_v2_client, agent_profile, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setitem(BaseWorld._app_configuration['agents'], 'bootstrap_abilities', [])
    monkeypatch.setitem(BaseWorld._app_configuration['agents'], 'deadman_abilities', [])
    return await _Server(api_v2_client).start(agent_profile(paw=PAW))


async def _by_route(path, server, contact, message):
    async with server.client.post(path, data=_encoded(message)) as answer:
        await answer.read()


async def _by_dns(server, contact, message):
    data = json.dumps(message).encode().hex()
    pieces = [data[i:i + 60] for i in range(0, len(data), 60)]
    for index, piece in enumerate(pieces):
        name = '%s.be.%d.%d.%s.%s' % (len(server.events) + 1000, index, len(pieces), piece, contact.handler.domain)
        await contact.handler.generate_dns_tunneling_response_bytes(dns_message.make_query(name, 'a').to_wire())


async def _by_ftp(server, contact, message):
    await contact.server.handle_agent_file(['', PAW, 'Results.txt'], json.dumps(message).encode())


async def _by_gist(server, contact, message):
    gist = dict(id='1', description='results-%s' % PAW, files=dict(f=dict(raw_url='', filename='f')))
    with mock.patch.multiple(contact, _get_gists=mock.AsyncMock(return_value=[gist]), _delete_gists=mock.AsyncMock(),
                             _fetch_content=mock.AsyncMock(return_value=_encoded(message)), _post_gist=mock.AsyncMock()):
        await contact.handle_beacons(await contact.get_results())


async def _by_slack(server, contact, message):
    found = [dict(text='results-%s | %s' % (PAW, _encoded(message)))]
    with mock.patch.object(contact, '_get_raw_slack_data_and_delete', mock.AsyncMock(return_value=found)):
        await contact.handle_beacons(await contact.get_results())


async def _by_tcp(server, contact, message):
    """A session never names a link itself: Caldera sends it a command and takes the reply as the result."""
    [result] = message['results']
    command = Instruction(id=result['id'], command=result['output'], executor='sh', sleep=0)
    reader, writer = asyncio.StreamReader(), mock.Mock(is_closing=mock.Mock(return_value=False))
    reader.feed_data(json.dumps(dict(status=0, response='text')).encode())
    contact.tcp_handler.sessions.append(TCPSession(id=1, paw=PAW, reader=reader, writer=writer))
    with mock.patch.object(server.contact_svc, '_get_instructions', mock.AsyncMock(return_value=[command])):
        await contact.handle_sessions()
    contact.tcp_handler.sessions.clear()


async def _by_udp(server, contact, message):
    others = asyncio.all_tasks()
    contact.handler.datagram_received(json.dumps({'tag': 'beacon', 'executors': 'sh', **message}).encode(), ('127.0.0.1', 0))
    await asyncio.gather(*(asyncio.all_tasks() - others))


async def _by_websocket(server, contact, message):
    connection = mock.Mock(recv=mock.AsyncMock(return_value=json.dumps(message)))
    connection.request.path = '/beacon/1'
    await contact.handler.handle(connection)


SENDERS = dict(
    dns=_by_dns,
    ftp=_by_ftp,
    gist=_by_gist,
    html=lambda *args: _by_route(BaseWorld.get_config('app.contact.html'), *args),
    http=lambda *args: _by_route('/beacon', *args),
    slack=_by_slack,
    tcp=_by_tcp,
    udp=_by_udp,
    websocket=_by_websocket,
)
BRING_NO_RESULTS = {'websocket': 'brings no results of agents'}


async def test_every_contact_listens_although_the_usual_ports_are_taken(usual_ports, server):
    ports = _ports(BaseWorld.get_config())
    assert len(usual_ports) >= 6 and ports.keys() == usual_ports.keys()
    assert not set(ports.values()) & set(usual_ports.values())
    for _ in range(600):
        silent = [setting for setting, port in ports.items() if not _is_taken(port)]
        if not silent:
            break
        await asyncio.sleep(0.05)
    assert silent == []


class TestResultsOfUnknownLinks:

    async def test_result_of_an_unknown_link_is_dropped(self, server, caplog):
        known = await server.known_link()
        before = server.kept()
        caplog.set_level(logging.DEBUG)

        unknown = 'unknown\n' + 'x' * 5000
        await server.send([_result(unknown), _result('other'), _result(known.id), _result(unknown)])

        after = server.kept()
        assert set(after['files']) - set(before['files']) == {str(RESULTS / known.id)}
        assert after['events'] == [known.id]
        assert after['objects'] == before['objects']
        [line] = [record.getMessage() for record in caplog.records if 'unknown link' in record.getMessage()]
        assert '3 result(s)' in line and PAW in line and len(line) < SHORT
        assert not [record for record in caplog.records if 'x' * 100 in record.getMessage()]

    async def test_answer_does_not_depend_on_the_link(self, server):
        await server.operation('op')
        for link_id in ((await server.known_link()).id, 'unknown'):
            agent, instructions = await server.send([_result(link_id)])
            assert (agent.paw, instructions) == (PAW, [])

    async def test_no_contact_keeps_a_result_of_an_unknown_link(self, server, caplog):
        contacts = {contact.name: contact for contact in server.contact_svc.contacts}
        assert len(contacts) >= 9
        assert not set(contacts) ^ set(SENDERS), 'say in SENDERS how a message of an agent reaches each contact'

        left, bring_results, announced, lines = {}, set(), set(), {}
        for name, contact in contacts.items():
            unknown, before = 'unknown-%s-' % name + 'x' * 200, server.kept()  # could be the name of a file
            with caplog.at_level(logging.INFO):
                caplog.clear()
                await SENDERS[name](server, contact, dict(paw=PAW, results=[_result(unknown)]))
                lines[name] = [record.getMessage() for record in caplog.records if record.name != 'aiohttp.access']
            if server.kept() != before:
                left[name] = server.kept()
            known = await server.known_link()
            await SENDERS[name](server, contact, dict(paw=PAW, results=[_result(known.id)]))
            if (RESULTS / known.id).exists():
                bring_results.add(name)
            if known.id in server.completed():
                announced.add(name)
        assert not left
        assert announced == bring_results
        assert bring_results == set(contacts) - set(BRING_NO_RESULTS)
        assert not {name: found for name, found in lines.items()
                    if len(found) > 1 or any(len(line) > SHORT or 'x' * 101 in line for line in found)}

    async def test_no_route_keeps_a_result_of_an_unknown_link(self, server):
        """Every route gets the same message of an agent, also those that take none."""
        routes = {(route.method.replace('*', 'POST'), route.resource.canonical.replace('{', '').replace('}', ''))
                  for route in server.app_svc.application.router.routes() if route.resource}
        assert len(routes) >= 120

        async def ask(method, path, link_id):
            message = dict(paw=PAW, results=[_result(link_id)])
            for body in (_encoded(message), json.dumps(message)):
                async with server.client.request(method, path, data=body, allow_redirects=False) as answer:
                    await answer.read()

        left, bring_results = {}, set()
        for route in sorted(routes):
            before = server.kept()
            await ask(*route, 'unknown')
            if server.kept() != before:
                left[route] = server.kept()
            known = await server.known_link()
            await ask(*route, known.id)
            if (RESULTS / known.id).exists():
                bring_results.add(route)
        assert not left
        assert len(bring_results) >= 2


async def _command_of_an_operator(server):
    await server.operation('manual')
    await server.rest_svc.add_manual_command(dict(access=(BaseWorld.Access.RED,)),
                                             dict(operation='manual', agent=PAW, executor='sh', command='echo manual'))


async def _potential_link(server):
    operation = await server.operation('potential')
    await server.ability('potential')
    potential = await server.rest_svc.get_potential_links(operation.id, PAW)
    link = next(lnk for lnk in operation.potential_links if lnk.ability.ability_id == 'potential')
    assert link.id in [lnk['id'] for lnk in potential['links']]
    await server.rest_svc.apply_potential_link(Link.load(dict(
        id=link.id, paw=link.paw, command=link.command, ability=link.ability, executor=link.executor)))


async def _new_command_in_the_web_interface(server):
    await server.operation('web')
    await server.client.post('/enter', data=dict(username='admin', password='admin'))
    answer = await server.client.post('/api/v2/operations/web/potential-links', json=dict(
        paw=PAW, executor=dict(name='sh', platform='linux', command='echo web')))
    assert answer.status == 200, await answer.text()
    server.client.session.cookie_jar.clear()


async def _clean_up_command(server):
    operation, ability = await server.operation('clean-up'), await server.ability('clean-up', cleanup=['echo cleaned'])
    link = Link.load(dict(command='', paw=PAW, ability=ability, executor=next(ability.executors), id='done'))
    link.finish = link.collect = link.decide
    operation.add_link(link)
    [clean_up] = await server.planning_svc.get_cleanup_links(operation, await server.agent())
    operation.add_link(clean_up)


async def _ability_of_the_access_page(server):
    await server.ability('access')
    assert await server.rest_svc.task_agent_with_ability(PAW, 'access', 'plain-text')


async def _bootstrap_ability(server):
    await server.ability('bootstrap')
    BaseWorld.set_config('agents', 'bootstrap_abilities', ['bootstrap'])
    await (await server.agent()).bootstrap(server.data_svc)


async def _deadman_ability(server):
    await server.ability('deadman')
    BaseWorld.set_config('agents', 'deadman_abilities', ['deadman'])
    await (await server.agent()).deadman(server.data_svc)


GIVE_COMMAND = [_command_of_an_operator, _potential_link, _new_command_in_the_web_interface, _clean_up_command,
                _ability_of_the_access_page, _bootstrap_ability, _deadman_ability]


async def _nothing(server):
    pass


async def _operations_finish(server):
    for operation in await server.data_svc.locate('operations'):
        operation.state = operation.states['FINISHED']
        operation.finish = operation.get_current_timestamp()


async def _new_potential_links(server):
    for operation in await server.data_svc.locate('operations'):
        await server.rest_svc.get_potential_links(operation.id)


async def _agent_is_changed(server):
    agent = await server.agent()
    await server.data_svc.store(type(agent)(paw=PAW, group='other', sleep_min=1, sleep_max=2, watchdog=3))


async def _restart(server):
    await server.data_svc.save_state()
    server.file_svc.data_svc = DataService()
    await server.data_svc.restore_state()


class TestResultsOfGivenCommands:

    @pytest.mark.parametrize('meanwhile', [_nothing, _operations_finish, _new_potential_links, _agent_is_changed, _restart])
    async def test_result_of_every_given_command_is_kept(self, server, meanwhile):
        given = {}
        for give in GIVE_COMMAND:
            await give(server)
            _, instructions = await server.contact_svc.handle_heartbeat(paw=PAW)
            assert len(instructions) == 1, give.__name__
            given[instructions[0].id] = give.__name__
        await meanwhile(server)

        for link_id in given:
            await server.send([_result(link_id, 'result of %s' % link_id)])

        for link_id, name in given.items():
            kept = json.loads(BaseWorld.decode_bytes(server.file_svc.read_result_file(link_id)))
            assert kept['stdout'] == 'result of %s' % link_id, name
            link = await server.app_svc.find_link(link_id)
            assert link.finish and link.output and link.status == 0, name
        assert server.completed() == list(given)

    async def test_result_of_a_link_that_is_only_potential_is_kept(self, server):
        operation = await server.operation('potential')
        await server.ability('potential')
        await server.rest_svc.get_potential_links(operation.id, PAW)
        [link] = operation.potential_links

        await server.send([_result(link.id)])

        assert (RESULTS / link.id).exists() and server.completed() == [link.id]

    async def test_result_is_kept_and_announced_whatever_field_an_agent_leaves_out(self, server):
        """The fields are found in the class of a result. An agent must send those without a value of their own."""
        fields = inspect.signature(Result).parameters.values()
        optional = [field.name for field in fields if field.default is not field.empty]
        assert len(optional) >= 5
        whole = dict(_result(''), agent_reported_time='2026-01-01T00:00:00Z')
        for left_out in [[name] for name in optional] + [optional]:
            link = await server.known_link()
            await server.send([{name: value for name, value in dict(whole, id=link.id).items() if name not in left_out}])
            assert (RESULTS / link.id).exists() and link.finish, left_out
            assert server.completed()[-1:] == [link.id], left_out

    async def test_result_counts_whatever_its_other_fields_hold(self, server):
        """The command is over, and its output is kept: nothing else that an agent sends about it takes that away."""
        others = [field.name for field in inspect.signature(Result).parameters.values() if field.name not in ('id', 'output')]
        assert len(others) >= 5
        for name in (*others, 'output', 'unknown'):
            for value in (*KINDS.values(), '', '12', '2026-01-01 00:00:00', 'NaN', 1e400, {'a': {'b': ['c']}}):
                link = await server.known_link()
                await server.send([{**_result(link.id), name: value}])
                assert link.finish and server.completed()[-1:] == [link.id], (name, value)
                assert not LinkSchema(partial=True).validate(json.loads(json.dumps(link.schema.dump(link)))), (name, value)
                if name not in ('output', 'stderr') or name == 'stderr' and not isinstance(value, (str, int, float)):
                    kept = json.loads(BaseWorld.decode_bytes(server.file_svc.read_result_file(link.id)))
                    assert kept['stdout'] == 'text', (name, value)

    async def test_status_that_nobody_can_read_is_no_success(self, server):
        for status, expected in ((0, 'SUCCESS'), ('0', 'SUCCESS'), ('124', 'TIMEOUT'), (None, 'SUCCESS'), ('', 'ERROR'), ('done', 'ERROR'), (1e400, 'ERROR')):
            link = await server.known_link()
            await server.send([dict(_result(link.id), status=status)])
            assert link.status == link.states[expected], status

    async def test_result_counts_whatever_the_beacon_says_about_the_agent(self, server):
        """The same by every contact, with a value of each kind in all fields of an agent at once."""
        agent = await server.agent()
        usual, fields = dict(vars(agent)), set(agent.schema.fields) - {'paw'}
        contacts = {contact.name: contact for contact in server.contact_svc.contacts}
        assert len(fields) >= 25 and len(contacts) >= 9
        for name, contact in contacts.items():
            for value in KINDS.values():
                vars(agent).update(usual, links=[])
                link = await server.known_link()
                await SENDERS[name](server, contact, dict(dict.fromkeys(fields, value), paw=PAW, results=[_result(link.id)], unknown=value))
                assert bool(link.finish) is (name not in BRING_NO_RESULTS), (name, value)
                assert not AgentFieldsSchema().validate(json.loads(json.dumps(agent.schema.dump(agent)))), (name, value)

    async def test_result_that_arrives_twice_is_kept_twice(self, server):
        link = await server.known_link()
        for output in ('first', 'second'):
            await server.send([_result(link.id, output)])
            assert output in BaseWorld.decode_bytes(server.file_svc.read_result_file(link.id))
        assert server.completed() == [link.id] * 2

    async def test_big_result_is_kept(self, server):
        link, output = await server.known_link(), 'line\n' * 10 ** 6
        async with server.client.post('/beacon', data=_encoded(dict(paw=PAW, results=[_result(link.id, output)]))) as answer:
            assert answer.status == 200
        kept = BaseWorld.decode_bytes(server.file_svc.read_result_file(link.id), strip_newlines=False)
        assert json.loads(kept)['stdout'] == output
