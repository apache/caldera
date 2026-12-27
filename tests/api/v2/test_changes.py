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

"""A page that takes over the changes from /api/v2/changes shows what it would show after loading everything again.

The routes, the legacy requests, the objects and their attributes are found in the app, so a new one is tested without a
change here. REQUESTS and LEGACY_REQUESTS hold valid bodies, which the app cannot tell, and the tables of exemptions what is not sent and why.
"""

import asyncio
import inspect
import json
import re
import time
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

import marshmallow as ma
import pytest
from aiohttp import FormData

from app.api.rest_api import RestApi
from app.api.v2 import make_app
from app.api.v2.handlers import changes_api
from app.api.v2.managers import changes_api_manager
from app.objects.c_ability import Ability
from app.objects.c_adversary import Adversary
from app.objects.c_agent import Agent
from app.objects.c_operation import Operation
from app.objects.c_source import Adjustment
from app.objects.secondclass.c_executor import Executor
from app.objects.secondclass.c_fact import Fact
from app.objects.secondclass.c_goal import Goal
from app.utility.base_object import BaseObject, ChangeClock
from app.utility.base_world import BaseWorld
from tests.api.v2.changes_page import NAME, Page, until

RUN = Operation.run  # the fixtures replace it
LOOKS = [(module, module.LOOK_SECONDS) for module in (changes_api, changes_api_manager)]  # and this too
TEAM = 'red'  # the operation, its agent and its link have this name too
EXECUTOR = dict(name='sh', platform='linux', command='id')
ABILITY = dict(name='new', tactic='discovery', technique_id='T1', technique_name='new', executors=[EXECUTOR])
ADVERSARY = dict(name='new', description='new', atomic_ordering=[NAME])
FACT = dict(trait='new', value='new')
OBJECTIVE = dict(name='new', description='new', goals=[dict(target='new', value='new')])
SOURCE = dict(id=NAME, name='new', facts=[FACT])
OPERATION = dict(name='new', planner=dict(id=NAME), adversary=dict(adversary_id=NAME), source=dict(id=NAME), group=TEAM)
SCHEDULE = dict(schedule='1 1 1 1 *', task=OPERATION)
FILES = {'POST /abilities/upload': '- {id: new, name: new, tactic: discovery, platforms: {linux: {sh: {command: id}}}}'}
REQUESTS = {
    **FILES,
    'POST /abilities': ABILITY,
    'PATCH /abilities/{ability_id}': dict(name='new'),
    'PUT /abilities/{ability_id}': ABILITY,
    'DELETE /abilities/{ability_id}': None,
    'POST /adversaries': ADVERSARY,
    'PATCH /adversaries/{adversary_id}': dict(name='new'),
    'PUT /adversaries/{adversary_id}': ADVERSARY,
    'DELETE /adversaries/{adversary_id}': None,
    'POST /agents': dict(paw='new', group=TEAM, platform='linux', executors=['sh']),
    'POST /agents/kill/{paw}': None,
    'PATCH /agents/{paw}': dict(group='new'),
    'PUT /agents/{paw}': dict(sleep_min=1, sleep_max=1),
    'DELETE /agents/{paw}': None,
    'PATCH /config/agents': dict(untrusted_timer=1),
    'PATCH /config/main': dict(prop='ability_refresh', value='1'),
    'POST /facts': FACT,
    'PATCH /facts': dict(criteria=dict(trait=NAME), updates=dict(value='new')),
    'DELETE /facts': dict(trait=NAME),
    'POST /objectives': OBJECTIVE,
    'PATCH /objectives/{id}': dict(name='new'),
    'PUT /objectives/{id}': OBJECTIVE,
    'POST /operations': OPERATION,
    'PATCH /operations/{id}': dict(state='paused'),
    'DELETE /operations/{id}': None,
    'PATCH /operations/{id}/links/{link_id}': dict(status=-2),
    'PUT /operations/{id}/links/{link_id}/detection': dict(state='detected'),
    'POST /operations/{id}/potential-links': dict(paw=TEAM, executor=EXECUTOR),
    'PATCH /planners/{planner_id}': dict(description='new'),
    'POST /relationships': dict(source=FACT, edge='new'),
    'PATCH /relationships': dict(criteria=dict(edge=NAME), updates=dict(edge='new')),
    'DELETE /relationships': dict(edge=NAME),
    'POST /schedules': SCHEDULE,
    'PATCH /schedules/{id}': dict(schedule='1 1 1 1 *'),
    'PUT /schedules/{id}': SCHEDULE,
    'DELETE /schedules/{id}': None,
    'POST /sources': dict(SOURCE, id='new'),
    'PATCH /sources/{id}': dict(name='new'),
    'PUT /sources/{id}': SOURCE,
    'DELETE /sources/{id}': None,
}
EXEMPT = {
    'POST /agents/{paw}/links': 'gives a command to an agent without an operation, which no answer about changes shows',
    'PATCH /agents/{paw}/links/{link_id}': 'changes a command that an agent got without an operation, which no answer about changes shows',
    'POST /changes': 'is what is tested here',
    'POST /operations/{id}/event-logs': 'only reads',
    'POST /operations/{id}/report': 'only reads',
    'POST /payloads': 'an operation or an agent shows no payload file',
    'DELETE /payloads/{name}': 'an operation or an agent shows no payload file',
    'PATCH /plugins/{name}': 'an operation or an agent shows no plugin',
    'POST /plugins/{name}/reload': 'an operation or an agent shows no plugin',
}
LEGACY_REQUESTS = {
    'DELETE agents': dict(paw=TEAM),
    'DELETE operations': dict(id=TEAM),
    'DELETE abilities': dict(ability_id=NAME),
    'DELETE adversaries': dict(adversary_id=NAME),
    'PUT adversaries': dict(id=NAME, name='new', description='new', atomic_ordering=[dict(id=NAME)]),
    'PUT abilities': dict(id=NAME, name='new', tactic='discovery', technique=dict(attack_id='T1', name='new'),
                          platforms=dict(linux=dict(sh=dict(command='id')))),
    'PUT sources': SOURCE,
    'PUT objectives': dict(OBJECTIVE, id=NAME),
    'PUT planners': dict(name=NAME, stopping_conditions=[FACT]),
    'PUT agents': dict(paw=TEAM, group='new'),
    'PUT chain': dict(link_id=TEAM, status=-2),
    'PUT operations': dict(name='new', planner=NAME, source=NAME, group=TEAM),
    'PUT schedule': dict(schedule=dict(hour=1, minute=1), operation=dict(name='new', planner=NAME, source=NAME)),
    'PUT link': dict(id='potential-' + TEAM, paw=TEAM, command='aWQ=', ability=dict(ability_id=NAME), executor=EXECUTOR),
    'PUT manual_command': dict(operation=TEAM, agent=TEAM, executor='sh', command='id'),
    'POST operation': dict(op_id=TEAM, state='paused'),
}
LEGACY_EXEMPT = {
    'POST agent_configuration': 'only reads',
    'POST contact': 'only reads',
    'POST exfil_files': 'only reads',
    'POST link': 'only reads',
    'POST operation_report': 'only reads',
    'POST result': 'only reads',
    'POST task': 'gives a command to an agent without an operation, which no answer about changes shows',
}
LISTS_BY_HAND = {
    'Planner.stopping_conditions': 'a person writes a few into a file',
    'Planner.ignore_enforcement_modules': 'a person writes a few into a file',
    'Objective.goals': 'a person writes a few. The test makes the facts that meet them many',
}
BELOW = ('/steps', '/hosts', '/links', '/links/{link_id}', '/links/{link_id}/result')  # what else a page shows of an operation


