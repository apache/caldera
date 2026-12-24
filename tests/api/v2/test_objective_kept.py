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

"""What an objective says is what the server keeps, shows and uses in an operation, whichever way it is saved.

The fields come from the schemas and the ways to save from the routes. A new field, limit or route is tested without a change
here, and a kind of value that no example fits stops the test.
"""

import copy
import json
import os

import marshmallow as ma
import pytest

from app.api.v2.schemas.operation_steps_schemas import OperationStepsSchema
from app.objects.c_ability import Ability
from app.objects.c_adversary import Adversary
from app.objects.c_objective import LimitsSchema, Objective, ObjectiveSchema
from app.objects.c_operation import OperationSchema
from app.objects.c_planner import Planner
from app.objects.c_plugin import Plugin
from app.objects.c_source import Source
from app.utility.base_service import BaseService

OWN = 'own-objective'
ID_NAMES = ('id', 'adversary_id', 'paw', 'name', 'operation_id', 'planner_id', 'ability_id', 'link_id')
JSON_VALUES = (None, True, 0, -1, 1.5, 'text', '', [], ['a'], {}, dict(a=1))
# Values that the server does not answer yet, by field: a goal that is not an object. Remove the entry when it refuses them.
NOT_ANSWERED = dict(goals=[['a']])


def example(field, name):
    """A value for a field, with every field below it that a client may set."""
    if isinstance(field, ma.fields.Nested):
        return {key: example(inner, key) for key, inner in field.schema.fields.items() if not inner.dump_only}
    if isinstance(field, ma.fields.List):
        return [example(field.inner, name)]
    for check in field.validators:
        if isinstance(check, ma.validate.OneOf):
            return check.choices[-2]  # Not the default, which is the first.
    for kind, value in ((ma.fields.Boolean, True), (ma.fields.Integer, 7)):
        if isinstance(field, kind):
            return value
    assert isinstance(field, ma.fields.String), 'Give example() a value for %r.' % field
    return 'own %s: café "\\n" \\' % name


def objective_with_every_field():
    return dict(example(ma.fields.Nested(ObjectiveSchema()), 'objective'), id=OWN)


def missing(shown, sent):
    """The fields of the objective that an answer shows otherwise than they were sent. The server may add fields."""
    if isinstance(sent, dict) and isinstance(shown, dict):
        return [name for key, value in sent.items() for name in (missing(shown[key], value) if key in shown else [key])]
    if isinstance(sent, list) and isinstance(shown, list) and len(sent) == len(shown):
        return [name for pair in zip(shown, sent) for name in missing(*pair)]
    return [] if shown == sent else ['%r is not %r' % (shown, sent)]


def objectives_in(answer):
    """Every place in an answer that shows the objective."""
    if isinstance(answer, dict):
        if answer.get('id') == OWN and 'goals' in answer:
            yield answer
        answer = list(answer.values())
    for entry in answer if isinstance(answer, list) else ():
        yield from objectives_in(entry)


