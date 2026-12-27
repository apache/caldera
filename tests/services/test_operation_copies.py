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
whatever changes in an operation. Only the score of a fact that helped a command to find something goes up in the stored
source, see update_scores().

The places in app/ that start an operation are found in the code. A new one needs a line in STARTS."""

import ast
import asyncio
import pickle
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
from app.objects.secondclass.c_fact import Fact, OriginType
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


def _make_from_stored(services):
    """An operation that has the stored objects themselves."""
    [source], [planner], [adversary], [objective] = [services['data_svc'].ram[kind] for kind in ('sources', 'planners', 'adversaries', 'objectives')]
    operation = Operation(name='operation', source=source, planner=planner, adversary=adversary, access=BaseWorld.Access.RED)
    operation.objective = objective
    operation.set_start_details()
    return operation


async def _plugin(services):
    operation = await services['data_svc'].store(_make_from_stored(services))
    await operation.run(services)


async def _restart_with_an_older_state(services):
    """An older version could save an operation with the stored objects themselves."""
    ram = services['data_svc'].ram
    state = pickle.dumps({**ram, 'operations': [_make_from_stored(services)]})
    services['file_svc'].read_file = mock.AsyncMock(return_value=(None, state))
    with mock.patch('app.service.data_svc.os.path.exists', return_value=True):
        await services['data_svc'].restore_state()
    with mock.patch('app.service.app_svc.asyncio.sleep', mock.AsyncMock()):
        await services['app_svc'].resume_operations()


# how to start an operation -> the function of app/ that starts it then
STARTS = {
    _new_api: 'OperationApiManager.create_object_from_schema',
    _old_api: 'RestService.create_operation',
    _schedule_of_the_new_api: 'AppService.run_scheduler',
    _schedule_of_the_old_api: 'AppService.run_scheduler',
    _restart: 'AppService.resume_operations',
    _restart_with_an_older_state: 'AppService.resume_operations',
    _plugin: '_plugin',  # not in app/
}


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
    """Everything in obj that can be changed, however deep: its id -> where it is. Without agents, which are the same everywhere on
    purpose, and the facts that met a goal: an operation takes its facts from the stored source, see Operation.all_facts()."""
    if id(obj) in found or isinstance(obj, (Agent, Enum, type)):
        return found
    if isinstance(obj, dict):
        parts = obj.items()
    elif isinstance(obj, (list, tuple, set)):
        parts = enumerate(obj)
    elif type(obj).__module__.startswith('app.'):
        parts = [(key, part) for key, part in vars(obj).items() if key != 'met_by']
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
                Objective(id=ID, name=ID, goals=[Goal(target='host.name', value='two', count=1)])):
        await data_svc.store(obj)
    return data_svc.get_services()


async def _start(start, services):
    """Starts an operation and runs it, with a planner that gives no commands -> (it, the function that started it)"""
    started, run, plan = [], Operation.run, mock.AsyncMock()

    def note(operation, its_services):
        started.append((operation, sys._getframe(1).f_code.co_qualname))
        return run(operation, its_services)

    others = asyncio.all_tasks()
    with mock.patch.multiple(Operation, run=note, cede_control_to_planner=plan, write_event_logs_to_disk=mock.AsyncMock()), \
            mock.patch.object(AppService, 'save_state', mock.AsyncMock()):
        await start(services)
        await asyncio.gather(*(asyncio.all_tasks() - others))
    [(operation, function)] = started
    assert not operation.stopped_because
    plan.assert_awaited_once_with(services)
    return operation, function


def _find_shared(operation, services):
    """What the operation has in common with the stored objects: where it is in both."""
    own = _parts(operation, 'operation', {})
    assert {operation.source.name, operation.planner.name, operation.adversary.name, operation.objective.name} == {ID}
    assert len(own) >= 20, own  # the operation, its objects and their lists, facts, rules, goals, ...
    stored = {}
    for kind, objects in services['data_svc'].ram.items():
        if kind != 'operations':
            for obj in objects:
                _parts(obj, kind, stored)
    assert len(stored) >= 20, stored
    return {own[part]: stored[part] for part in own.keys() & stored.keys()}


each_start = pytest.mark.parametrize('start', STARTS, ids=lambda start: start.__name__.strip('_'))


@each_start
async def test_operation_shares_nothing_with_a_stored_object(services, start):
    operation, _ = await _start(start, services)
    assert _find_shared(operation, services) == {}


async def test_operation_shares_nothing_after_a_change_of_it(services):
    """A user pauses it and gives it a limit, and the request names what it was made from too."""
    [objective] = services['data_svc'].ram['objectives']
    objective.goals[0].count = 2  # it is not met, so the operation has not ended
    operation, _ = await _start(_new_api, services)
    change = dict(_request(), state='paused', autonomous=0, objective=dict(id=ID, limits=dict(max_steps=1)))
    assert await OperationApiManager(services).find_and_update_object('operations', change, dict(id=operation.id)) is operation
    assert (operation.state, operation.autonomous, operation.objective.limits) == ('paused', 0, dict(max_steps=1))
    assert _find_shared(operation, services) == {}


async def test_operation_that_never_runs_shares_nothing(services):
    """A plugin can store one that only holds the commands of its own work."""
    operation = _make_from_stored(services)
    assert len(_find_shared(operation, services)) >= 10
    assert await services['data_svc'].store(operation) is operation
    assert _find_shared(operation, services) == {}


async def test_starts_match_the_app(services):
    found = _functions_that_start_operations()
    assert len(found) >= 4
    assert set(STARTS.values()) - {STARTS[_plugin]} == found


@each_start
async def test_each_start_is_what_it_says(services, start):
    _, function = await _start(start, services)
    assert function == STARTS[start]


def _show_stored(services):
    return {kind: [obj.display for obj in services['data_svc'].ram[kind]] for kind in ('sources', 'planners', 'adversaries', 'objectives')}


@each_start
async def test_what_an_operation_changes_stays_in_it(services, start):
    """It marks its facts as given at the start, a user changes one of them, and a goal is met."""
    before = _show_stored(services)
    operation, _ = await _start(start, services)
    assert {fact.origin_type for fact in operation.source.facts} == {OriginType.SEEDED}
    await services['knowledge_svc'].update_fact(dict(source=ID, value='one'), dict(value='changed'))
    assert 'changed' in [fact.value for fact in await services['knowledge_svc'].get_facts(dict(source=ID))]
    assert operation.objective.completed(await operation.all_facts())
    assert _show_stored(services) == before