def changing_routes():
    return {'%s %s' % (route.method, route.resource.canonical) for route in make_app(mock.MagicMock()).router.routes()
            if route.method not in ('GET', 'HEAD')}


def legacy_requests():
    """What the legacy API can do, from the table in its code."""
    groups = re.findall(r'(DELETE|PUT|POST)=dict\((.*?)\n {16}\)', Path(inspect.getfile(RestApi)).read_text(), flags=re.DOTALL)
    return {'%s %s' % (method, name) for method, table in groups for name in re.findall(r'(\w+)=lambda d', table)}


def path_of(route):
    """The path with the id of a team for what belongs to one, else the name of everything."""
    kind = route.split('/')[1]
    return '/api/v2' + re.sub('{.*?}', TEAM if kind in ('operations', 'agents') else NAME, route.split()[1])


async def send(server, request_line):
    method, target = request_line.split()
    if request_line in FILES:
        form = FormData()
        form.add_field('file', FILES[request_line], filename='new.yml')
        return await server.request(method, path_of(request_line), data=form)
    if request_line in REQUESTS:
        return await server.request(method, path_of(request_line), json=REQUESTS[request_line])
    return await server.request(method, '/api/rest', json=dict(LEGACY_REQUESTS[request_line], index=target))


async def read_below(server):
    return {path: await server.request('GET', path_of('GET /operations/{id}' + path)) for path in BELOW}


def later(**time):
    """For the status of an agent it is later."""
    return mock.patch('app.objects.c_agent.datetime', mock.Mock(wraps=datetime, now=lambda zone: datetime.now(zone) + timedelta(**time)))


async def is_told(page):
    """Whether the page gets an answer long before the server would send one without a change."""
    try:
        async with asyncio.timeout(10):
            await page.follow()
    except TimeoutError:
        return False
    return True


