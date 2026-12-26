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

"""An operation that the server has accepted can be worked with: none of its routes ends in a server error, from the
moment it is created until it is finished. And what an operation has done stays known: a route that names an agent and its
host still does so after the agent was deleted.

The routes come from the v2 API and the fields of an operation from their schemas, so a new one is tested without a change
here.
"""

import asyncio
import copy
import json
import re
from http import HTTPStatus
from unittest import mock

import marshmallow as ma
import pytest
from aiohttp import test_utils, web

import server
from app.api.v2 import make_app
from app.api.v2.security import pass_option_middleware
from app.objects.c_ability import Ability
from app.objects.c_adversary import Adversary
from app.objects.c_agent import Agent
from app.objects.c_obfuscator import Obfuscator
from app.objects.c_operation import Operation
from app.objects.c_planner import Planner
from app.objects.c_schedule import Schedule
from app.objects.c_source import Source
from app.objects.secondclass.c_executor import Executor
from app.service.app_svc import AppService
from app.service.contact_svc import ContactService
from app.service.data_svc import DataService
from app.service.file_svc import FileSvc
from app.service.knowledge_svc import KnowledgeService
from app.service.learning_svc import LearningService
from app.service.planning_svc import PlanningService
from app.service.rest_svc import RestService
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld

ACCESS = dict(access=[BaseWorld.Access.RED, BaseWorld.Access.APP])
OPERATION = dict(name='new', adversary=dict(adversary_id='adversary'), planner=dict(id='planner'), source=dict(id='source'))
ROUTES = sorted({(route.method, route.resource.canonical) for route in make_app(mock.MagicMock()).router.routes()
                 if route.resource.canonical.startswith('/operations') and route.method not in ('HEAD', 'DELETE')}
                - {('POST', '/operations')})
UNKNOWN = ('unknown', '')
# Known issues: the routes that name less of an agent once it was deleted.
LESS_ALWAYS = set()
# The event log and the report describe the agents the operation itself holds. A finished operation keeps its agents,
# so both still name a deleted one; while it runs it takes its list anew and then can no longer name a deleted agent.
LESS_WHILE_IT_RUNS = {('POST', '/operations/{id}/event-logs'), ('POST', '/operations/{id}/report')}


def _text_fields(schema, path=()):
    """The text fields that a request may set, each as a path of names."""
    for field in schema.load_fields.values():
        here = (*path, field.data_key or field.name)
        if isinstance(field, ma.fields.Nested) and not field.many:
            yield from _text_fields(field.schema, here)
        elif isinstance(field, ma.fields.String):
            yield here


def _saving_routes():
    """The routes that save an operation, also as the task of a schedule, and the text fields each one takes."""
    routes = {}
    for route in make_app(mock.MagicMock()).router.routes():
        if route.resource.canonical in ('/operations', '/operations/{id}', '/schedules', '/schedules/{id}'):
            for schema in [s['schema'] for s in getattr(route.handler, '__schemas__', []) if s['location'] == 'json']:
                routes[route.method, route.resource.canonical] = sorted(_text_fields(schema))
    return routes


def _with(body, path, value):
    """A copy of a request with one value replaced."""
    body = holder = copy.deepcopy(body)
    for name in path[:-1]:
        holder = holder.setdefault(name, {})
    holder[path[-1]] = value
    return body