@pytest.fixture
async def server(api_v2_client, api_cookies, tmp_path, monkeypatch):
    """The test server on an empty data folder, so that no file of this checkout is changed."""
    monkeypatch.chdir(tmp_path)
    for name in ('objectives', 'results'):
        os.makedirs(os.path.join('data', name))
    data_svc = BaseService.get_service('data_svc')
    for obj in (Ability(ability_id='known', name='known'), Objective(id='default', name='default'), Source(id='basic', name='basic'),
                Planner(planner_id='planner', name='planner', description='', module='app.planners.atomic', supports_steps=True),
                Adversary(adversary_id='profile', name='profile', objective=OWN, atomic_ordering=['known'])):
        await data_svc.store(obj)

    class Server:
        routes = [(route.method, route.resource.canonical, [entry['schema'] for entry in getattr(route.handler, '__schemas__', ())
                                                            if entry['location'] == 'json'])
                  for route in api_v2_client.app._subapps[0].router.routes()]

        def __init__(self):
            self.data_svc = data_svc
            self.saving = [(method, path) for method, path, schemas in self.routes
                           if method in ('POST', 'PATCH', 'PUT') and any(isinstance(schema, ObjectiveSchema) for schema in schemas)]

        async def ask(self, method, path, body=None, name=OWN):
            answer = await api_v2_client.request(method, path.format_map(dict.fromkeys(ID_NAMES, name)), cookies=api_cookies, json=body)
            text = await answer.text()
            return answer.status, json.loads(text) if 'json' in answer.content_type and text else text

        async def save(self, way, body):
            method, path = way
            return (await self.ask('PUT', '/api/rest', dict(body, index='objectives')) if method == 'legacy' else
                    await self.ask(method, path, body))[0]

        async def before(self, way, **fields):
            """Forget the objective; the ways that change one start from another version of it."""
            await data_svc.remove('objectives', dict(id=OWN))
            if os.path.exists('data/objectives/%s.yml' % OWN):
                os.remove('data/objectives/%s.yml' % OWN)
            if way[0] != 'POST':
                assert (await self.ask('POST', '/api/v2/objectives', dict(dict(id=OWN, name='old', goals=[]), **fields)))[0] == 200

        async def read_files_again(self):
            await data_svc.remove('objectives', dict(id=OWN))
            await data_svc._load_objectives(Plugin(name='test', data_dir='data', access=data_svc.Access.RED))

        async def restart(self):
            kinds = list(data_svc.ram)
            await data_svc.save_state()
            data_svc.ram.update({kind: [] for kind in kinds})
            await data_svc.restore_state()

        async def start(self):
            body = dict(id='operation', name='test', state='paused', auto_close=False, planner=dict(id='planner'),
                        source=dict(id='basic'), adversary=dict(adversary_id='profile'))
            status, answer = await self.ask('POST', '/api/v2/operations', body)
            assert status == 200, answer
            return (await data_svc.locate('operations', dict(id='operation')))[0]

        async def shown(self, name):
            """The objective, wherever the server shows it."""
            found = {}
            for method, path, _ in self.routes:
                if method == 'GET' or (method == 'POST' and '{' in path):
                    found[method, path] = await self.ask(method, path, {} if method == 'POST' else None, name)
            for index in data_svc.ram:
                found['legacy', index] = await self.ask('POST', '/api/rest', dict(index=index))
            shown = {place: list(objectives_in(answer)) for place, (status, answer) in found.items() if status == 200}
            return {place: objectives for place, objectives in shown.items() if objectives}

        async def wrong(self, sent, name=OWN):
            """The places that show another objective than was sent, and the number of all places."""
            shown = await self.shown(name)
            return {place: names for place, objectives in shown.items() for names in [missing(objectives, [sent] * len(objectives))]
                    if names}, len(shown)

    yield Server()
    for operation in data_svc.ram['operations']:
        operation.state = 'finished'


LEGACY = ('legacy', '/api/rest')