async def make_page(server, operation=TEAM):
    page = Page(server, TEAM, operation=operation)
    await page.load()
    return page


def add_links(server, count, start=0):
    operation = server.get('operations', TEAM)
    for number in range(start, start + count):
        operation.add_link(server.make_link('link-%d' % number, TEAM))
    return operation


@pytest.fixture(autouse=True)
def use_minutes_that_stand_still(minutes_stand_still):
    """The minutes are part of what an operation shows."""


@pytest.fixture
def patient_server(start_server):
    """A server that sends an answer without a change only after a minute."""
    async def _start():
        server = await start_server(live_updates_wait_seconds=60)
        await server.store_objects()
        return server
    return _start


class TestEveryChange:

    def test_tables_match_the_app(self):
        assert set(REQUESTS) | set(EXEMPT) == changing_routes()
        assert set(REQUESTS).isdisjoint(EXEMPT)
        assert set(LEGACY_REQUESTS) | set(LEGACY_EXEMPT) == legacy_requests()
        assert len(REQUESTS) >= 39 and len(LEGACY_REQUESTS) >= 16

    async def test_requests(self, patient_server):
        """Each request in a server of its own. What it changes on a page of the operation or in the lists is announced. An operation has
        its own copies of its profile, planner and fact source: a request that changes a stored one changes nothing on these pages."""
        changing, wrong = set(), []
        for request_line in (*REQUESTS, *LEGACY_REQUESTS):
            server = await patient_server()
            pages, below = [await make_page(server), await make_page(server, operation=None)], await read_below(server)
            status, answer = await send(server, request_line)
            assert status < 300, (request_line, answer)
            for page, shown in [(page, await page.read()) for page in pages]:
                is_below_old = page.operation and await read_below(server) != below
                if shown != page.shown or is_below_old:
                    changing.add(request_line)
                    if not await is_told(page) or page.shown != shown or page.loaded > 1 or is_below_old and TEAM in shown['operations'] and not page.is_below_old:
                        wrong.append((request_line, page.operation))
        assert wrong == []
        assert len(changing) >= 21, changing

    async def test_attributes(self, patient_server):
        """Each attribute of an operation, a link, an agent, a profile, a fact source and an objective, and of the objects that
        they hold, gets another value. The page also hears of it when only something shows it that the server works out from the operation, as its report."""
        server = await patient_server()
        operation = server.get('operations', TEAM)
        pages = [await make_page(server), await make_page(server, operation=None)]
        shown_attributes, shown_below, wrong = set(), set(), []
        for obj in (operation, operation.chain[0], operation.agents[0], operation.adversary, operation.source, operation.objective):
            for holder, name in list(attributes(obj)):
                where = '%s: %s.%s' % (type(obj).__name__, type(holder).__name__, name)
                for value in other_values(getattr(holder, name)):
                    old = getattr(holder, name)
                    for new in (value, old):
                        below = await read_below(server)
                        setattr(holder, name, new)
                        for page in pages:
                            shown, page.is_below_old = await read_or_none(page), False
                            is_below_old = shown and page.operation in shown['operations'] and await read_below(server) != below
                            if shown not in (None, page.shown) or is_below_old:
                                (shown_below if shown == page.shown else shown_attributes).add(where)
                                if not await is_told(page) or page.shown != shown or is_below_old and not page.is_below_old:
                                    wrong.append((where, page.operation))
                                    await page.load()
        assert wrong == []
        assert len(shown_attributes) >= 168, shown_attributes
        assert len(shown_below) >= 1, shown_below


def attributes(obj):
    """Every attribute of an object and of the objects that it holds -> (its holder, its name). Those with a value for the
    whole class count too."""
    for name in names_of(obj):
        yield obj, name
        value = getattr(obj, name)
        for part in value if isinstance(value, (list, tuple)) else (value,):
            if isinstance(part, BaseObject) and name not in obj.PARTS_APART:
                yield from ((part, below) for below in names_of(part))


def names_of(obj):
    of_class = {name for cls in type(obj).__mro__ if issubclass(cls, BaseObject) for name, value in vars(cls).items()
                if name.islower() and (value is None or isinstance(value, (bool, int, str, tuple))) and not name.startswith('__')}
    return sorted({*vars(obj), *of_class} - {'chain', '_changed_at', *obj.UNNOTED, *('_%s' % name for name in obj.UNNOTED)})


