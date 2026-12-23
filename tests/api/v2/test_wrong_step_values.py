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

"""Any JSON value in any field of a profile or of a defender's mark is refused, or is a value that the server can use.

What was accepted is not judged by the schema that accepted it, but by two other things: it is of the same kind as a valid value
(a text, a list or an object), and the report on the steps of an operation fits its own description. An empty text is a text, so
it passes here. The field `plugin` takes any value: when the server reads the file it writes its own value there.

The fields come from the schemas and the ways to save from the routes, so a new one is tested without a change here.
"""

import copy
import json
import os

import marshmallow as ma
import pytest
import yaml

from app.api.v2.schemas.operation_steps_schemas import OperationStepsSchema
from app.objects.c_ability import Ability
from app.objects.c_adversary import STEP_PLATFORMS, Adversary, AdversarySchema, StepField, StepSchema
from app.objects.c_agent import Agent
from app.objects.c_objective import Objective
from app.objects.c_operation import Operation
from app.objects.c_planner import Planner
from app.objects.c_plugin import Plugin
from app.objects.c_source import Source
from app.objects.secondclass.c_executor import Executor
from app.objects.secondclass.c_link import DetectionSchema, Link
from app.utility.base_service import BaseService

OWN = 'own-profile'
FILE_NAME = 'data/adversaries/%s.yml' % OWN
# The fields of a profile that may also be null. Every other field holds a value of its own kind.
MAY_BE_NULL = {'tags', 'plugin'}
JSON_VALUES = (None, True, 0, -1, 1.5, 'text', '', [], ['a'], {}, dict(a=1), [[]], [{}], [None])


def example(field, name):
    """A value for a schema field, with every field below it that a client may set."""
    if isinstance(field, StepField):
        return example(ma.fields.Nested(StepSchema()), name)
    if isinstance(field, ma.fields.Nested):
        return {key: example(inner, key) for key, inner in field.schema.fields.items() if not inner.dump_only}
    if isinstance(field, ma.fields.Dict):
        return {STEP_PLATFORMS[0]: example(field.value_field, name)}
    if isinstance(field, ma.fields.List):
        return [example(field.inner, name)]
    # Each of these fields holds a text, also one that takes any value and turns it into a text.
    choices = [check.choices[0] for check in field.validators if isinstance(check, ma.validate.OneOf)]
    assert isinstance(field, (ma.fields.String, ma.fields.Raw)), 'Give example() a value for %r.' % field
    return choices[0] if choices else name


def report_schema(schema=None):
    """The description of the report on the steps, which here also reads the fields that only the server writes."""
    schema = schema or OperationStepsSchema()
    schema.load_fields = dict(schema.fields)
    for field in schema.fields.values():
        field = getattr(field, 'inner', field)
        if isinstance(field, ma.fields.Nested):
            report_schema(field.schema)
    return schema


def misfits(value, valid, path=()):
    """The places of a value that hold another kind than a valid example. A list may hold anything that one of its examples is."""
    if isinstance(valid, dict) and isinstance(value, dict):
        return [place for key in valid if key in value for place in misfits(value[key], valid[key], (*path, key))]
    if isinstance(valid, list) and isinstance(value, (list, tuple, set)):
        return [min((misfits(entry, one, (*path, index)) for one in valid), key=len) for index, entry in enumerate(value)
                if all(misfits(entry, one) for one in valid)]
    return [] if type(value) is type(valid) else [(path, value)]


def paths_in(value, path=()):
    """The path of every value inside an object, at any depth."""
    for key, inner in value.items() if isinstance(value, dict) else enumerate(value) if isinstance(value, list) else ():
        yield (*path, key)
        yield from paths_in(inner, (*path, key))


def with_value(whole, path, value):
    whole = parent = copy.deepcopy(whole)
    for key in path[:-1]:
        parent = parent[key]
    parent[path[-1]] = copy.deepcopy(value)
    return whole


def wrong_versions(whole):
    """The object with each JSON value in each of its places."""
    for path in paths_in(whole):
        for value in JSON_VALUES:
            yield path, value, with_value(whole, path, value)


@pytest.fixture
async def server(api_v2_client, api_cookies, tmp_path, monkeypatch):
    """The test server on an empty data folder, so that no file of this checkout is changed."""
    monkeypatch.chdir(tmp_path)
    for name in ('adversaries', 'results'):
        os.makedirs(os.path.join('data', name))
    data_svc = BaseService.get_service('data_svc')
    ability = Ability(ability_id='ability_id', name='known', tactic='test', executors=[Executor('sh', 'darwin', command='cat #{trait}')])
    for obj in (ability, Objective(id='default', name='default'), Objective(id='objective', name='own')):
        await data_svc.store(obj)

    class Server:
        routes = [(route.method, route.resource.canonical, [entry['schema'] for entry in getattr(route.handler, '__schemas__', ())
                                                            if entry['location'] == 'json'])
                  for route in api_v2_client.app._subapps[0].router.routes()]

        def __init__(self):
            self.data_svc, self.ability = data_svc, ability

        def routes_with(self, schema):
            return [(method, path) for method, path, schemas in self.routes
                    if method in ('POST', 'PATCH', 'PUT') and any(isinstance(entry, schema) for entry in schemas)]

        async def ask(self, method, path, body=None):
            path = path.format_map(dict(adversary_id=OWN, id='operation', link_id='link'))
            answer = await api_v2_client.request(method, path, cookies=api_cookies, json=body)
            text = await answer.text()
            return answer.status, json.loads(text) if 'json' in answer.content_type and text else text

    return Server()


