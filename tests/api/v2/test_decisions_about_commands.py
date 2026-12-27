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
"""What a user decides about a command of an operation, or about the operation itself: it is recorded who did it, each status and
each state can be chosen, and no choice leaves an operation waiting for ever. The routes that take a status come from the app."""

import asyncio
from datetime import datetime, timezone
from http import HTTPStatus
from unittest.mock import AsyncMock

import pytest

from app.objects.c_operation import Operation
from app.objects.secondclass.c_link import Link, LinkSchema
from tests.api.v2.changes_page import KEYS

STATES = Link.states.fget(None)
RUN = Operation.run  # the server of the tests has a stand-in for it
LINK, ADD, AT_AGENT = '/operations/{id}/links/{link_id}', '/operations/{id}/potential-links', '/agents/{paw}/links/{link_id}'
# Each route that takes the status of a command, and what it does with it
TAKE_A_STATUS = {
    ('PATCH', LINK): 'sets it',
    ('POST', ADD): 'leaves it out: the operation decides whether a new command waits for the approval of a user',
    ('PATCH', AT_AGENT): 'sets it, also when an operation has the same command',
}
WAYS = [path for method, path in TAKE_A_STATUS if method == 'PATCH']
# The statuses with which a command still waits for its agent or for a user. With any other one, nobody may ever report on it.
STILL_OPEN = {'EXECUTE', 'PAUSE'}
REFUSED = [HTTPStatus.FORBIDDEN, HTTPStatus.NOT_FOUND]


async def ask(server, method, path, team='red', of='red', **body):
    """Ask a route about the operation of a team."""
    path = path.format(id=of, paw=of, link_id=body.pop('link_id', of))
    return await server.request(method, '/api/v2' + path, team, **(dict(json=body) if body else {}))


async def add_command(server, team='red', of='red', **values):
    return await ask(server, 'POST', ADD, team, of, paw=of, executor=dict(name='sh', platform='linux', command='whoami'), **values)


async def set_status(server, way, link, status, team='red'):
    """Ask for a status of a command of an operation. For the way below the agent, the agent has the same command itself."""
    if way == AT_AGENT:
        server.get('agents', team).links.append(link)
    return await ask(server, 'PATCH', way, team, team, link_id=link.id, status=status)


def test_every_route_that_takes_a_status_is_in_the_table(server):
    v2, = [resource.get_info()['app'] for resource in server.client.app.router.resources() if resource.canonical == '/api/v2']
    found = {(route.method, route.resource.canonical.removeprefix('/api/v2')) for route in v2.router.routes()
             for schema in getattr(route.handler, '__schemas__', [])
             if schema['location'] == 'json' and isinstance(schema['schema'], LinkSchema) and 'status' in schema['schema'].load_fields}
    assert found == set(TAKE_A_STATUS)


@pytest.mark.parametrize('team', KEYS)
@pytest.mark.parametrize('way', WAYS)
@pytest.mark.parametrize('status, state', [('EXECUTE', 'approved'), ('DISCARD', 'discarded')])
async def test_who_decided_is_recorded(server, team, way, status, state):
    link, = server.get('operations', team).chain
    link.status = STATES['PAUSE']
    answer = await set_status(server, way, link, STATES[status], team)
    assert (answer[0], link.status) == (HTTPStatus.OK, STATES[status])
    given = {key: value for key, value in link.decision.items() if key != 'set_at'}
    assert given == dict(state=state, set_by=team, set_by_type='api_key')


@pytest.mark.parametrize('team, other', [(team, other) for team in KEYS for other in KEYS if team != other])
async def test_only_the_team_of_the_operation_decides(server, team, other):
    """A command is added to it and decided about by its own team only."""
    for of, expected in ((other, REFUSED), (team, [HTTPStatus.OK])):
        operation = server.get('operations', of)
        before = [link.display for link in operation.chain]
        assert (await add_command(server, team, of))[0] in expected
        assert (await ask(server, 'PATCH', LINK, team, of, status=STATES['DISCARD']))[0] in expected
        assert (await ask(server, 'PATCH', '/operations/{id}', team, of, state='paused'))[0] in expected
        changed = expected != REFUSED
        assert ([link.display for link in operation.chain] != before, len(operation.chain), operation.state) == (
            changed, 1 + changed, 'paused' if changed else 'running')


@pytest.mark.parametrize('team, other', [(team, other) for team in KEYS for other in KEYS if team != other])
async def test_an_operation_has_commands_for_its_own_agents_only(server, team, other):
    """None is offered or added for an agent of the other team, or for one that is not there: an agent that comes later may have that id."""
    operation = server.get('operations', team)
    count, body = len(operation.chain), dict(executor=dict(name='sh', platform='linux', command='whoami'))
    for paw, expected in ((other, HTTPStatus.NOT_FOUND), ('unknown', HTTPStatus.NOT_FOUND), (team, HTTPStatus.OK)):
        assert (await ask(server, 'GET', ADD + '/' + paw, team, team))[0] == expected
        assert (await ask(server, 'POST', ADD, team, team, paw=paw, **body))[0] == expected
        assert len(operation.chain) == count + (expected == HTTPStatus.OK)