def other_values(value):
    """Another value of the same type."""
    if isinstance(value, BaseWorld.Access):
        return [access for access in BaseWorld.Access if access != value]
    if isinstance(value, bool):
        return [not value]
    if isinstance(value, (int, float)):
        return [value + 1]
    if isinstance(value, datetime):
        return [value - timedelta(days=1), value + timedelta(days=1)]
    if isinstance(value, (list, tuple)):
        return [type(value)()] if value else [['new']]
    if isinstance(value, dict):
        return [{}] if value else [dict(new='new')]
    return ['new'] if value is None or isinstance(value, str) else []


async def read_or_none(page):
    """What a page shows, or None if a value is none that the API can show."""
    try:
        return json.loads(json.dumps(await page.read()))
    except (AssertionError, TypeError, AttributeError, KeyError):
        return None


@pytest.fixture
async def start_operation(server, monkeypatch):
    """Starts an operation of three steps on one agent, which really runs -> it, and what lets an agent call and answer."""
    running = []

    async def run(*args):
        running.append(asyncio.current_task())
        await RUN(*args)

    monkeypatch.setattr(Operation, 'run', run)
    monkeypatch.setattr('app.objects.c_operation.asyncio', mock.Mock(wraps=asyncio, sleep=lambda seconds: asyncio.sleep(0.01)))
    contact_svc, group = server.services['contact_svc'], dict(group='life', platform='linux', executors=['sh'], host='host')

    async def call(paw):
        _, instructions = await contact_svc.handle_heartbeat(paw=paw, **group)
        for instruction in instructions:
            await asyncio.sleep(0.02)
            await contact_svc.handle_heartbeat(paw=paw, results=[
                dict(id=instruction.id, output=BaseWorld.encode_string('done'), status=0, exit_code=0, pid=1, stderr='')], **group)

    async def _start(**fields):
        for number in range(3):
            await server.data_svc.store(Ability(ability_id='step-%d' % number, name='step', tactic='discovery', access=BaseWorld.Access.APP, executors=[
                Executor(name='sh', platform='linux', command='echo %d' % number, cleanup=['echo undo'])]))
        await server.data_svc.store(Adversary(adversary_id='steps', name='steps', atomic_ordering=['step-%d' % n for n in range(3)]))
        await contact_svc.handle_heartbeat(paw='first', **group)
        status, answer = await server.request('POST', '/api/v2/operations', json=dict(
            OPERATION, adversary=dict(adversary_id='steps'), group='life', auto_close=True, **fields))
        assert status == 200, answer
        return server.data_svc.ram['operations'][-1], call

    yield _start
    for task in running:
        task.cancel()


class TestLife:

    async def test_an_operation_from_its_start_to_its_end(self, server, start_operation):
        """Agents call and answer, one of them comes later, and pages that were open all the time agree with the other routes
        after each call. Each step is sent when it changes, not with every other step."""
        operation, call = await start_operation()
        pages = [await make_page(server, operation.id), await make_page(server, operation=None)]
        calls = 0
        async with asyncio.timeout(60):
            while not operation.finish:
                for paw in ('first', 'second') if calls else ('first',):
                    await call(paw)
                calls += 1
                for page in pages:
                    await agrees(page)
        assert operation.state == 'finished' and {link.paw for link in operation.chain} == {'first', 'second'}
        for page in pages:
            await page.follow()
            assert page.shown == await page.read()
        assert len(pages[0].shown['host_group']) == 2
        sent = [link['id'] for answer in pages[0].answers for link in answer['links']]
        assert set(sent) == {link.id for link in operation.chain}
        assert len(sent) <= 6 * len(operation.chain)  # it is planned, collected and answered, and its facts are stored

    async def test_an_operation_that_starts_while_a_page_shows_it(self, patient_server):
        """It takes over objects that the server has had for long: an objective, a fact source and the agents of its group."""
        server = await patient_server()
        operation, group = server.get('operations', TEAM), server.get('agents', TEAM)
        operation.objective, operation.adversary.objective, operation.agents = None, NAME, []
        page = await make_page(server)
        assert not page.shown['operations'][TEAM]['progress']['goals'] and not page.shown['host_group']
        await operation._init_source()
        await operation._load_objective(server.data_svc)
        await operation.update_operation_agents(server.services)
        assert operation.objective.goals and operation.agents == [group]
        assert await is_told(page)
        assert page.shown == await page.read() and page.loaded == 1

    async def test_an_agent_that_is_silent_too_long(self, patient_server, monkeypatch):
        """Only time passes, and later the agent calls again."""
        server = await patient_server()
        page = await make_page(server)
        assert page.shown['agents'][TEAM]['status'] == 'alive'
        waiting = asyncio.create_task(is_told(page))
        await asyncio.sleep(0.1)
        assert not waiting.done()
        with later(days=1):
            assert await waiting
            assert page.shown['agents'][TEAM]['status'] == page.shown['host_group'][TEAM]['status'] == 'dead'
            assert page.shown == await page.read()
            await server.services['contact_svc'].handle_heartbeat(paw=TEAM)
            assert await is_told(page)
            assert page.shown['agents'][TEAM]['status'] == 'alive'
        with later(days=1, seconds=server.get('agents', TEAM).sleep_max + 5):
            BaseWorld.set_config('agents', 'untrusted_timer', 0)
            assert await is_told(page)
            assert page.shown['agents'][TEAM]['status'] == 'dead'

    @pytest.mark.parametrize('kind', ['agents', 'host_group'])
    async def test_an_agent_that_is_silent_and_only_in_one_list(self, patient_server, kind):
        """No operation is open that has it, or it was deleted and is still in the open one."""
        server = await patient_server()
        if kind == 'host_group':
            server.data_svc.ram['agents'].remove(server.get('agents', TEAM))
        page = await make_page(server, TEAM if kind == 'host_group' else None)
        waiting = asyncio.create_task(is_told(page))
        await asyncio.sleep(0.1)
        assert not waiting.done()
        with mock.patch('app.objects.c_agent.datetime', mock.Mock(wraps=datetime, now=lambda zone: datetime.now(zone) + timedelta(days=1))):
            assert await waiting
            assert page.shown[kind][TEAM]['status'] == 'dead' and page.shown == await page.read()


