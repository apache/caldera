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

"""What a user changes through the API is the same after a restart, whatever its new name.

The kinds of objects come from the routes that change a file, their fields from the schemas. The objects are the ones that
the server makes by itself at a first start, and one ordinary object of each kind.
"""

import inspect
import json
import pathlib

import pytest
import yaml

from app.objects.c_adversary import DEFAULT_OBJECTIVE_ID
from app.objects.c_objective import Objective
from app.objects.c_operation import Operation
from app.service.rest_svc import RestService
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld

ORDINARY = dict(
    abilities=[dict(id='ordinary', name='old', tactic='discovery', technique_id='T1', technique_name='old',
                    executors=[dict(name='sh', platform='linux', command='run')])],
    adversaries=dict(id='ordinary', name='old', atomic_ordering=['ordinary']),
    objectives=dict(id='ordinary', name='old', goals=[dict(target='a', value='b', count=1)], limits=dict(max_steps=5)),
    planners=dict(id='ordinary', name='old', module='app.planners.atomic', description='old', params={}),
    sources=dict(id='ordinary', name='old'),
)
# A new value for each field that a PATCH request may contain.
NEW_VALUES = dict(
    name='new', description='new', tactic='collection', technique_id='T2', technique_name='new', privilege='Elevated',
    repeatable=True, singleton=True, delete_payload=False, buckets=['new'], tags=['new'], atomic_ordering=['ordinary', 'ordinary'],
    objective='ordinary', goals=[dict(target='new', value='new', count=2, operator='in')], limits=dict(max_steps=1, max_minutes=2),
    executors=[dict(name='psh', platform='windows', command='new')], params=dict(new='new'),
    allow_repeatable_abilities=True, ignore_enforcement_modules=['new'], rules=[dict(action='DENY', trait='new', match='.*')],
    facts=[dict(trait='new', value='new')], relationships=[dict(source=dict(trait='a', value='b'), edge='new')],
    adjustments=dict(ordinary=dict(a=[dict(value='b', offset=1)])),
    supports_steps=True,
)
NOT_CHANGED = {'id': 'known from the name of the file', 'plugin': 'known from the folder of the file',
               'module': 'the code of a planner', 'stopping_conditions': 'a planner that has them cannot be loaded'}
EVERYTHING = '785baa02-df5d-450a-ab3a-1a863f22b4b0'  # The adversary with all abilities.
SERVER_MADE = {('adversaries', EVERYTHING), ('objectives', DEFAULT_OBJECTIVE_ID)}
# Older than this test: a change of these fields is refused or not the same later. The test fails once one of them works, so
# that the entry goes away.
KNOWN_ISSUES = {
    ('planners', 'ordinary'): {'ignore_enforcement_modules'},  # Used after the next start only.
    ('objectives', DEFAULT_OBJECTIVE_ID): {'limits'},  # Not an issue: it is shared by all teams, so it takes none.
}
SET_BY_THE_SERVER = {'created', 'unique'}  # Facts and relationships get these each time they are loaded.


def _without_server_values(value):
    if isinstance(value, dict):
        return {key: _without_server_values(inner) for key, inner in value.items() if key not in SET_BY_THE_SERVER}
    return [_without_server_values(inner) for inner in value] if isinstance(value, list) else value