class TestWrongValuesInAProfile:

    @pytest.fixture
    def whole(self):
        fields = {name: example(field, name) for name, field in AdversarySchema().fields.items() if not field.dump_only}
        fields['atomic_ordering'].append('ability_id')  # A step is an object or a plain ability id.
        return dict(fields, adversary_id=OWN, objective='objective')

    @staticmethod
    def read_file():
        if not os.path.exists(FILE_NAME):
            return None
        with open(FILE_NAME) as f:
            return f.read()

    async def test_every_value_is_refused_or_can_be_used(self, server, whole):
        ways = [('legacy', '/api/rest'), *server.routes_with(AdversarySchema)]
        bodies = [(path, value, body) for path, value, body in wrong_versions(whole) if path != ('adversary_id',)]
        assert len(ways) >= 4 and len({path for path, *_ in bodies}) >= 18
        agent = Agent(paw='paw', platform='darwin', executors=['sh'])
        wrong = []
        for way in ways:
            for path, value, body in bodies:
                await server.data_svc.remove('adversaries', dict(adversary_id=OWN))
                if os.path.exists(FILE_NAME):
                    os.remove(FILE_NAME)
                if way[0] != 'POST':
                    assert (await server.ask('POST', '/api/v2/adversaries', whole))[0] == 200
                before = self.read_file()
                if way[0] == 'legacy':
                    body = dict(body, index='adversaries', id=OWN)
                    status, _ = await server.ask('PUT', '/api/rest', body)
                else:
                    status, _ = await server.ask(*way, body)
                if status >= 500:
                    wrong.append((way, path, value, status))
                    continue
                if status != 200:
                    if self.read_file() != before:
                        wrong.append((way, path, value, 'changed the file'))
                    continue
                saved, = await server.data_svc.locate('adversaries', dict(adversary_id=OWN))
                kept = {name: getattr(saved, name) for name in whole}
                null = {name for name in kept if kept[name] is None}
                other_kinds = misfits({name: kept[name] for name in kept if name not in null}, whole)
                if other_kinds or null - MAY_BE_NULL:
                    wrong.append((way, path, value, other_kinds or null))
                    continue
                await server.data_svc.remove('adversaries', dict(adversary_id=OWN))
                await server.data_svc._load_adversaries(Plugin(name='test', data_dir='data', access=server.data_svc.Access.RED))
                stored = await server.data_svc.locate('adversaries', dict(adversary_id=OWN))
                try:
                    assert len(stored) == 1 and yaml.safe_load(self.read_file())
                    AdversarySchema().load(AdversarySchema().dump(stored[0]))
                    operation = Operation(name='test', adversary=stored[0], agents=[agent], planner=Planner(name='test'), source=Source(id='source'))
                    assert len(stored[0].steps) <= len(stored[0].atomic_ordering)
                    if stored[0].start_error(Planner(name='test', supports_steps=True)) is None:
                        operation.set_start_details()
                        report = json.loads(json.dumps(await operation.steps_report(server.data_svc)))
                        assert report_schema().validate(report) == {} and len(report['steps']) == len(stored[0].steps)
                    assert operation.schema.dump(operation)['adversary'] == AdversarySchema().dump(stored[0])
                except Exception as error:
                    wrong.append((way, path, value, repr(error)[:150]))
        assert wrong == []


class TestWrongValuesInAMark:
    """The report on the steps shows every mark that was accepted, whole and in order."""

    async def test_every_value_is_refused_or_shown(self, server):
        whole = {name: example(field, name) for name, field in DetectionSchema().fields.items() if not field.dump_only}
        whole.update({name: [*value, 'second'] for name, value in whole.items() if isinstance(value, list)})
        operation = Operation(id='operation', name='test', adversary=Adversary(name='test', atomic_ordering=['ability_id']),
                              agents=[Agent(paw='paw')], planner=Planner(name='test'), source=Source(id='source', name='source'))
        operation.set_start_details()
        link = Link(id='link', command='', paw='paw', ability=server.ability, executor=next(server.ability.executors))
        link.finish = operation.get_current_timestamp()
        operation.chain.append(link)
        await server.data_svc.store(operation)
        ways, answers = server.routes_with(DetectionSchema), set()
        assert ways
        for way in ways:
            for path, value, body in wrong_versions(whole):
                link.detections = link.detections[-3:]  # Else the oldest ones go, at the maximum.
                marks = len(link.detections)
                status, _ = await server.ask(*way, body)
                answers.add(status)
                assert status < 500 and len(link.detections) == marks + (status == 200), (path, value)
                status, report = await server.ask('GET', '/api/v2/operations/{id}/steps')
                run, = [run for step in report['steps'] for run in step['runs']]
                shown = [run['detection'], *run['detection_history']] if link.detections else []
                assert status == 200 and shown == list(link.detections)[::-1], (path, value)
                assert report_schema().validate(report) == {} and misfits(shown, [whole]) == [], (path, value)
        assert 200 in answers and len(answers) > 1
        assert link.detections and all(DetectionSchema(only=list(whole)).validate({name: mark[name] for name in whole}) == {} for mark in link.detections)
