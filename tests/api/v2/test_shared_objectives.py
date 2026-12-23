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

"""An objective that is shared by all teams has no limits, whichever way it comes into the store, and the name of a goal has
one line. The routes that take limits and goals come from the schemas of the v2 API."""

import copy
import itertools
import pathlib
import pickle

import marshmallow as ma
import pytest
import yaml

from app.objects.c_adversary import Adversary, DEFAULT_OBJECTIVE_ID
from app.objects.c_objective import LimitsSchema, Objective, ObjectiveSchema
from app.objects.c_operation import Operation, OperationSchema
from app.objects.c_planner import Planner
from app.objects.c_plugin import Plugin
from app.objects.c_schedule import Schedule
from app.objects.c_source import Source
from app.objects.secondclass.c_goal import Goal, GoalSchema
from app.service.auth_svc import HEADER_API_KEY
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld

KEYS = {BaseWorld.Access.RED: {HEADER_API_KEY: 'ADMIN123'}, BaseWorld.Access.BLUE: {HEADER_API_KEY: 'BLUEADMIN123'}}
SHARED = 'is shared by all teams and cannot have limits'
OLD_ADDRESS = ('PUT', '/api/rest')
LIMITS = dict(max_steps=1)
BAD_NAMES = ['a\nb', 'a\r', '\u2028a', 'a\u2029b', '\x00', 'a\tb', '\x1b[0m', 'a\x7f', '\x85']


def holds(schema, kind, seen=()):
    """True if a body of this schema can hold what the schema class `kind` describes."""
    for field in schema.load_fields.values():
        while isinstance(field, ma.fields.List):
            field = field.inner
        inner = getattr(field, 'schema', None)
        if isinstance(inner, kind) or inner and type(inner) not in seen and holds(inner, kind, (*seen, type(inner))):
            return True
    return False


def routes_that_take(client, kind):
    """The v2 routes whose own object takes it, and the old address. Operations and schedules drop an objective that is sent."""
    found = {(route.method, route.resource.canonical) for route in client.app.router.routes()
             for entry in getattr(route.handler, '__schemas__', [])
             if entry['location'] == 'json' and isinstance(entry['schema'], ObjectiveSchema) and holds(entry['schema'], kind)}
    assert len(found) >= 3
    return [*sorted(found), OLD_ADDRESS]


def routes_that_change_an_operation(client):
    """The v2 routes that take a part of an operation, or of a schedule with an operation in it, that is there already."""
    found = {(route.method, route.resource.canonical): entry['schema'] for route in client.app.router.routes()
             for entry in getattr(route.handler, '__schemas__', []) if entry['location'] == 'json' and '{id}' in route.resource.canonical and
             (isinstance(entry['schema'], OperationSchema) or holds(entry['schema'], OperationSchema))}
    assert len(found) >= 3
    return sorted(found.items(), key=lambda item: item[0])


async def send(client, team, route, objective_id, **data):
    method, path = route
    body = dict(data, name='sent') if '{id}' in path else dict(data, name='sent', id=objective_id)
    if route == OLD_ADDRESS:
        body['index'] = 'objectives'
    async with client.request(method, path.replace('{id}', objective_id), headers=KEYS[team], json=body) as resp:
        return resp.status, await resp.text()


