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

from http import HTTPStatus
from unittest.mock import AsyncMock

import marshmallow as ma

from app.objects.c_adversary import Adversary, DEFAULT_OBJECTIVE_ID
from app.objects.c_objective import Objective
from app.objects.c_operation import Operation, OperationSchema
from app.objects.c_planner import Planner
from app.objects.c_source import Adjustment, Source
from app.objects.secondclass.c_fact import Fact, OriginType
from app.objects.secondclass.c_relationship import Relationship
from app.objects.secondclass.c_rule import Rule
from app.utility.base_service import BaseService
from app.utility.rule_set import RuleAction

V2_PARTS = dict(adversary=dict(adversary_id='full'), planner=dict(id='full'), source=dict(id='full'))
OLD_PARTS = dict(adversary_id='full', planner='full', source='full')

# Every request that makes an operation: method and path of the route, the body, and where the operation is stored.
V2_WAYS = {
    ('POST', '/api/v2/operations'): (dict(name='new', **V2_PARTS), 'operations'),
    ('POST', '/api/v2/schedules'): (dict(id='new', schedule='0 0 1 1 *', task=dict(name='new', **V2_PARTS)), 'schedules'),
    ('PUT', '/api/v2/schedules/{id}'): (dict(schedule='0 0 1 1 *', task=dict(name='new', **V2_PARTS)), 'schedules')}
OLD_WAYS = {
    ('PUT', '/api/rest', 'operations'): (dict(index='operations', name='new', **OLD_PARTS), 'operations'),
    ('PUT', '/api/rest', 'schedule'): (dict(index='schedule', schedule=dict(hour=1, minute=1),
                                            operation=dict(name='new', **OLD_PARTS)), 'schedules')}

# Known faults, older than this test: an operation of the v2 API gets copies that go through the schemas.
LOST_IN_V2 = {
    ('adversary', 'has_repeatable_abilities'): 'the schema does not read it, so the copy says no; an operation does not use it',
    ('source', 'adjustments'): 'the schema only reads them in the form of a data file, so the copy has none',
    ('planner', 'stopping_conditions'): 'the class only reads them in the form of a data file, so the request fails'}


def make_parts():
    """Get the objects that an operation is made of, almost empty, and a value for every field of each."""
    fact = dict(score=2, source='full', origin_type=OriginType.IMPORTED, links=['1'], relationships=['given'], limit_count=3,
                collected_by=['paw'], technique_id='T1')
    first, second = Fact('file.name', 'one', **fact), Fact('file.target', 'two', **fact)
    step = dict(ability_id='who', metadata=dict(step_id='a', group='given',
                                                executor_facts=dict(linux=[dict(trait='file.name', value='own')])))
    return dict(
        adversary=(Adversary(adversary_id='full', name='full'), dict(
            description='given', atomic_ordering=['who', step], objective='given', tags={'given'}, plugin='given',
            has_repeatable_abilities=True)),
        planner=(Planner(planner_id='full', name='full', description='', supports_steps=True), dict(
            module='given', params=dict(given=1), description='given', supports_steps=False, stopping_conditions=[first],
            ignore_enforcement_modules=['given'], allow_repeatable_abilities=True, plugin='given')),
        source=(Source(id='full', name='full'), dict(
            facts=[first, second], rules=[Rule(RuleAction.DENY, 'file.name', 'given')], plugin='given',
            adjustments=[Adjustment('who', 'file.name', 'one', 4)],
            relationships=[Relationship(source=first, edge='given', target=second, score=2, origin='given')])))


def shown(part, field):
    """The field as the schema shows it, without what is different for every copy: its time and, in `unique`, its address."""
    def plain(value):
        if isinstance(value, dict):
            return {key: plain(entry) for key, entry in value.items() if key not in ('created', 'unique')}
        return [plain(entry) for entry in value] if isinstance(value, (list, tuple, set)) else value
    return plain(type(part.schema)(only=[field]).dump(part))


def requests_that_make_operations(app):
    """Every v2 route that takes a whole operation, on its own or inside of another object."""
    routes = [route for resource in app.router.resources() if 'app' in resource.get_info()
              for route in resource.get_info()['app'].router.routes() if route.method in ('POST', 'PUT')]
    schemas = {route: [entry['schema'] for entry in getattr(route.handler, '__schemas__', [])] for route in routes}
    return {(route.method, route.resource.canonical) for route in routes for schema in schemas[route]
            if any(isinstance(inner, OperationSchema) for inner in
                   [schema, *(field.schema for field in schema.fields.values() if isinstance(field, ma.fields.Nested))])}


class TestPartsOfAnOperation:

    async def test_an_operation_gets_every_part_as_it_is_stored(self, api_v2_client, api_cookies, monkeypatch):
        """Whichever request makes an operation, no field of its profile, planner or fact source is lost on the way."""
        monkeypatch.setattr(Operation, 'run', AsyncMock())
        assert requests_that_make_operations(api_v2_client.app) == set(V2_WAYS), 'Add the body for the new route'
        nested = {name for name, field in OperationSchema().fields.items() if isinstance(field, ma.fields.Nested)}
        assert set(make_parts()) == nested - {'objective'}  # An operation gets its objective when it starts.
        for part, values in make_parts().values():
            assert set(part.schema.fields) - set(values) <= {'id', 'adversary_id', 'planner_id', 'name'}, 'Add the new field'
        data_svc = BaseService.get_service('data_svc')
        objectives = [Objective(id=objective_id, name=objective_id) for objective_id in (DEFAULT_OBJECTIVE_ID, 'given')]
        lost = {way: set() for way in {**V2_WAYS, **OLD_WAYS}}
        for way, (body, collection) in {**V2_WAYS, **OLD_WAYS}.items():
            for name, field in [(name, field) for name, (_, values) in make_parts().items() for field in values]:
                for key in ('adversaries', 'planners', 'sources', 'operations', 'schedules'):
                    data_svc.ram[key].clear()
                parts = make_parts()
                for part in [*objectives, *(part for part, _ in parts.values())]:
                    await data_svc.store(part)
                part, values = parts[name]
                empty = shown(part, field)
                setattr(part, field, values[field])
                assert shown(part, field) != empty, 'Give %s of the %s a value that is not the default' % (field, name)
                resp = await api_v2_client.request(way[0], way[1].format(id='new'), json=body, cookies=api_cookies)
                made = [getattr(entry, 'task', entry) for entry in data_svc.ram[collection]]
                if resp.status != HTTPStatus.OK or shown(getattr(made[0], name), field) != shown(part, field):
                    lost[way].add((name, field))
        assert lost == {**{way: set(LOST_IN_V2) for way in V2_WAYS}, **{way: set() for way in OLD_WAYS}}
