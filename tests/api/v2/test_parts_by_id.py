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

"""An operation gets the planner, the adversary and the fact source that a request names, or the request is refused: never another one
without a word. The routes that take an operation, the parts of it and what is inside a part are read from the app and its schemas.
Without a part, or with an empty id as the web interface sends it, the server takes its default."""

import json
from http import HTTPStatus

import marshmallow as ma
import pytest

from app.api.v2.managers.operation_api_manager import DEFAULT_PLANNER, DEFAULT_SOURCE, NO_ADVERSARY
from app.objects.c_adversary import Adversary
from app.objects.c_operation import OperationSchema
from app.objects.c_planner import Planner
from app.objects.c_source import Source
from app.utility.base_world import BaseWorld
from tests.api.v2.changes_page import NAME
from tests.wrong_kinds import make_example

Access = BaseWorld.Access
CHOSEN, SHARED, OF_BLUE = 'chosen', 'shared', 'of-blue'  # ids that a request names, and the team that each belongs to
OWNERS = {CHOSEN: Access.RED, SHARED: Access.APP, OF_BLUE: Access.BLUE}
PARTS = {
    'adversary': lambda object_id: Adversary(adversary_id=object_id, name='adversary ' + object_id, atomic_ordering=[NAME]),
    'planner': lambda object_id: Planner(planner_id=object_id, name='planner ' + object_id, module='app.planners.atomic', params={}, description=''),
    'source': lambda object_id: Source(id=object_id, name='source ' + object_id),
}
DEFAULTS = dict(adversary=NO_ADVERSARY, planner=DEFAULT_PLANNER, source=DEFAULT_SOURCE)  # the names
NOT_CHOSEN = {'objective'}  # an operation takes it from its adversary
EMPTY = (None, '', [], {})


def window(adversary='', planner='', source='', **values):
    """What the windows of the web interface for a new operation and for a schedule send. An id is empty when nothing is chosen."""
    return dict(dict(name='from the window', autonomous=1, use_learning_parsers=True, auto_close=False, jitter='2/8', state='running', visibility=51,
                     obfuscator='plain-text', source=dict(id=source), planner=dict(id=planner), adversary=dict(adversary_id=adversary or NO_ADVERSARY),
                     group=''), **values)


class Api:
    """The v2 API with a planner, an adversary and a fact source of every owner."""

    def __init__(self, server):
        self.server = server
        self.schedule = server.get('schedules', NAME)

    async def store_parts(self):
        for make in PARTS.values():
            for object_id, owner in OWNERS.items():
                await self._store(make(object_id), owner)
        await self._store(Planner(planner_id='default', name=DEFAULT_PLANNER, module='app.planners.atomic', params={}, description=''), Access.APP)
        await self._store(Source(id='default', name=DEFAULT_SOURCE), Access.APP)

    async def _store(self, obj, owner):
        obj.access = owner
        await self.server.data_svc.store(obj)

    def routes(self):
        """(method, path, the place of the operation in the body) of every route that takes a whole operation."""
        v2, = [resource.get_info()['app'] for resource in self.server.client.app.router.resources() if resource.canonical == '/api/v2']
        for route in v2.router.routes():
            for schema in getattr(route.handler, '__schemas__', []):
                if schema['location'] == 'json' and route.method != 'PATCH':  # that one keeps the parts
                    if isinstance(schema['schema'], OperationSchema):
                        yield route.method, route.resource.canonical, None
                    for name, field in schema['schema'].load_fields.items():
                        if isinstance(field, ma.fields.Nested) and isinstance(field.schema, OperationSchema):
                            yield route.method, route.resource.canonical, name

    async def send(self, route, operation):
        """-> The status, the answer, and the operation or the task that the server has made of it."""
        method, path, place = route
        known = self.made()
        body = {place: operation, 'schedule': '1 1 1 1 *'} if place else operation
        status, answer = await self.server.request(method, path.replace('{id}', NAME), json=body)
        made = [operation for operation in self.made() if not any(operation is other for other in known)]
        return status, answer, made[0] if made else None

    def made(self):
        return [*self.server.data_svc.ram['operations'], *(schedule.task for schedule in self.server.data_svc.ram['schedules'])]


@pytest.fixture
async def api(server):
    api = Api(server)
    await api.store_parts()
    return api


def names_of(operation):
    return operation and {part: getattr(operation, part).name for part in PARTS}


def id_fields(part):
    """The fields of a part that have its id."""
    return [name for name, value in PARTS[part](CHOSEN).display.items() if value == CHOSEN]


def test_tables_match_the_app():
    nested = {name for name, field in OperationSchema().load_fields.items() if isinstance(field, ma.fields.Nested)}
    assert nested == set(PARTS) | NOT_CHOSEN and set(DEFAULTS) == set(PARTS)
    assert all(id_fields(part) for part in PARTS)