class TestAnObjectiveIsKept:

    async def test_every_field_survives_every_way(self, server):
        sent = objective_with_every_field()
        assert set(sent) >= {'goals', 'limits'} and len(server.saving) >= 3
        for way in (LEGACY, *server.saving):
            await server.before(way)
            assert await server.save(way, copy.deepcopy(sent)) == 200, way
            for after, step in (('save', None), ('file', server.read_files_again), ('restart', server.restart)):
                if step:
                    await step()
                wrong, places = await server.wrong(sent)
                assert wrong == {} and places >= 3, (way, after)

    async def test_an_operation_uses_and_shows_the_whole_objective(self, server):
        sent = objective_with_every_field()
        assert await server.save(server.saving[0], copy.deepcopy(sent)) == 200
        await server.start()
        for after, step in (('start', None), ('restart', server.restart)):
            if step:
                await step()
            wrong, places = await server.wrong(sent, 'operation')
            assert wrong == {} and places >= 6, after
        steps = (await server.ask('GET', '/api/v2/operations/{id}/steps', name='operation'))[1]
        assert OperationStepsSchema().validate(steps) == {} and missing(steps['objective'], sent) == []

    @pytest.mark.parametrize('field', [name for name, field in ObjectiveSchema().fields.items() if not field.dump_only and name != 'id'])
    async def test_a_wrong_value_changes_nothing(self, server, field):
        """Every kind of JSON value, in the field and in each field below it, is saved in a file that can be read, or refused."""
        kept, inner = objective_with_every_field(), ObjectiveSchema().fields[field]
        inner = getattr(getattr(inner, 'inner', inner), 'schema', None)
        values = [*JSON_VALUES]
        for name in inner.fields if inner else ():
            below = kept[field][0] if isinstance(kept[field], list) else kept[field]
            changed = [dict(below, **{name: value}) for value in JSON_VALUES]
            values += [[value] for value in changed] if isinstance(kept[field], list) else changed
        answers, not_answered = set(), []
        for way in (LEGACY, *server.saving):
            for value in values:
                await server.before(way, **{name: value for name, value in kept.items() if name != 'id'})
                status = await server.save(way, dict(copy.deepcopy(kept), **{field: value}))
                answers.add(status)
                if status >= 500:
                    not_answered.append((*way, value))
                for _ in range(2):
                    stored = await server.data_svc.locate('objectives', dict(id=OWN))
                    if status != 200:
                        assert [missing(objective.display, kept) for objective in stored] == ([] if way[0] == 'POST' else [[]]), (way, value)
                    assert stored or status != 200, (way, value)
                    await server.read_files_again()
        assert not_answered == [(*way, value) for way in (LEGACY, *server.saving) for value in NOT_ANSWERED.get(field, ())]
        assert 200 in answers and len(answers) > 1


class TestLimits:
    """Everything that is said about the limits is true for each limit of the schema."""

    @pytest.mark.parametrize('limit', LimitsSchema().fields)
    async def test_a_limit_of_a_started_operation_is_lowered_but_never_raised_or_removed(self, server, limit):
        others = {name: 9 for name in LimitsSchema().fields if name != limit}
        objective = Objective(id=OWN, name='test', limits={limit: 5, **others})
        objective.access = Objective.Access.RED
        await server.data_svc.store(objective)
        operation = await server.start()
        ways = [(method, path) for method, path, schemas in server.routes if method in ('PATCH', 'PUT')
                and any(isinstance(schema, OperationSchema) for schema in schemas)]
        assert ways
        for way in ways:
            operation.objective.limits = {limit: 5, **others}
            for value in (6, 10 ** 9, None, 0, -1, '4', 4.5, [], {}):
                status, _ = await server.ask(*way, dict(objective=dict(limits={limit: value})), 'operation')
                assert 400 <= status < 500 and operation.objective.limits == {limit: 5, **others}, (way, value)
            for value, expected in ((5, 5), (4, 4)):
                status, _ = await server.ask(*way, dict(objective=dict(limits={limit: value})), 'operation')
                assert status == 200 and operation.objective.limits == {limit: expected, **others}, (way, value)
            for body in (dict(objective=dict(limits={})), dict(objective={})):
                await server.ask(*way, body, 'operation')
                assert operation.objective.limits == {limit: 4, **others}, (way, body)

    @pytest.mark.parametrize('limit', LimitsSchema().fields)
    async def test_a_limit_goes_only_when_somebody_says_so(self, server, limit):
        """Limits that are not named in a request stay in the stored objective, except with PUT of the v2 API: that replaces it."""
        limits = {name: 5 for name in LimitsSchema().fields}
        for way in (LEGACY, *(way for way in server.saving if way[0] == 'PATCH')):
            await server.before(way, limits=limits)
            assert await server.save(way, dict(id=OWN, name='new', goals=[])) == 200
            assert (await server.data_svc.locate('objectives', dict(id=OWN)))[0].limits == limits, way
        for way in (way for way in server.saving if way[0] == 'PATCH'):
            assert await server.save(way, dict(limits={limit: 6})) == 200
            assert (await server.data_svc.locate('objectives', dict(id=OWN)))[0].limits == {**limits, limit: 6}, way