class Client:
    """The v2 API and its services in a folder of their own. Everybody may ask. An operation starts to run only in a test."""

    def __init__(self):
        BaseService._services['event_svc'] = mock.Mock(fire_event=mock.AsyncMock())
        self.app_svc, self.data_svc = AppService(web.Application(middlewares=[pass_option_middleware])), DataService()
        for service in (ContactService, FileSvc, KnowledgeService, LearningService, PlanningService, RestService):
            service()
        self.services = self.app_svc.get_services()
        self.app_svc.add_service('auth_svc', mock.Mock(is_request_authenticated=mock.AsyncMock(return_value=True),
                                                       get_permissions=mock.AsyncMock(return_value=ACCESS['access']),
                                                       get_requester=mock.AsyncMock(return_value=('red', 'api_key'))))
        self.app_svc.register_subapp('/api/v2', make_app(self.services))
        server.init_swagger_documentation(self.app_svc.application)

    async def start(self):
        await self.data_svc._verify_default_objective_exists()
        ability = Ability(ability_id='ability', name='ability', tactic='discovery', access=BaseWorld.Access.RED,
                          executors=[Executor(name='sh', platform='linux', command='id')])
        for obj in (ability, Adversary(adversary_id='adversary', name='adversary'), Planner(planner_id='planner', name='atomic', description=''),
                    Source(id='source', name='basic'), Agent(paw='agent', executors=['sh'], platform='linux'),
                    Obfuscator(name='plain-text', description='', module='app.obfuscators.plain_text')):
            await self.data_svc.store(obj)
        self.http = test_utils.TestClient(test_utils.TestServer(self.app_svc.application))
        await self.http.start_server()

    async def request(self, method, path, body=None):
        """The status of the answer and its text."""
        async with self.http.request(method, '/api/v2' + path, json=body) as response:
            return response.status, await response.text()

    async def create(self, **fields):
        """Create an operation as the web interface does."""
        status, text = await self.request('POST', '/operations', {**copy.deepcopy(OPERATION), **fields})
        assert status == HTTPStatus.OK, text
        return self.data_svc.ram['operations'][-1]

    async def answers(self, operation, paw='agent'):
        """The status and the text of the answer of each route for operations, asked for an agent and its first link."""
        names = dict(id=operation.id, paw=paw, link_id=next((link.id for link in operation.chain if link.paw == paw), 'link'))
        answers = {(method, path): await self.request(method, re.sub('{(.*?)}', lambda name: names[name[1]], path), {})
                   for method, path in ROUTES}
        assert HTTPStatus.OK in dict(answers.values())
        return answers

    async def errors(self, operation):
        """The routes for operations that end in a server error, and what they answer."""
        return {'%s %s' % route: text for route, (status, text) in (await self.answers(operation)).items()
                if status >= HTTPStatus.INTERNAL_SERVER_ERROR}

    async def plan_links(self, operation):
        """Give each agent of the operation the steps that it can run."""
        for link in await self.services['rest_svc'].build_potential_links(
                operation, operation.agents, await self.services['rest_svc'].build_potential_abilities(operation)):
            operation.add_link(link)
        assert {link.paw for link in operation.chain} == {agent.paw for agent in operation.agents}

    async def restart(self, operation):
        """Restore the saved state, as a new start does. Returns the operation as it is then."""
        await self.data_svc.save_state()
        for objects in self.data_svc.ram.values():
            objects.clear()
        await self.data_svc.restore_state()
        return (await self.data_svc.locate('operations', dict(id=operation.id)))[0]


