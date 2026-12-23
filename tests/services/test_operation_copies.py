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
"""An operation works on its own copies. What the user stored (a fact source, an adversary, a planner, ...) stays as it is,
whatever changes in an operation.

The places in app/ that start an operation are found in the code. A new one needs a line in STARTS."""

import ast
import asyncio
import sys
from enum import Enum
from pathlib import Path
from unittest import mock

import pytest

import app
from app.api.v2.managers.operation_api_manager import OperationApiManager
from app.api.v2.managers.schedule_api_manager import ScheduleApiManager
from app.objects.c_adversary import Adversary
from app.objects.c_agent import Agent
from app.objects.c_objective import Objective
from app.objects.c_operation import Operation, OperationSchema
from app.objects.c_planner import Planner
from app.objects.c_schedule import Schedule
from app.objects.c_source import Adjustment, Source
from app.objects.secondclass.c_fact import Fact
from app.objects.secondclass.c_goal import Goal
from app.objects.secondclass.c_relationship import Relationship
from app.objects.secondclass.c_rule import Rule
from app.service.app_svc import AppService
from app.service.data_svc import DataService
from app.service.knowledge_svc import KnowledgeService
from app.service.rest_svc import RestService
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld
from app.utility.rule_set import RuleAction

APP = Path(app.__file__).parent
ID = 'stored'
RED = dict(access=(BaseWorld.Access.RED,))


def _request():
    """The body of a request of the new API for an operation with the stored objects."""
    return dict(name='operation', source=dict(id=ID), planner=dict(id=ID), adversary=dict(adversary_id=ID))


async def _new_api(services):
    await OperationApiManager(services).create_object_from_schema(OperationSchema(), _request(), RED)


async def _old_api(services):
    await services['rest_svc'].create_operation(RED, dict(name='operation', source=ID, planner=ID, adversary_id=ID))


async def _run_scheduler(services):
    with mock.patch('app.service.app_svc.asyncio.sleep', mock.AsyncMock(side_effect=InterruptedError)):
        with pytest.raises(InterruptedError):
            await services['app_svc'].run_scheduler()


async def _schedule_of_the_new_api(services):
    task = await ScheduleApiManager(services).validate_and_setup_task(_request(), RED)
    await services['data_svc'].store(Schedule(schedule='* * * * *', task=task))
    await _run_scheduler(services)


async def _schedule_of_the_old_api(services):
    await services['rest_svc'].create_schedule(RED, dict(
        schedule=dict(hour=1, minute=1), operation=dict(name='operation', source=ID, planner=ID, adversary_id=ID)))
    [schedule] = await services['data_svc'].locate('schedules')
    schedule.schedule = '* * * * *'
    await _run_scheduler(services)


async def _restart(services):
    await services['data_svc'].store(await OperationApiManager(services).setup_operation(_request(), RED))
    with mock.patch('app.service.app_svc.asyncio.sleep', mock.AsyncMock()):
        await services['app_svc'].resume_operations()


# how to start an operation -> the function of app/ that starts it then
STARTS = {
    _new_api: 'OperationApiManager.create_object_from_schema',
    _old_api: 'RestService.create_operation',
    _schedule_of_the_new_api: 'AppService.run_scheduler',
    _schedule_of_the_old_api: 'AppService.run_scheduler',
    _restart: 'AppService.resume_operations',
}
SHARES = {_old_api: 'the operation has the stored planner and fact source themselves, as in 5.3.0'}


def _functions_that_start_operations():
    """Those that call run(services)."""
    found = set()
    for path in APP.rglob('*.py'):
        for cls in (node for node in ast.walk(ast.parse(path.read_text())) if isinstance(node, ast.ClassDef)):
            for function in (node for node in cls.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))):
                if any(isinstance(node, ast.Call) and getattr(node.func, 'attr', '') == 'run' and
                       [ast.unparse(arg) for arg in (*node.args, *(keyword.value for keyword in node.keywords))] in
                       (['services'], ['self.services'], ['self.get_services()'])
                       for node in ast.walk(function)):
                    found.add('%s.%s' % (cls.name, function.name))
    return found