async def agrees(page):
    """The page follows until it shows what the other routes show. Other tasks may change something between two answers."""
    async with asyncio.timeout(20):
        while True:
            await page.follow()
            if page.shown == await page.read():
                return


class TestNothingIsLost:

    @pytest.mark.parametrize('moment', range(4))
    async def test_a_change_while_the_page_loads(self, patient_server, moment):
        """Before the first answer, after it, after the content is loaded, and in all these moments."""
        server = await patient_server()
        operation, page = server.get('operations', TEAM), Page(server, TEAM, operation=TEAM)

        def change(now):
            if moment in (now, 3):
                add_links(server, 1, start=now)
                operation.chain[0].status = now
                operation.name = 'moment %d' % now

        change(0)
        page.cursor = (await page.ask(since=None))['cursor']
        change(1)
        page.shown = await page.read()
        change(2)
        if moment:
            assert await is_told(page)
        assert page.shown == await page.read()
        assert page.shown['operations'][TEAM]['name'] == operation.name

    async def test_what_comes_and_goes_while_the_page_loads(self, patient_server):
        """The lists that the page has loaded still have it, and the ids are the same as before the page began."""
        server = await patient_server()
        page = Page(server, TEAM, operation=TEAM)
        page.cursor = (await page.ask(since=None))['cursor']
        gone = dict(operations=Operation(id='gone', name='gone', access=BaseWorld.Access.RED), agents=Agent(paw='gone', group='gone'))
        gone['agents'].access = BaseWorld.Access.RED
        for obj in gone.values():
            obj.store(server.data_svc.ram)
        page.shown = await page.read()
        assert all('gone' in page.shown[kind] for kind in gone)
        for kind, obj in gone.items():
            server.data_svc.ram[kind].remove(obj)
        assert await is_told(page)
        assert page.shown == await page.read()

    async def test_a_break_in_the_connection(self, patient_server):
        """The page has not got the answer, or has given up waiting, and asks with the same marker again."""
        server = await patient_server()
        page = await make_page(server)
        waiting = asyncio.create_task(page.ask())
        await asyncio.sleep(0.05)
        waiting.cancel()
        add_links(server, 2)
        lost = await page.ask()
        server.get('operations', TEAM).chain[1].status = 0
        again = await page.ask()
        assert [link['id'] for link in lost['links']] == [link['id'] for link in again['links']] == ['link-0', 'link-1']
        assert await is_told(page)
        assert page.shown == await page.read()

    @pytest.mark.parametrize('since', ['', 'x', 'a-b-c-d', '1-2--3', '%s-x--', '%s-1', '%s-99999999999999999999--', '%s-\u0661--', '%s--1--', '-'])
    async def test_a_marker_that_the_server_has_not_given(self, server, since):
        """It gets a new one and is told to load everything."""
        page = Page(server, TEAM, operation=TEAM)
        since = since.replace('%s', (await page.ask())['cursor'].split('-')[0])
        answer = await page.ask(since=since)
        assert answer['reset'] and not (answer['operations'] or answer['links'] or answer['agents'])
        assert not (await page.ask(since=answer['cursor']))['reset']

    async def test_a_restart_of_the_server(self, start_server):
        """The state is saved and restored, and meanwhile the clock of the system was set back."""
        first = await start_server(live_updates_wait_seconds=60)
        await first.store_objects()
        page = await make_page(first)
        add_links(first, 3)
        await first.data_svc.save_state()
        with mock.patch.object(ChangeClock, '_last', 0), mock.patch('app.utility.base_object.time.time_ns', lambda: 10 ** 18):
            page.server = second = await start_server(live_updates_wait_seconds=60)
            await second.data_svc.restore_state()
            assert await is_told(page)
            assert page.answers[-2]['reset']
            assert len(page.shown['links']) == 4 and page.shown == await page.read()
            await page.follow()  # the objects are newer than the marker
            for name in ('one', 'two'):
                second.get('operations', TEAM).chain[1].output = name
                assert await is_told(page)
                assert [link['id'] for link in page.answers[-1]['links']] == ['link-0']
            assert page.shown == await page.read()

    @pytest.mark.parametrize('is_saved', [True, False], ids=['stopped', 'killed'])
    async def test_a_marker_of_an_earlier_start(self, start_server, is_saved):
        """The clock has gone on as usual, so only the start tells that the marker is none of this server. After a kill the state is
        older than what the page has seen."""
        first = await start_server(live_updates_wait_seconds=60)
        await first.store_objects()
        page = await make_page(first)
        await first.data_svc.save_state()
        first.get('operations', TEAM).chain[0].output = 'after the state was saved'
        assert await is_told(page)
        if is_saved:
            await first.data_svc.save_state()
        page.server = second = await start_server(live_updates_wait_seconds=60)
        await second.data_svc.restore_state()
        assert await is_told(page)
        assert page.loaded == 2 and page.shown == await page.read()
        assert ('after' in page.shown['links'][TEAM]['output']) == is_saved

    async def test_a_clock_that_is_set_back(self, patient_server):
        server = await patient_server()
        page = await make_page(server)
        with mock.patch('app.utility.base_object.time.time_ns', lambda: 0):
            for name in ('one', 'two'):
                server.get('operations', TEAM).chain[0].output = name
                assert await is_told(page)
                assert page.shown == await page.read()

    @pytest.mark.parametrize('operation', [TEAM, None])
    async def test_objects_that_go_and_come(self, patient_server, operation):
        """A page that waits hears of it, and shows nothing of a deleted operation any more."""
        server = await patient_server()
        page = await make_page(server, operation)
        for kind in ('operations', 'agents'):
            gone = server.get(kind, TEAM)
            for change in (server.data_svc.ram[kind].remove, lambda obj: obj.store(server.data_svc.ram)):
                waiting = asyncio.create_task(is_told(page))
                await asyncio.sleep(0.05)
                change(gone)
                assert await waiting
                assert page.shown == await page.read()
            assert page.shown[kind][TEAM]
        assert page.loaded == (2 if operation else 1)  # the steps of an operation that comes back are not new

    async def test_an_open_operation_that_came_and_went_between_two_answers(self, server):
        """The ids are the same as before, and the page has to hear that it is gone."""
        page = await make_page(server, operation=None)
        page.operation = 'gone'
        answer = await page.ask()
        assert answer['ids'] == {kind: list(page.shown[kind]) for kind in ('operations', 'agents')} and 'gone' not in answer['ids']['operations']
        page.operation = TEAM
        await page.follow()
        assert 'ids' not in await page.ask()

    async def test_an_agent_that_an_operation_finds_later(self, patient_server):
        """The server knew it already. The page gets it without loading everything again."""
        server = await patient_server()
        agent = Agent(paw='late', group=TEAM, host='late', platform='linux', executors=['sh'])
        agent.access = BaseWorld.Access.RED
        await server.data_svc.store(agent)
        page = await make_page(server)
        await server.get('operations', TEAM).update_operation_agents(server.services)
        assert await is_told(page)
        assert page.loaded == 1 and 'late' in page.shown['host_group'] and page.shown == await page.read()

    async def test_more_changes_than_one_answer_holds(self, server):
        """All of them come, the new links in the order of the chain, also if there are more changes meanwhile."""
        operation, page = add_links(server, 120), await make_page(server)
        for link in operation.chain[::-1]:
            link.status = 0
        add_links(server, 130, start=200)
        for link in operation.chain[50:200]:
            link.output = 'changed again, but it is as new as before'
        seen = []
        while True:
            answer = await page.ask()
            page.cursor = answer['cursor']
            seen += [link['id'] for link in answer['links'] if link['id'] not in page.shown['links']]
            page._take_over(answer)
            assert 0 < sum(len(answer[kind]) for kind in ('links', 'agents', 'host_group')) <= changes_api_manager.MAX_OBJECTS
            assert list(page.shown['links']) == [link.id for link in operation.chain][:len(page.shown['links'])]
            if not answer['more']:
                break
            operation.chain[len(seen)].output = 'changed between two answers'
        assert seen == ['link-%d' % number for number in range(200, 330)]
        await page.follow()
        assert page.shown == await page.read()

    async def test_changes_in_the_same_moment(self, server, monkeypatch):
        monkeypatch.setattr(changes_api_manager, 'MAX_OBJECTS', 7)
        operation, page = add_links(server, 40), await make_page(server)
        moment = ChangeClock.next_moment()
        for obj in (*operation.chain, *operation.agents):
            obj.name = 'changed'
            obj.__dict__['_changed_at'] = moment
        while (answer := await page.ask())['more']:
            page.cursor = answer['cursor']
        assert {link['id'] for answer in page.answers for link in answer['links']} == {link.id for link in operation.chain}