@pytest.fixture
async def client(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    (tmp_path / 'data' / 'sources').mkdir(parents=True)
    monkeypatch.setattr(BaseService, '_services', {})
    monkeypatch.setattr(BaseWorld, '_app_configuration', dict(
        main=dict(exfil_dir='exfil', reports_dir='reports', encryption_key='key', crypt_salt='salt'),
        agents=dict(untrusted_timer=90), payloads={}))
    monkeypatch.setattr(FileSvc, '_get_encryptor', lambda self: None)  # making one takes a second
    monkeypatch.setattr(Operation, 'run', mock.AsyncMock())
    client = Client()
    await client.start()
    yield client
    await client.http.close()


async def _legacy(client):
    """An operation that the legacy API creates."""
    await client.services['rest_svc'].create_operation(ACCESS, dict(name='new', adversary_id='adversary'))
    await asyncio.sleep(0)
    return client.data_svc.ram['operations'][-1]


class TestOperationInEachStage:
    def test_the_routes_are_found(self):
        assert len(ROUTES) >= 13, ROUTES

    @pytest.mark.parametrize('create', [Client.create, _legacy], ids=['v2', 'legacy'])
    async def test_a_new_operation_has_a_report(self, client, create):
        """It has the objective that the operation will work for."""
        operation = await create(client)
        status, text = await client.request('POST', '/operations/%s/report' % operation.id)
        assert status == HTTPStatus.OK
        assert operation.objective.name == 'default' and '"name": "default"' in text

    @pytest.mark.parametrize('create', [Client.create, _legacy], ids=['v2', 'legacy'])
    async def test_no_route_ends_in_a_server_error(self, client, create):
        operation = await create(client)
        assert await client.errors(operation) == {}, 'before it runs'
        await operation._init_source()
        await operation._load_objective(client.data_svc)
        for state in Operation.States:
            operation.state = state.value
            assert await client.errors(operation) == {}, state
        operation.state = operation.States.RUNNING.value
        await client.plan_links(operation)
        assert await client.errors(operation) == {}, 'with a step'
        client.data_svc.ram['agents'].clear()
        client.data_svc.ram['abilities'].clear()
        assert await client.errors(operation) == {}, 'after its agent and ability were deleted'
        for link in operation.chain:
            link.finish = operation.get_current_timestamp()  # so the operation waits for nobody
        await operation.close(client.services)
        assert operation.finish
        assert await client.errors(operation) == {}, 'finished'


class TestDeletedAgents:
    GONE = dict(paw='paw-of-gone', host='host-of-gone')

    def _add_agent(self, client, place=0):
        """The first one, if no place is given, so that others get links after it."""
        client.data_svc.ram['agents'].insert(place, Agent(executors=['sh'], platform='linux', privilege='Elevated', host_ip_addrs=['192.0.2.1'], **self.GONE))

    async def _names(self, client, operation):
        """Which names of the agent each route has in its answer."""
        answers = await client.answers(operation, self.GONE['paw'])
        return {route: {name for name, value in self.GONE.items() if value in text} for route, (_, text) in answers.items()}

    async def _check_summary(self, client, operation):
        """The drawing of an operation needs each agent, and the host of each one."""
        summary = json.loads((await client.request('GET', '/operations/summary'))[1])[0]
        assert set(summary['agents']) == {link.paw for link in operation.chain}
        assert set(summary['hosts']) == {link.host for link in operation.chain} >= {agent['host'] for agent in summary['agents'].values()}
        gone, host = summary['agents'][self.GONE['paw']], summary['hosts'][self.GONE['host']]
        assert (gone['status'], gone['trusted'], len(gone['links'])) == ('dead', False, 1)
        assert (gone['privilege'], gone['host_ip_addrs'], host['host_ip_addrs']) == ('Elevated', ['192.0.2.1'], ['192.0.2.1'])

    @pytest.mark.parametrize('is_upgraded', [True, False])
    @pytest.mark.parametrize('is_finished', [True, False])
    @pytest.mark.parametrize('is_first', [True, False])
    async def test_every_route_still_names_the_agent_and_its_host(self, client, is_first, is_finished, is_upgraded):
        """Also when the operation has taken its list of agents anew since, after a restart of the server, and if an older
        version had saved the operation, which did not remember the agents of the links."""
        self._add_agent(client, 0 if is_first else len(client.data_svc.ram['agents']))
        operation = await client.create()
        await operation._init_source()
        await operation._load_objective(client.data_svc)
        await client.plan_links(operation)
        for link in operation.chain:
            link.finish = BaseWorld.get_current_timestamp()  # so the operation waits for nobody
        if is_finished:
            await operation.close(client.services)
        if is_upgraded:
            del operation.agents_used
            operation = await client.restart(operation)
            assert not operation.agents_used
        before = {route: names for route, names in (await self._names(client, operation)).items() if names}
        assert len(before) >= (10 if is_finished else 11), sorted(before)

        async def names_less():
            """The routes that name less of the agent than before."""
            after = await self._names(client, operation)
            return {route for route, names in before.items() if not names <= after[route]}

        await client.data_svc.remove('agents', dict(paw=self.GONE['paw']))
        lost = await names_less()
        await self._check_summary(client, operation)
        for paw in ('first newcomer', 'second newcomer'):  # The operation takes its list anew for each one.
            newcomer = await client.data_svc.store(Agent(paw=paw, host='new', executors=['sh'], platform='linux'))
            await client.services['contact_svc']._add_agent_to_operation(newcomer)
            assert (newcomer in operation.agents) != is_finished
            lost |= await names_less()
            await self._check_summary(client, operation)
        operation = await client.restart(operation)
        lost |= await names_less()
        await self._check_summary(client, operation)
        assert lost == LESS_ALWAYS | (set() if is_finished else LESS_WHILE_IT_RUNS)

    @pytest.mark.parametrize('query', ['exclude=id', 'exclude=chain', 'include=chain', 'include=name'])
    async def test_the_choice_of_fields_does_not_change_the_agents_and_hosts(self, client, query):
        """Another agent has the paw of the deleted agent now."""
        self._add_agent(client)
        operation = await client.create()
        await client.plan_links(operation)
        await client.data_svc.remove('agents', dict(paw=self.GONE['paw']))
        await client.data_svc.store(Agent(group='blue', username='blue', host_ip_addrs=['192.0.2.2'], **self.GONE))
        whole, chosen = [json.loads((await client.request('GET', '/operations/summary' + end))[1])[0] for end in ('', '?' + query)]
        assert (chosen['agents'], chosen['hosts']) == (whole['agents'], whole['hosts'])
        name, field = query.split('=')
        assert set(chosen) == {'agents', 'hosts'} | (set(whole) & {field} if name == 'include' else set(whole) - {field})
        assert whole['hosts'][self.GONE['host']]['host_ip_addrs'] == ['192.0.2.1'] and 'chain' not in chosen


class TestTextsInARequest:
    def test_the_routes_that_save_an_operation_are_found(self):
        routes = _saving_routes()
        assert len(routes) >= 5, routes
        assert all(any('obfuscator' in path for path in fields) for fields in routes.values())

    @pytest.mark.parametrize('method, path', _saving_routes())
    async def test_an_unknown_value_is_refused_or_works(self, client, method, path):
        """An object that a request names and that does not exist, or a text in the wrong form."""
        problems, accepted, collection = {}, [], path.split('/')[1]
        body = {} if method == 'PATCH' else OPERATION if collection == 'operations' else dict(schedule='0 0 1 1 *', task=OPERATION)
        for field, value in [(field, value) for field in _saving_routes()[method, path] for value in UNKNOWN]:
            client.data_svc.ram['operations'].clear()
            operation = await client.create()
            client.data_svc.ram['schedules'][:] = [Schedule('0 0 1 1 *', copy.deepcopy(operation), id=operation.id)]
            status, text = await client.request(method, path.replace('{id}', operation.id), _with(body, field, value))
            if status == HTTPStatus.OK:
                accepted.append(field)
                saved = client.data_svc.ram[collection][-1]
                saved = saved.task if collection == 'schedules' else saved
                saved.set_start_details()  # and its agents, as the scheduler does
                await saved.update_operation_agents(client.services)
                client.data_svc.ram['operations'][:] = [saved]
                errors = await client.errors(saved)
                if errors:
                    problems[field, value] = sorted(errors)
            elif status >= HTTPStatus.INTERNAL_SERVER_ERROR:
                problems[field, value] = status
        assert problems == {}
        assert accepted or method == 'PATCH', 'the request has to work with valid values'

    @pytest.mark.parametrize('name, value', [('obfuscator', 'unknown'), ('jitter', '2-8')])
    async def test_a_refusal_says_what_to_send(self, client, name, value):
        operation = await client.create()
        for method, path, body in [('POST', '/operations', {**OPERATION, name: value}),
                                   ('POST', '/schedules', dict(schedule='0 0 1 1 *', task={**OPERATION, name: value}))]:
            status, text = await client.request(method, path, body)
            assert status == HTTPStatus.BAD_REQUEST and {'obfuscator': 'plain-text', 'jitter': '2/8'}[name] in text
        assert client.data_svc.ram['operations'] == [operation] and not client.data_svc.ram['schedules']

    @pytest.mark.parametrize('name, value', [('obfuscator', 'unknown'), ('obfuscator', ''), ('jitter', '2-8'), ('state', 'unknown'), ('state', ''),
                                             ('autonomous', 'yes'), ('auto_close', ''), ('visibility', 'half'), ('use_learning_parsers', 'no')])
    async def test_the_legacy_api_refuses_it_too(self, client, name, value):
        rest_svc, data = client.services['rest_svc'], dict(name='new', adversary_id='adversary')
        with pytest.raises(web.HTTPBadRequest):
            await rest_svc.create_operation(ACCESS, {**data, name: value})
        with pytest.raises(web.HTTPBadRequest):
            await rest_svc.create_schedule(ACCESS, dict(operation={**data, name: value}, schedule=dict(hour=0, minute=0)))
        assert not client.data_svc.ram['operations'] and not client.data_svc.ram['schedules']

    async def test_the_legacy_api_changes_nothing_with_an_unknown_obfuscator(self, client):
        rest_svc, operation = client.services['rest_svc'], await client.create()
        with pytest.raises(web.HTTPBadRequest):
            await rest_svc.update_operation(operation.id, state='paused', obfuscator='unknown')
        assert (operation.state, operation.obfuscator) == ('running', 'plain-text')
        with pytest.raises(web.HTTPBadRequest):
            await rest_svc.task_agent_with_ability('agent', 'ability', 'unknown')
        assert not client.data_svc.ram['agents'][0].links