@pytest.mark.parametrize('added, way', [(False, LINK), (True, LINK), (False, AT_AGENT)], ids=['step', 'added command', 'step, asked below its agent'])
@pytest.mark.parametrize('status', STATES)
@pytest.mark.parametrize('collected', [False, True], ids=['queued', 'running'])
async def test_operation_goes_on_after_any_status_that_a_user_sets(server, monkeypatch, added, way, status, collected):
    """The agent never answers. So all that the operation learns about its step, and then about the clean-up of the step, is the
    status that somebody sets. The same holds for a command that a user adds, while the others succeed."""
    operation, sleep, sent = server.get('operations', 'red'), asyncio.sleep, {}
    executor = next(server.data_svc.ram['abilities'][0].executors)
    executor.cleanup.append('clean up')
    executor.timeout = 24 * 60 * 60  # seconds: longer than the test takes, because the operation stops waiting after it
    operation.chain.clear()
    for name in ('_save_new_source', 'write_event_logs_to_disk'):
        monkeypatch.setattr(Operation, name, AsyncMock())
    monkeypatch.setattr(server.services['app_svc'], 'save_state', AsyncMock())
    monkeypatch.setattr(asyncio, 'sleep', lambda delay, *args: sleep(min(delay, 0.001), *args))
    run = asyncio.ensure_future(RUN(operation, server.services))
    for _ in range(150):
        for link in [link for link in operation.chain if link.id not in sent]:
            wanted = {link.id: 'SUCCESS' if added else status}
            if added and not sent:  # once, while the operation waits for its step
                answer = await add_command(server)
                assert answer[0] == HTTPStatus.OK, answer
                wanted[answer[1]['id']] = status
            for link_id, name in reversed(wanted.items()):
                sent[link_id] = link = next(link for link in operation.chain if link.id == link_id)
                link.collect = datetime.now(timezone.utc) if collected else None
                answer = await set_status(server, way, link, STATES[name])
                assert (answer[0], link.status) == (HTTPStatus.OK, STATES[name]), answer
        await sleep(0.01)
    ended = run.done()
    run.cancel()

    assert len(sent) >= 1 + added
    # A command that a user added and has not approved yet is no reason to keep an operation open whose own steps have ended. One that
    # its agent has got already is.
    assert ended == (added and status == 'PAUSE' and not collected or all(link.status not in [STATES[name] for name in STILL_OPEN] for link in sent.values()))
    for report in ('report', 'event-logs'):
        assert (await server.request('POST', '/api/v2/operations/red/' + report, json={}))[0] == HTTPStatus.OK
    shown = (await ask(server, 'GET', '/operations/{id}'))[1]
    assert {link['id']: link['status'] for link in shown['chain']} == {link.id: link.status for link in sent.values()}


@pytest.mark.parametrize('way', WAYS)
@pytest.mark.parametrize('status', ['approved', '-2', 7, 0.0, True, [0], {}, None], ids=repr)
async def test_status_that_no_link_has_is_refused(server, way, status):
    """A new command does not get the status of the request at all."""
    operation = server.get('operations', 'red')
    before = [link.display for link in operation.chain]
    answer = await set_status(server, way, operation.chain[0], status)
    assert answer[0] in (HTTPStatus.BAD_REQUEST, HTTPStatus.UNPROCESSABLE_ENTITY), answer
    assert [link.display for link in operation.chain] == before
    answer = await add_command(server, status=status)
    assert answer[0] in (HTTPStatus.OK, HTTPStatus.UNPROCESSABLE_ENTITY), answer
    assert [link.status for link in operation.chain[1:]] == ([STATES['EXECUTE']] if answer[0] == HTTPStatus.OK else [])


@pytest.mark.parametrize('before, state, status', [
    *(('running', state, HTTPStatus.OK) for state in Operation.get_states()),
    *(('running', state, HTTPStatus.BAD_REQUEST) for state in ('Paused', '')),
    *(('running', state, HTTPStatus.UNPROCESSABLE_ENTITY) for state in (0, True, ['paused'], {})),
    *((ended, 'running', HTTPStatus.BAD_REQUEST) for ended in Operation.get_finished_states()),
])
async def test_state_of_an_operation(server, before, state, status):
    """An operation gets only a state that there is, and an ended one stays as it is, with all else that the request names."""
    operation = server.get('operations', 'red')
    operation.state, autonomous = before, operation.autonomous
    answer = await ask(server, 'PATCH', '/operations/{id}', state=state, autonomous=int(not autonomous))
    assert answer[0] == status, answer
    assert (operation.state, operation.autonomous) == ((state, int(not autonomous)) if status == HTTPStatus.OK else (before, autonomous))