class TestPartsById:

    async def test_the_operation_has_what_the_request_names(self, api):
        routes = list(api.routes())
        assert len(routes) >= 3, routes
        for route in routes:
            for object_id in (CHOSEN, SHARED):
                for part in PARTS:
                    for field in id_fields(part):
                        status, answer, made = await api.send(route, dict(name='new', **{part: {field: object_id}}))
                        assert (status, names_of(made)) == (HTTPStatus.OK, dict(DEFAULTS, **{part: '%s %s' % (part, object_id)})), (route, part, field, answer)

    async def test_a_part_that_cannot_be_used_is_refused(self, api):
        """Each part with one field only that is not its id, with an id that does not exist or is of the other team, and with its id
        beside it. The answer names the part and nothing is made."""
        tried, faults = 0, []
        for route in api.routes():
            for part, field in OperationSchema().load_fields.items():
                if part not in PARTS:
                    continue
                ids = id_fields(part)
                examples = {name: make_example(inner) for name, inner in ((f.data_key or n, f) for n, f in field.schema.load_fields.items()) if name not in ids}
                values = [{name: value} for name, value in examples.items() if value not in EMPTY]
                values += [{**value, ids[0]: ''} for value in values]
                values += [{name: object_id} for name in ids for object_id in ('nobody', OF_BLUE, ' ', CHOSEN.upper())]
                bodies = [{part: value} for value in values] + [{part + '_id': CHOSEN}, {part + '_id': CHOSEN, part: {}}]
                for body in (dict(body, name='new') for body in bodies):
                    tried += 1
                    before = api.made()
                    status, answer, made = await api.send(route, body)
                    named = status == HTTPStatus.UNPROCESSABLE_ENTITY or status == HTTPStatus.BAD_REQUEST and part in answer['error']
                    if not named or made or len(api.made()) != len(before):
                        faults.append('%s %s %s: %s %s' % (*route[:2], json.dumps(body), status, answer if status >= 400 else ''))
        assert tried >= 100, tried
        assert not faults, '%d of %d\n%s' % (len(faults), tried, '\n'.join(faults))

    async def test_without_a_part_the_server_takes_its_default(self, api):
        for route in api.routes():
            for part in PARTS:
                bodies = [{}, {part: {}}, {part + '_id': ''}, *({part: {field: ''}} for field in id_fields(part))]
                if part == 'adversary':
                    bodies += [{part + '_id': NO_ADVERSARY}, *({part: {field: NO_ADVERSARY}} for field in id_fields(part))]
                for body in bodies:
                    status, answer, made = await api.send(route, dict(body, name='new'))
                    assert (status, names_of(made)) == (HTTPStatus.OK, DEFAULTS), (route, body, answer)

    @pytest.mark.parametrize('kind, part', [('planners', 'planner'), ('sources', 'source')])
    async def test_there_is_no_default(self, api, kind, part):
        """The answer says that, and not that a wrong id was given."""
        api.server.data_svc.ram[kind] = [obj for obj in api.server.data_svc.ram[kind] if obj.name != DEFAULTS[part]]
        for route in api.routes():
            status, answer, made = await api.send(route, dict(name='new'))
            assert (status, made) == (HTTPStatus.BAD_REQUEST, None) and DEFAULTS[part] in answer['error'] and 'id' not in answer['error'].split()


class TestWindows:
    """What the web interface sends."""

    @pytest.mark.parametrize('chosen', [{}, dict(planner=CHOSEN), dict(source=CHOSEN), dict(adversary=CHOSEN),
                                        dict(adversary=SHARED, planner=SHARED, source=SHARED), dict(adversary=CHOSEN, planner=CHOSEN, source=CHOSEN)], ids=str)
    async def test_new_and_changed(self, api, chosen):
        """A new operation, a new schedule and a changed schedule."""
        for route in api.routes():
            status, answer, made = await api.send(route, window(**chosen))
            names = {part: '%s %s' % (part, chosen[part]) if part in chosen else DEFAULTS[part] for part in PARTS}
            assert (status, names_of(made)) == (HTTPStatus.OK, names), answer
            assert (made.name, made.jitter, made.visibility, made.obfuscator, made.autonomous) == ('from the window', '2/8', 51, 'plain-text', 1)

    @pytest.mark.parametrize('part', PARTS)
    async def test_somebody_has_deleted_what_was_chosen(self, api, part):
        """It is refused for something new. A schedule keeps its own copy, which the window names by its id."""
        await api.send(('PUT', '/api/v2/schedules/{id}', 'task'), window(**dict.fromkeys(PARTS, CHOSEN)))
        ram = api.server.data_svc.ram
        for kind in ('adversaries', 'planners', 'sources'):
            if kind.startswith(part[:6]):
                ram[kind] = [obj for obj in ram[kind] if CHOSEN not in (getattr(obj, field, None) for field in ('id', 'adversary_id', 'planner_id'))]
        for route in api.routes():
            status, answer, made = await api.send(route, window(**dict.fromkeys(PARTS, CHOSEN)))
            if route[0] == 'PUT':
                assert status == HTTPStatus.OK and names_of(made) == {name: '%s %s' % (name, CHOSEN) for name in PARTS}, answer
            else:
                assert (status, made) == (HTTPStatus.BAD_REQUEST, None) and answer['error'], answer

    async def test_a_schedule_keeps_no_part_that_it_did_not_have(self, api):
        before = api.schedule.task
        for part in PARTS:
            status, answer, made = await api.send(('PUT', '/api/v2/schedules/{id}', 'task'), window(**{part: 'nobody'}))
            assert (status, made) == (HTTPStatus.BAD_REQUEST, None) and answer['error'] and api.schedule.task is before