def lists_of(operation):
    """Each list that an operation shows, by itself or in one of its parts -> (its holder, its name)."""
    for holder in (operation, *(getattr(operation, name) for name in operation._get_shown_parts())):
        for name, field in holder.schema.fields.items():
            if isinstance(field, ma.fields.List):
                yield holder, field.attribute or name


class TestOnlyWhatChanged:

    async def test_one_result_among_many_steps(self, server):
        """Nothing else comes with it, however long the lists of the operation are."""
        operation, long = add_links(server, 500), set()
        examples = dict(adjustments=Adjustment(NAME, NAME, NAME, 1), tags=NAME)
        for holder, name in lists_of(operation):
            where = '%s.%s' % (type(holder).__name__, name)
            if where not in LISTS_BY_HAND:
                setattr(holder, name, [*(getattr(holder, name) or [examples[name]])] * 2000)
                long.add(where)
        assert len(long) >= 7, long
        goal, facts = operation.objective.goals[0], [Fact(trait=NAME, value='value %s' % number, source=TEAM) for number in range(2001)]
        goal.target, goal.value, goal.operator = NAME, 'value', 'in'
        operation.objective.completed(facts[:2000])
        assert len(goal.met_by) == 2000
        page = await make_page(server)
        for part, names in dict(adversary=['atomic_ordering'], source=['facts', 'rules', 'relationships']).items():
            assert all(len(page.shown['operations'][TEAM][part][name]) == 2000 for name in names)
        operation.chain[250].set_result(0, 0)
        answer = await page.ask()
        assert [link['id'] for link in answer['links']] == [operation.chain[250].id]
        assert len(json.dumps(answer)) < 20000
        operation.source.facts[0].value = operation.adversary.name = 'new'
        for goal_facts in (facts, facts[1:]):
            operation.objective.completed(goal_facts)
            await page.follow()
            assert page.loaded == 1 and page.shown == await page.read()
            assert len(page.shown['operations'][TEAM]['progress']['goals'][0]['facts']) == len(goal_facts)
        facts[5].value = 'value corrected by hand'
        await page.follow()
        assert page.loaded == 1 and page.shown == await page.read()

    async def test_a_goal_is_checked_again_and_again(self, patient_server):
        """The server does so while the operation runs. Only another result is news."""
        server = await patient_server()
        objective, one = server.get('operations', TEAM).objective, [Fact(trait=NAME, value=NAME, source=TEAM)]
        objective.goals = [Goal(target=NAME, value=NAME, count=2)]
        page = await make_page(server)
        for facts, is_news in ((one, True), (one, False), (one * 2, True), (one * 2, False), (one, False), (None, False)):
            before = objective.last_change()
            objective.completed(facts)
            assert (objective.last_change() > before) == is_news, facts
            if is_news:
                assert await is_told(page) and page.shown == await page.read()
        assert objective.goals[0].achieved

    @pytest.mark.parametrize('happen', [None, 'restart', 'deleted and found again'])
    async def test_a_goal_has_the_facts_as_the_server_knows_them(self, start_server, happen):
        """Also what a later step adds to a fact that met the goal before, whatever has made the fact another object meanwhile."""
        server = await start_server()
        await server.store_objects()
        operation = server.get('operations', TEAM)
        operation.objective.goals = [Goal(target=NAME, value='found', count=1)]

        async def find(link):
            await link.save_fact(operation, Fact(NAME, 'found'), 1, None)
            assert await operation._is_objective_completed()

        async def read_facts():
            _, known = await server.request('GET', '/api/v2/facts/' + TEAM)
            _, shown = await server.request('GET', '/api/v2/operations/' + TEAM)
            shown = shown['progress']['goals'][0]['facts']
            return [{name: fact[name] for name in shown[0]} for fact in known['found'] if fact['value'] == 'found'], shown

        await find(operation.chain[0])
        if happen == 'restart':
            for name in ('data_svc', 'knowledge_svc'):
                await server.services[name].save_state()
            server = await start_server()
            for name in ('data_svc', 'knowledge_svc'):
                await server.services[name].restore_state()
            operation = server.get('operations', TEAM)
        elif happen:
            await server.services['knowledge_svc'].delete_fact(dict(trait=NAME, value='found'))
            await find(server.make_link('again', TEAM))
        later = server.make_link('later', TEAM)
        later.paw, later.facts = 'other', []
        await find(later)
        known, shown = await read_facts()
        assert shown == known and 'later' in shown[0]['links'] and shown[0]['collected_by'][-1] == 'other'
        before = operation.objective.last_change()
        assert await operation._is_objective_completed() and operation.objective.last_change() == before

    async def test_the_shipped_numbers_keep_the_promise(self, server, monkeypatch):
        """A change is told within about a second, and no answer keeps the server busy for long, however much has changed."""
        for module, seconds in LOOKS:
            monkeypatch.setattr(module, 'LOOK_SECONDS', seconds)
        operation, page = add_links(server, 1000), await make_page(server)
        waiting = asyncio.create_task(page.ask())
        await asyncio.sleep(0.1)
        operation.chain[1].output = 'new'
        started = time.monotonic()
        assert len((await waiting)['links']) == 1
        assert time.monotonic() - started < 0.9
        for link in operation.chain:
            link.output = 'newer'
        page.answers = []
        await page.follow()
        assert page.shown == await page.read()
        assert max(len(json.dumps(answer)) for answer in page.answers) < 300000 < len(json.dumps(page.shown['links']))

    async def test_a_new_reason_why_a_step_has_no_command(self, patient_server):
        """Only the report of the operation shows it, so the page has to hear that it is another one now."""
        server = await patient_server()
        operation = server.get('operations', TEAM)
        operation.chain = []
        page = await make_page(server)
        for text in ('one', 'two'):
            page.is_below_old = False
            operation.note_step(None, NAME, TEAM, 'value_missing', text)
            assert text in json.dumps((await read_below(server))['/steps'])
            assert await is_told(page)
            assert page.is_below_old and page.shown == await page.read()

    async def test_facts_that_many_steps_have_used(self, server):
        """A result changes the score of the facts that its step has used. That is no news about the other steps."""
        operation = add_links(server, 50)
        fact, = (await server.services['knowledge_svc'].get_facts({}))[:1]
        for link in operation.chain:
            link.used = [fact]
        page = await make_page(server)
        fact.score += 1
        operation.chain[3].set_result(0, 0)
        assert [link['id'] for link in (await page.ask())['links']] == [operation.chain[3].id]
        page.cursor = page.answers[-1]['cursor']
        fact.value = 'corrected by hand'
        assert len((await page.ask())['links']) == len(operation.chain)

    @pytest.mark.parametrize('state', ['running', 'paused', 'finished'])
    async def test_nothing_at_rest(self, server, state):
        """Without a change the page gets one small answer, after the time in the settings."""
        operation = add_links(server, 500)
        operation.state = state
        page = await make_page(server)
        await page.follow()
        started = time.monotonic()
        answer = await page.ask()
        assert time.monotonic() - started >= 0.9
        assert [operation['id'] for operation in answer['operations']] == [TEAM]
        assert not (answer['links'] or answer['agents'] or answer['host_group'] or 'ids' in answer)
        assert len(json.dumps(answer)) < 5000

    @pytest.mark.parametrize('fields', [{}, dict(state='paused'), dict(autonomous=0)], ids=str)
    async def test_nothing_while_an_operation_waits(self, server, start_operation, fields):
        """For an agent that does not answer, for its user, or for the approval of a step. The server looks after it all the time."""
        operation, _ = await start_operation(**fields)
        await until(lambda: operation.chain or operation.state == 'paused')
        page = await make_page(server, operation.id)
        await page.follow()
        started = time.monotonic()
        answer = await page.ask()
        assert time.monotonic() - started >= 0.9
        assert not (answer['links'] or answer['agents'] or answer['host_group'] or 'ids' in answer)

    async def test_many_changes_in_a_row_make_few_answers(self, server, monkeypatch):
        """A caller that comes back at once waits for the next look."""
        for module in ('handlers.changes_api', 'managers.changes_api_manager'):
            monkeypatch.setattr('app.api.v2.%s.LOOK_SECONDS' % module, 0.2)
        operation, page = add_links(server, 100), await make_page(server)

        async def work():
            for link in operation.chain * 100:
                link.output = str(time.monotonic())
                await asyncio.sleep(0.01)

        working, count = asyncio.create_task(work()), len(page.answers)
        end = time.monotonic() + 1
        while time.monotonic() < end:
            await page.follow()
        working.cancel()
        assert len(page.answers) - count <= 6  # one for each look in this second, and one that was on its way
        await page.follow()
        assert page.shown == await page.read()