class TestSavedAfterRestart:

    @pytest.fixture
    def own_data(self, api_v2_client, monkeypatch, tmp_path):
        """A data folder with one ordinary object of each kind."""
        monkeypatch.chdir(tmp_path)
        for kind, content in ORDINARY.items():
            path = pathlib.Path('data', kind, 'discovery' if kind == 'abilities' else '', 'ordinary.yml')
            path.parent.mkdir(parents=True)
            path.write_text(yaml.safe_dump(content))
        monkeypatch.setattr(BaseService.get_service('data_svc'), '_owners', None)  # read again
        pathlib.Path('data/owner_store').write_text(json.dumps({'data/objectives/ordinary.yml': 'RED'}))

    @staticmethod
    def _get_routes(client):
        """Get the handler, the address and the changeable fields of each kind that has a PATCH route and a file."""
        for route in client.app.router.routes():
            if route.method == 'PATCH' and 'update_on_disk_object' in inspect.unwrap(route.handler).__code__.co_names:
                schema = next(s['schema'] for s in route.handler.__schemas__ if s['location'] == 'json')
                fields = {field.data_key or name for name, field in schema.load_fields.items()}
                yield route.handler.__self__.ram_key, (route.handler.__self__, route.resource.canonical, fields - set(NOT_CHANGED))

    @staticmethod
    async def _restart(data_svc, with_saved_state):
        """Fill the data service again, as a new start does."""
        kinds = list(data_svc.ram)
        if with_saved_state:
            await data_svc.save_state()
        data_svc.ram.update({kind: [] for kind in kinds})
        if with_saved_state:
            await data_svc.restore_state()
        await data_svc._load()

    @staticmethod
    def _show(data_svc, routes):
        """Get what a client can set of each object. The rest is made by the server."""
        return {(kind, getattr(obj, handler.id_property)): {name: _without_server_values(value) for name, value in obj.schema.dump(obj).items()
                                                            if name in obj.schema.load_fields}
                for kind, (handler, _, _) in routes.items() for obj in data_svc.ram[kind]}

    @pytest.mark.parametrize('with_saved_state', [True, False])
    async def test_change_is_the_same_after_a_restart(self, api_v2_client, api_cookies, own_data, with_saved_state):
        data_svc = BaseService.get_service('data_svc')
        routes = dict(self._get_routes(api_v2_client))
        assert set(routes) == set(ORDINARY), 'Give each kind an example in ORDINARY.'
        assert set().union(*(fields for _, _, fields in routes.values())) == set(NEW_VALUES), 'Give each field a new value.'
        await self._restart(data_svc, False)
        subjects = list(self._show(data_svc, routes))
        assert set(subjects) == SERVER_MADE | {(kind, 'ordinary') for kind in ORDINARY}
        lost = {}
        for kind, object_id in subjects:
            handler, url, fields = routes[kind]
            for field in sorted(fields):
                before = self._show(data_svc, routes)
                await api_v2_client.patch(url.replace('{%s}' % handler.id_property, object_id), cookies=api_cookies,
                                          json={field: NEW_VALUES[field]})
                changed = self._show(data_svc, routes)
                await self._restart(data_svc, with_saved_state)
                if changed == before or self._show(data_svc, routes) != changed:
                    lost.setdefault((kind, object_id), set()).add(field)
        assert lost == KNOWN_ISSUES

    async def test_default_objective_with_another_name_is_still_used(self, api_v2_client, api_cookies, own_data):
        data_svc = BaseService.get_service('data_svc')
        await self._restart(data_svc, False)
        await api_v2_client.patch('/api/v2/objectives/' + DEFAULT_OBJECTIVE_ID, cookies=api_cookies,
                                  json=dict(name='renamed'))
        await self._restart(data_svc, False)
        for objective in ({}, dict(objective='')):
            saved = await RestService().persist_adversary(dict(access=[BaseWorld.Access.RED]),
                                                          dict(id='own', name='own', description='', atomic_ordering=[], **objective))
            assert saved[0]['objective'] == DEFAULT_OBJECTIVE_ID
        operation = Operation(name='test', adversary=(await data_svc.locate('adversaries', dict(adversary_id='own')))[0])
        await operation._load_objective(data_svc)
        assert operation.objective.name == 'renamed'

    async def test_default_objective_that_cannot_be_read_stays_blocked(self, own_data):
        """An operation must not run without limits because the file with the limits is damaged."""
        data_svc = BaseService.get_service('data_svc')
        pathlib.Path('data/objectives', DEFAULT_OBJECTIVE_ID + '.yml').write_text('name: renamed\nlimits: {max_steps: ten}\n')
        await data_svc.store(Objective(id=DEFAULT_OBJECTIVE_ID, name='renamed', limits=dict(max_steps=1)))
        await data_svc._load()
        assert [o.limits for o in await data_svc.locate('objectives', dict(id=DEFAULT_OBJECTIVE_ID))] == [None]
