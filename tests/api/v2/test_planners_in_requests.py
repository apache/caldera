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

"""A planner is the body of a request, or a part of one, or a part of a part. A wrong value in its place or anywhere inside it gets
the answer that a wrong value gets in any other field. The routes that take a planner, and what is inside it, are read from the
app and its schemas."""

import functools
import json
import pathlib

import marshmallow as ma
import pytest

from app.objects.c_planner import Planner, PlannerSchema
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld
from tests.wrong_kinds import KINDS, get_places

SAVED_EARLIER = ([{'a.b': 1}], [dict(trait='a', value='b'), {'wrong': 'text'}])


def _get_nested(schema, path=(), outer=()):
    """Every schema that is used in a schema: the path of its value, and the schemas from the outermost one to it."""
    chain = (*outer, schema)
    yield path, chain
    for name, field in schema.load_fields.items():
        is_list = isinstance(field, ma.fields.List)
        inner = field.inner if is_list else field
        if isinstance(inner, ma.fields.Nested) and type(inner.schema) not in map(type, chain):
            yield from _get_nested(inner.schema, (*path, field.data_key or name, *([0] if is_list or inner.many else [])), chain)


def _put(path, value):
    """A body that has only this value, at this path."""
    return functools.reduce(lambda inner, key: [inner] if key == 0 else {key: inner}, reversed(path), value)


def _get_messages(answer, path):
    """What the answer says about the value at a path."""
    messages = json.loads(answer).get('json')
    for key in path:
        messages = messages.get(str(key), {}) if isinstance(messages, dict) else {}
    return messages


class Api:
    """The v2 API with one stored planner, in a data folder of its own."""

    def __init__(self, client, cookies):
        self.client, self.cookies = client, cookies
        self.data_svc = BaseService.get_service('data_svc')

    async def seed(self):
        planner = Planner(planner_id='stored', name='old', module='app.planners.atomic', params={})
        planner.access = BaseWorld.Access.RED
        await self.data_svc.store(planner)
        folder = pathlib.Path('data/planners')
        folder.mkdir(parents=True)
        (folder / 'stored.yml').write_text(json.dumps(Planner.load_schema.dump(planner)))  # JSON is YAML too

    def get_places(self):
        """The method and path of every route that takes a planner, and the path and schema of each object that is one or is in one."""
        for route in self.client.app.router.routes():
            for schema in getattr(route.handler, '__schemas__', []):
                if schema['location'] == 'json':
                    for path, chain in _get_nested(schema['schema']):
                        if any(isinstance(outer, PlannerSchema) for outer in chain):
                            yield route.method, route.resource.canonical, path, chain[-1]

    async def send(self, method, url, body):
        for name in ('id', 'planner_id'):
            url = url.replace('{%s}' % name, 'stored')
        resp = await self.client.request(method, url, cookies=self.cookies, data=json.dumps(body), headers={'Content-Type': 'application/json'})
        return resp.status, await resp.text()

    def get_state(self):
        """What a refused request must leave alone."""
        files = {str(path): path.read_bytes() for path in sorted(pathlib.Path('data').rglob('*')) if path.is_file()}
        return files, {kind: [obj.schema.dump(obj) for obj in self.data_svc.ram[kind]] for kind in ('planners', 'operations', 'schedules')}


@pytest.fixture
async def api(api_v2_client, api_cookies, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    api = Api(api_v2_client, api_cookies)
    await api.seed()
    yield api
    for objects in api.data_svc.ram.values():
        objects.clear()


class TestPlannersInRequests:

    async def test_a_wrong_value_in_a_planner_is_refused_by_name(self, api):
        """Put each kind of value in the place of the planner, of its fields and of what is inside them."""
        found, places, faults = list(api.get_places()), 0, []
        before = api.get_state()
        for method, url, path, schema in found:
            for place in get_places(schema):
                places += 1
                body = _put(path, place.body)
                status, answer = await api.send(method, url, body)
                after = api.get_state()
                named = status == 422 and (place.name or '_schema') in _get_messages(answer, path)
                if status >= 500 or place.refused and not named:
                    faults.append('%s %s %s: %s %s' % (method, url, json.dumps(body), status, ' '.join(answer.split())[:80]))
                elif status >= 400 and after != before:
                    faults.append('%s %s %s: %s, but it changed something' % (method, url, json.dumps(body), status))
                before = after
        assert not faults, '%d of %d\n%s' % (len(faults), places, '\n'.join(faults))
        assert len(found) >= 8 and places >= 504, 'Fewer than on the day this test was written: %d, %d' % (len(found), places)

    @pytest.mark.parametrize('wrong', [value for kind, value in KINDS.items() if kind not in ('null', 'object')], ids=repr)
    async def test_a_planner_has_to_be_an_object(self, api, wrong):
        """The name of a planner is an easy mistake."""
        for method, url, path, schema in api.get_places():
            if isinstance(schema, PlannerSchema):
                status, answer = await api.send(method, url, _put(path, wrong))
                assert (status, _get_messages(answer, path)) == (422, {'_schema': ['Invalid input type.']}), (method, url)

    @pytest.mark.parametrize('conditions', SAVED_EARLIER, ids=repr)
    async def test_only_a_file_may_have_the_conditions_of_an_earlier_version(self, api, conditions):
        """In a request it is a mistake: a condition that the user did not mean, on something with this name."""
        before, named = api.get_state(), set()
        for method, url, path, schema in api.get_places():
            if isinstance(schema, PlannerSchema):
                status, answer = await api.send(method, url, _put(path, dict(stopping_conditions=conditions)))
                assert 400 <= status < 500 and api.get_state() == before, (method, url, answer)
                message = _get_messages(answer, (*path, 'stopping_conditions', len(conditions) - 1))
                if (status, message) == (422, {'trait': ['Missing data for required field.']}):
                    named.add('%s %s' % (method, url))
        # The other one, PUT /schedules/{id}, takes parts of a planner. It uses them only to find the stored one.
        assert named >= {'POST /api/v2/operations', 'POST /api/v2/schedules', 'PATCH /api/v2/planners/{planner_id}'}