def _parts(obj, name, found):
    """Everything in obj that can be changed, however deep: its id -> where it is. Agents are the same everywhere on purpose."""
    if id(obj) in found or isinstance(obj, (Agent, Enum, type)):
        return found
    if isinstance(obj, dict):
        parts = obj.items()
    elif isinstance(obj, (list, tuple, set)):
        parts = enumerate(obj)
    elif type(obj).__module__.startswith('app.'):
        parts = vars(obj).items()
    else:
        return found
    if not isinstance(obj, tuple):
        found[id(obj)] = name
    for key, part in parts:
        _parts(part, '%s.%s' % (name, key), found)
    return found


@pytest.fixture
async def services(monkeypatch, init_base_world):
    """The services of a server that holds one object of each kind that an operation takes from the store."""
    monkeypatch.setattr(BaseService, '_services', {})
    BaseService._services.update(event_svc=mock.Mock(fire_event=mock.AsyncMock()), file_svc=mock.Mock())
    data_svc = DataService()
    KnowledgeService()
    RestService()
    AppService(None)
    facts = [Fact(trait='host.name', value='one'), Fact(trait='host.name', value='two')]
    for obj in (Source(id=ID, name=ID, facts=facts, rules=[Rule(action=RuleAction.DENY, trait='host.name', match='two')],
                       relationships=[Relationship(source=facts[0], edge='knows', target=facts[1])],
                       adjustments=[Adjustment(ability_id=ID, trait='host.name', value='one', offset=1)]),
                Planner(planner_id=ID, name=ID, description=ID, module='app.planners.atomic', params=dict(name='one')),
                Adversary(adversary_id=ID, name=ID, atomic_ordering=[ID], tags=[ID], objective=ID),
                Objective(id=ID, name=ID, goals=[Goal(target='host.name', value='two')])):
        await data_svc.store(obj)
    return data_svc.get_services()


async def _start(start, services):
    """Starts an operation, up to where its planner takes over -> (it, the function that started it)"""
    started = []

    async def run(operation):
        await operation._init_source()
        await operation._load_objective(services['data_svc'])

    def note(operation, _services):
        started.append((operation, sys._getframe(1).f_code.co_qualname))
        return run(operation)

    others = asyncio.all_tasks()
    with mock.patch.object(Operation, 'run', note):
        await start(services)
    await asyncio.gather(*(asyncio.all_tasks() - others))
    [(operation, function)] = started
    return operation, function


@pytest.mark.parametrize('start', [pytest.param(start, marks=[pytest.mark.xfail(strict=True, reason=SHARES[start])]
                                                if start in SHARES else [], id=start.__name__.strip('_')) for start in STARTS])
async def test_operation_shares_nothing_with_a_stored_object(services, start):
    operation, _ = await _start(start, services)
    own = _parts(operation, 'operation', {})
    assert {operation.source.name, operation.planner.name, operation.adversary.name, operation.objective.name} == {ID}
    assert len(own) >= 20, own  # the operation, its objects and their lists, facts, rules, goals, ...
    stored = {}
    for kind, objects in services['data_svc'].ram.items():
        if kind != 'operations':
            for obj in objects:
                _parts(obj, kind, stored)
    assert len(stored) >= 20, stored
    assert {own[part]: stored[part] for part in own.keys() & stored.keys()} == {}


async def test_starts_match_the_app(services):
    found = _functions_that_start_operations()
    assert len(found) >= 4
    assert set(STARTS.values()) == found


@pytest.mark.parametrize('start', STARTS, ids=lambda start: start.__name__.strip('_'))
async def test_each_start_is_what_it_says(services, start):
    _, function = await _start(start, services)
    assert function == STARTS[start]


@pytest.mark.parametrize('start', [_schedule_of_the_new_api, _schedule_of_the_old_api], ids=['new API', 'old API'])
async def test_changed_fact_of_a_scheduled_operation_stays_in_it(services, start):
    [source] = await services['data_svc'].locate('sources')
    before = source.display
    await _start(start, services)
    await services['knowledge_svc'].update_fact(dict(source=ID, value='one'), dict(value='changed'))
    assert 'changed' in [fact.value for fact in await services['knowledge_svc'].get_facts(dict(source=ID))]
    assert source.display == before
