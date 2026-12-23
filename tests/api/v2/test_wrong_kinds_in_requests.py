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

import json
import pathlib

import pytest

from app.objects.c_ability import Ability
from app.objects.c_adversary import Adversary
from app.objects.c_agent import Agent
from app.objects.c_objective import Objective
from app.objects.c_planner import Planner
from app.objects.c_source import Source
from app.objects.secondclass.c_executor import Executor
from app.objects.secondclass.c_goal import Goal
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld
from tests.wrong_kinds import KINDS, get_places

# One stored object for each kind that a request can change.
OBJECTS = dict(
    abilities=lambda: Ability(ability_id='stored', name='old', tactic='discovery', technique_id='T1', technique_name='test',
                              executors=[Executor(name='sh', platform='linux', command='run')]),
    adversaries=lambda: Adversary(adversary_id='stored', name='old', atomic_ordering=['stored']),
    agents=lambda: Agent(paw='stored', sleep_min=1, sleep_max=2, watchdog=0, executors=['sh'], platform='linux'),
    objectives=lambda: Objective(id='stored', name='old', goals=[Goal(target='a', value='b')]),
    planners=lambda: Planner(planner_id='stored', name='old', module='app.planners.atomic', params={}),
    sources=lambda: Source(id='stored', name='old', facts=[]),
)
FILES = {'objectives', 'adversaries', 'abilities', 'planners', 'sources'}
SAVES = ('POST', 'PUT', 'PATCH')
# A known fault, older than these tests: a planner cannot be loaded with stopping conditions. The entry has to go when it can.
KNOWN_FAULTS = {('PATCH', '/api/v2/planners/{planner_id}', 'stopping_conditions', '[{"trait": "text"}]')}


class Api:
    """The v2 API with one stored object of each kind, in a data folder of its own."""

    def __init__(self, client, cookies):
        self.client, self.cookies = client, cookies
        self.data_svc = BaseService.get_service('data_svc')

    async def seed(self):
        for kind, make in OBJECTS.items():
            obj = make()
            obj.access = BaseWorld.Access.RED
            await self.data_svc.store(obj)
            if kind in FILES:
                folder = pathlib.Path('data', kind, 'discovery' if kind == 'abilities' else '')
                folder.mkdir(parents=True)
                content = json.dumps([obj.display] if kind == 'abilities' else obj.display)  # JSON is YAML too
                (folder / 'stored.yml').write_text(content)

    def get_routes(self):
        """Every route that takes an object as JSON, with its schema, read from the routes of the app."""
        for route in self.client.app.router.routes():
            for schema in getattr(route.handler, '__schemas__', []):
                if schema['location'] == 'json' and route.method in SAVES + ('DELETE',):
                    yield route.method, route.resource.canonical, schema['schema']

    async def send(self, method, path, body):
        """Send a body, also `null`, to the stored object."""
        for name in ('id', 'paw', 'ability_id', 'adversary_id', 'planner_id', 'link_id', 'name'):
            path = path.replace('{%s}' % name, 'stored')
        resp = await self.client.request(method, path, cookies=self.cookies, data=json.dumps(body),
                                         headers={'Content-Type': 'application/json'})
        return resp.status, await resp.text()

    def get_state(self):
        """Everything that a refused request must leave alone."""
        files = {str(path): path.read_bytes() for path in sorted(pathlib.Path('data').rglob('*')) if path.is_file()}
        return files, {kind: [obj.display for obj in self.data_svc.ram[kind]] for kind in self.data_svc.ram}


@pytest.fixture
async def api(api_v2_client, api_cookies, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    config = {name: dict(values) for name, values in BaseWorld._app_configuration.items()}
    api = Api(api_v2_client, api_cookies)
    await api.seed()
    yield api
    for objects in api.data_svc.ram.values():
        objects.clear()
    BaseWorld._app_configuration.clear()
    BaseWorld._app_configuration.update(config)


@pytest.fixture
async def refusal(api):
    """The status that a wrong value gets in a field that no hook looks at."""
    status, answer = await api.send('PATCH', '/api/v2/objectives/{id}', dict(name=['text']))
    assert 400 <= status < 500 and list(json.loads(answer)['json']) == ['name']
    return status


class TestWrongKindsInRequests:

    async def test_a_value_of_the_wrong_kind_gets_the_refusal_of_any_wrong_value(self, api, refusal):
        """Send a value of the wrong kind in every place of every request, and objects without the parts they need. The answer names
        the field and nothing is changed."""
        routes, places, faults, known = list(api.get_routes()), 0, [], set()
        before = api.get_state()
        for method, path, schema in routes:
            for place in get_places(schema):
                places += 1
                status, answer = await api.send(method, path, place.body)
                after = api.get_state()
                case = (method, path, place.name, json.dumps(place.body[place.name] if place.name else place.body))
                if status >= 500 and case in KNOWN_FAULTS and after == before:
                    known.add(case)
                elif status >= 500 or place.refused and (status != refusal or '"%s"' % (place.name or '_schema') not in answer):
                    faults.append('%s %s %s: %s %s' % (method, path, json.dumps(place.body), status, ' '.join(answer.split())[:80]))
                elif status >= 400 and after != before:
                    faults.append('%s %s %s: %s, but it changed something' % (method, path, json.dumps(place.body), status))
                before = after
        assert len(routes) >= 34 and places >= 3052, 'Fewer than on the day this test was written: %d, %d' % (len(routes), places)
        assert not faults, '%d of %d\n%s' % (len(faults), places, '\n'.join(faults))
        assert known == KNOWN_FAULTS

    @pytest.mark.parametrize('method', ['PUT', 'PATCH'])
    @pytest.mark.parametrize('field, value', [('facts', [dict(value='1')]), ('relationships', [dict(edge='has')]), ('rules', [{}])])
    async def test_a_refused_change_of_a_source_leaves_its_file(self, api, refusal, method, field, value):
        """The next change is taken again, and the next start finds the source as it was."""
        before = api.get_state()
        status, answer = await api.send(method, '/api/v2/sources/{id}', {'name': 'new', field: value})
        assert status == refusal and list(json.loads(answer)['json']) == [field]
        assert api.get_state() == before
        assert (await api.send(method, '/api/v2/sources/{id}', dict(name='other')))[0] == 200
        api.data_svc.ram['sources'].clear()
        await api.data_svc.load_yaml_file(Source, 'data/sources/stored.yml', BaseWorld.Access.RED)
        assert [source.name for source in api.data_svc.ram['sources']] == ['other']

    @pytest.mark.parametrize('method, path', [('POST', ''), ('PUT', '/{id}'), ('PUT', '/new'), ('PATCH', '/{id}')])
    async def test_goals_and_phases(self, api, refusal, method, path):
        """A goal has to be an object, the phases of a profile an object with a list for each phase."""
        wrong = [('objectives', 'goals', [dict(target='a', value='b'), value]) for kind, value in KINDS.items() if kind != 'object']
        wrong += [('adversaries', 'phases', value) for kind, value in KINDS.items() if kind != 'object']
        wrong += [('adversaries', 'phases', {'1': ['a'], '2': value}) for kind, value in KINDS.items() if kind != 'list']
        faults, before = [], api.get_state()
        for collection, field, value in wrong:
            status, answer = await api.send(method, '/api/v2/%s%s' % (collection, path), {'name': 'new', field: value})
            after = api.get_state()
            if status != refusal or list(json.loads(answer)['json']) != [field] or after != before:
                faults.append('%s: %s%s' % (json.dumps({field: value}), status, '' if after == before else ', and it changed something'))
            before = after
        assert not faults, '\n'.join(faults)