@pytest.fixture
def data_svc(api_v2_client, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    pathlib.Path('data/objectives').mkdir(parents=True)
    data_svc = BaseService.get_service('data_svc')
    monkeypatch.setattr(data_svc, '_owners', None)
    data_svc.ram['objectives'].clear()
    return data_svc


def stored(data_svc, objective_id=DEFAULT_OBJECTIVE_ID):
    return next(o for o in data_svc.ram['objectives'] if o.id == objective_id)


def file_with(**content):
    path = pathlib.Path('data/objectives/%s.yml' % content['id'])
    path.write_text(yaml.safe_dump(content))
    return path


async def from_a_plugin(data_svc, objective):
    await data_svc.store(objective)


async def from_the_saved_state(data_svc, objective):
    data_svc.ram['objectives'].append(objective)
    await data_svc.save_state()
    data_svc.ram.update({kind: [] for kind in data_svc.ram})
    await data_svc.restore_state()


async def from_a_file(data_svc, objective):
    file_with(id=objective.id, name=objective.name, limits=objective.limits)
    await data_svc._load_objectives(Plugin(data_dir='data', access=objective.access))


async def from_a_file_over_a_stored_one(data_svc, objective):
    earlier = Objective(id=objective.id, name='earlier')
    earlier.access = objective.access
    await data_svc.store(earlier)
    await from_a_file(data_svc, objective)


async def from_a_plugin_that_is_turned_on(data_svc, objective):
    file_with(id=objective.id, name=objective.name, limits=objective.limits)
    await data_svc.load_plugin_data(Plugin(name='test', data_dir='data', access=objective.access))


class TestNoLimitsForAllTeams:
    @pytest.mark.parametrize('has_file', [True, False])
    async def test_every_address_and_team(self, api_v2_client, data_svc, has_file):
        await data_svc._verify_default_objective_exists()
        await data_svc.store(Objective(id='other', name='other', goals=[Goal()]))
        for route, team, objective_id in itertools.product(routes_that_take(api_v2_client, LimitsSchema), KEYS, (DEFAULT_OBJECTIVE_ID, 'other')):
            path = file_with(id=objective_id, name='kept') if has_file else pathlib.Path('data/objectives/%s.yml' % objective_id)
            before = path.exists() and path.read_text(), stored(data_svc, objective_id).display
            status, text = await send(api_v2_client, team, route, objective_id, limits=LIMITS)
            assert status == 400, (route, team, text)
            assert SHARED in text or route[0] == 'POST'  # which only makes new ones
            assert (path.exists() and path.read_text(), stored(data_svc, objective_id).display) == before
            path.unlink(missing_ok=True)

    async def test_what_a_team_can_still_do(self, api_v2_client, data_svc):
        await data_svc._verify_default_objective_exists()
        for route, team in itertools.product(routes_that_take(api_v2_client, LimitsSchema), KEYS):
            if route[0] != 'POST':
                status, text = await send(api_v2_client, team, route, DEFAULT_OBJECTIVE_ID, limits={}, description=team.name)
                assert (status, stored(data_svc).description, stored(data_svc).limits) == (200, team.name, {}), text
            own = '-'.join((team.name, *route)).replace('/', '-').replace('{id}', 'id')
            if route[0] == 'PATCH':
                await send(api_v2_client, team, OLD_ADDRESS, own)
            status, text = await send(api_v2_client, team, route, own, limits=LIMITS)
            assert (status, stored(data_svc, own).limits, stored(data_svc, own).access) == (200, LIMITS, team), text

    @pytest.mark.parametrize('team', KEYS)
    async def test_operation_with_the_stored_objective(self, api_v2_client, data_svc, team):
        """An operation can have the stored objective itself, as the gameboard plugin does. What is sent with the operation
        changes only its own objective."""
        await data_svc._verify_default_objective_exists()
        before, with_limits = stored(data_svc).display, set()
        sent = dict(objective=dict(id='sent', name='sent', description='sent', goals=[dict(target='sent')], limits=LIMITS))
        for (method, path), schema in routes_that_change_an_operation(api_v2_client):
            operation = Operation(id='running', name='running', group='red', adversary=Adversary(name='test'), access=team,
                                  source=Source(name='test'), planner=Planner(name='test', module='test', description='test'))
            operation.objective = stored(data_svc)
            schedule = Schedule(id='running', schedule='0 3 * * *', task=operation)
            schedule.access = team
            data_svc.ram.update(operations=[operation], schedules=[schedule])
            body = {**sent, **{name: sent for name, field in schema.fields.items() if isinstance(getattr(field, 'schema', None), OperationSchema)}}
            async with api_v2_client.request(method, path.replace('{id}', 'running'), headers=KEYS[team], json=body) as resp:
                status, text = resp.status, await resp.text()
            assert status in (200, 400, 422), (method, path, text)
            assert stored(data_svc).display == before, (method, path)
            if operation.objective.limits == LIMITS:
                assert status == 200, text
                with_limits.add((method, path))
            assert await Operation(name='next', adversary=Adversary(name='test')).get_start_error(data_svc) == ''
        assert ('PATCH', '/api/v2/operations/{id}') in with_limits

    @pytest.mark.parametrize('way', [from_a_plugin, from_the_saved_state, from_a_file, from_a_file_over_a_stored_one,
                                     from_a_plugin_that_is_turned_on])
    @pytest.mark.parametrize('access', [BaseWorld.Access.APP, BaseWorld.Access.RED])
    async def test_stored_one_loads_and_starts_no_operation(self, api_v2_client, data_svc, caplog, way, access):
        objective = Objective(id=DEFAULT_OBJECTIVE_ID, name='default', goals=[Goal()], limits=LIMITS)
        objective.access = access
        await way(data_svc, objective)
        operation = Operation(name='test', adversary=Adversary(name='test'))
        copied = Operation(name='copied', adversary=Adversary(name='test'))
        copied.objective = copy.deepcopy(stored(data_svc))  # as the response plugin does
        resumed = pickle.loads(pickle.dumps(copied))
        errors = [await op.get_start_error(data_svc) for op in (operation, copied, resumed)]
        if access is BaseWorld.Access.RED:
            assert errors == ['', '', ''] and stored(data_svc).limits == copied.objective.limits == LIMITS
            assert SHARED not in caplog.text
            return
        assert all(SHARED in error for error in errors) and SHARED in caplog.text
        assert SHARED in copied.limit_reached() and SHARED in resumed.limit_reached()
        for route in routes_that_take(api_v2_client, LimitsSchema):
            if route[0] in ('PATCH', 'PUT'):
                assert (await send(api_v2_client, BaseWorld.Access.BLUE, route, DEFAULT_OBJECTIVE_ID, limits=LIMITS))[0] == 400
                assert await operation.get_start_error(data_svc)
        put = next(route for route in routes_that_take(api_v2_client, LimitsSchema) if route[0] == 'PUT')
        for route in (put, OLD_ADDRESS):
            stored(data_svc).block(Objective.NO_SHARED_LIMITS)
            assert (await send(api_v2_client, BaseWorld.Access.BLUE, route, DEFAULT_OBJECTIVE_ID, limits={}))[0] == 200
            assert await operation.get_start_error(data_svc) == ''


class TestNamesOfGoals:
    async def test_every_address(self, api_v2_client, data_svc):
        await data_svc._verify_default_objective_exists()
        for route, name in itertools.product(routes_that_take(api_v2_client, GoalSchema), BAD_NAMES):
            before = [o.display for o in data_svc.ram['objectives']]
            status, text = await send(api_v2_client, BaseWorld.Access.RED, route, DEFAULT_OBJECTIVE_ID, goals=[dict(target=name)])
            assert (status, 'one line' in text) == (400 if route == OLD_ADDRESS else 422, True), (route, name, text)
            assert [o.display for o in data_svc.ram['objectives']] == before and not list(pathlib.Path('data/objectives').iterdir())
        for name in ('host.user.name', 'día 1', '名前', "it's \\ [here]"):
            for route in routes_that_take(api_v2_client, GoalSchema):
                if route[0] != 'POST':
                    status, text = await send(api_v2_client, BaseWorld.Access.RED, route, DEFAULT_OBJECTIVE_ID, goals=[dict(target=name)])
                    assert (status, stored(data_svc).goals[0].target) == (200, name), text

    async def test_stored_ones_still_load_and_can_be_changed(self, api_v2_client, data_svc):
        for number, name in enumerate(BAD_NAMES):
            file_with(id='old-%d' % number, name='old', goals=[dict(target=name, value='b', count=1)])
        await data_svc._load_objectives(Plugin(data_dir='data', access=BaseWorld.Access.RED))
        await data_svc.save_state()
        for restored in (False, True):
            if restored:
                data_svc.ram.update({kind: [] for kind in data_svc.ram})
                await data_svc.restore_state()
            assert [stored(data_svc, 'old-%d' % n).goals[0].target for n in range(len(BAD_NAMES))] == BAD_NAMES
        for number, name in enumerate(BAD_NAMES):
            status, text = await send(api_v2_client, BaseWorld.Access.RED, ('PATCH', '/api/v2/objectives/{id}'), 'old-%d' % number, limits=LIMITS)
            objective = stored(data_svc, 'old-%d' % number)
            assert (status, objective.goals[0].target, objective.limits) == (200, name, LIMITS), text
