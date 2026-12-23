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

"""An operation is made of parts that its team can use: its own and the shared ones. Any other id is like one that nothing
has.

The parts are found in the schema of an operation, and the objects in the classes that the data service stores, so a new
part is tested without a change here. WAYS has everything that makes an operation.
"""

import inspect
import pkgutil
from importlib import import_module
from unittest import mock

import marshmallow as ma
import pytest
from aiohttp import web

import app.objects
from app.api.v2.managers.operation_api_manager import OperationApiManager
from app.api.v2.managers.schedule_api_manager import ScheduleApiManager
from app.objects.c_adversary import DEFAULT_OBJECTIVE_ID
from app.objects.c_objective import Objective
from app.objects.c_operation import Operation, OperationSchema
from app.objects.c_planner import Planner
from app.objects.c_schedule import Schedule
from app.objects.c_source import Source
from app.objects.interfaces.i_object import FirstClassObjectInterface
from app.service.app_svc import AppService
from app.service.data_svc import DataService
from app.service.rest_svc import RestService
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld

Access = BaseWorld.Access
OWNERS = (Access.RED, Access.BLUE, Access.HIDDEN, Access.APP)
UNKNOWN = 'unknown'


def _parts():
    """{field of an operation: class of the stored object in it}"""
    for module in pkgutil.iter_modules(app.objects.__path__):
        import_module('app.objects.%s' % module.name)
    classes = [cls for cls in FirstClassObjectInterface.__subclasses__() if cls.__module__.startswith('app.objects.')]
    return {name: cls for name, field in OperationSchema().load_fields.items() if isinstance(field, ma.fields.Nested)
            for cls in classes if isinstance(field.schema, type(cls.schema))}


PARTS = _parts()


def _make(part, owner, description=''):
    """A part with the name of its owner as its name and id."""
    cls, text = PARTS[part], getattr(owner, 'name', owner)
    names = set(inspect.signature(cls).parameters)
    made = cls(**dict.fromkeys(names & {'name', 'id', '%s_id' % part}, text), **{k: description for k in names & {'description'}})
    made.access = owner
    return made


async def _v2_operation(services, access, part, name):
    data = dict(name='new', **{part: {'id': name, '%s_id' % part: name}})
    return await OperationApiManager(services).setup_operation(data, access)


async def _v2_schedule(services, access, part, name):
    data = dict(name='new', **{part: {'id': name, '%s_id' % part: name}})
    return await ScheduleApiManager(services).validate_and_setup_task(data, access)


async def _legacy_operation(services, access, part, name):
    with mock.patch.object(Operation, 'run', mock.AsyncMock()):
        await services['rest_svc'].create_operation(access, {'name': 'new', part: name, '%s_id' % part: name})
    return services['data_svc'].ram['operations'].pop()


async def _legacy_schedule(services, access, part, name):
    await services['rest_svc'].create_schedule(access, dict(
        operation={'name': 'new', part: name, '%s_id' % part: name}, schedule=dict(hour=1, minute=1)))
    return services['data_svc'].ram['schedules'].pop().task


WAYS = (_v2_operation, _v2_schedule, _legacy_operation, _legacy_schedule)


@pytest.fixture
async def services(init_base_world, monkeypatch):
    monkeypatch.setattr(BaseService, '_services', {})
    data_svc = DataService()
    for name in ('event_svc', 'file_svc', 'knowledge_svc'):
        data_svc.add_service(name, mock.AsyncMock())
    RestService()
    for part, owner in ((part, owner) for part in PARTS for owner in OWNERS):
        (await data_svc.store(_make(part, owner, 'stored'))).is_stored = True
    await data_svc.store(Planner(name='atomic', planner_id='atomic', description=''))
    await data_svc.store(Source(name='basic', id='basic'))
    await data_svc.store(Objective(name='default', id=DEFAULT_OBJECTIVE_ID))  # of an adversary that names none
    return data_svc.get_services()


async def _used(way, *args):
    """The name of the part in the operation that a way makes, or the refusal."""
    try:
        found = getattr(await way(*args), args[2])
    except web.HTTPException as refusal:
        return refusal.status
    return found and found.name


class TestPartsOfAnOperation:

    def test_the_parts_are_found(self):
        assert set(PARTS) >= {'adversary', 'objective', 'planner', 'source'}

    @pytest.mark.parametrize('team', OWNERS[:-1])
    @pytest.mark.parametrize('way', WAYS)
    async def test_a_new_one_uses_what_its_team_can_use(self, services, way, team):
        access, used = dict(access=(team, Access.APP)), set()
        for part in PARTS:
            nothing = await _used(way, services, access, part, UNKNOWN)
            for owner in OWNERS:
                found = await _used(way, services, access, part, owner.name)
                if owner in (team, Access.APP) and found == owner.name:
                    used.add((part, owner))
                else:
                    assert found == nothing and nothing != owner.name, (part, owner)
        # the objective is not chosen in the request
        assert used == {(part, owner) for part in PARTS if part != 'objective' for owner in (team, Access.APP)}

    @pytest.mark.parametrize('team', OWNERS)
    async def test_a_scheduled_one_uses_what_its_team_can_use(self, services, stop_scheduler, monkeypatch, team):
        """The scheduler takes the stored part with the id of the one in the schedule, or else the one in the schedule."""
        monkeypatch.setattr(Operation, 'run', mock.AsyncMock())
        monkeypatch.setattr('app.service.app_svc.asyncio.sleep', mock.AsyncMock(side_effect=stop_scheduler))
        ram, stored = services['data_svc'].ram, set()
        for part, owner in ((part, owner) for part in PARTS for owner in OWNERS):
            kept = _make(part, owner)
            task = Operation(name='scheduled', access=team, **({part: kept} if part != 'objective' else {}))
            task.objective = kept if part == 'objective' else None
            ram['schedules'] = [Schedule(schedule='* * * * *', task=task)]
            with pytest.raises(stop_scheduler):
                await AppService(None).run_scheduler()
            [operation] = ram['operations']
            ram['operations'] = []
            found = getattr(operation, part)
            assert found.name == owner.name
            if hasattr(found, 'is_stored'):  # the operation has a copy of it
                stored.add((part, owner))
        assert stored == {(part, owner) for part in PARTS if part != 'objective' for owner in {team, Access.APP}}

    async def test_without_a_planner(self, services):
        """If there is none that the team can use, the request is refused."""
        planners = services['data_svc'].ram['planners']
        planners[-1].access = Access.RED  # the default one
        planners[:] = [planner for planner in planners if planner.access == Access.RED]
        for way in WAYS:
            assert await _used(way, services, dict(access=(Access.BLUE, Access.APP)), 'planner', 'RED') == 400
            assert await _used(way, services, dict(access=(Access.RED, Access.APP)), 'planner', 'RED') == 'RED'
