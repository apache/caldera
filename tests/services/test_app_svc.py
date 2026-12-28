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

import ast
import asyncio
import inspect
import logging
import os
import pickle
import textwrap
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest
from aiohttp import web
from rich.logging import RichHandler

from app.objects.c_adversary import Adversary
from app.objects.c_agent import Agent, AgentSchema
from app.objects.c_objective import Objective
from app.objects.c_operation import Operation
from app.objects.c_planner import Planner
from app.objects.c_plugin import Plugin
from app.objects.c_schedule import Schedule
from app.objects.c_source import Source
from app.objects.secondclass.c_link import Link
from app.service.app_svc import AppService
from app.service.contact_svc import ContactService
from app.service.data_svc import DataService
from app.service.file_svc import FileSvc
from app.service.knowledge_svc import KnowledgeService
from app.utility import older_interface
from app.utility.base_service import BaseService
from app.utility.base_world import SECONDS, BaseWorld
from tests.stopped_clock import TOO_LONG


@pytest.fixture
async def setup_running_operation(setup_operations_api_test, test_agent, test_operation):
    operation = (await BaseService.get_service('data_svc').locate('operations', {'id': test_operation['id']}))[0]
    operation.agents.append(test_agent)
    operation.state = operation.States.RUNNING.value


@pytest.fixture
async def setup_run_one_link_operation(setup_operations_api_test, test_agent, test_operation):
    operation = (await BaseService.get_service('data_svc').locate('operations', {'id': test_operation['id']}))[0]
    operation.agents.append(test_agent)
    operation.state = operation.States.RUN_ONE_LINK.value


@pytest.fixture
async def setup_paused_operation(setup_operations_api_test, test_agent, test_operation):
    operation = (await BaseService.get_service('data_svc').locate('operations', {'id': test_operation['id']}))[0]
    operation.agents.append(test_agent)
    operation.state = operation.States.PAUSED.value


@pytest.fixture
async def setup_cleanup_operation(setup_operations_api_test, test_agent, test_operation):
    operation = (await BaseService.get_service('data_svc').locate('operations', {'id': test_operation['id']}))[0]
    operation.agents.append(test_agent)
    operation.state = operation.States.CLEANUP.value


@pytest.fixture
async def setup_out_of_time_operation(setup_operations_api_test, test_agent, test_operation):
    operation = (await BaseService.get_service('data_svc').locate('operations', {'id': test_operation['id']}))[0]
    operation.agents.append(test_agent)
    operation.state = operation.States.OUT_OF_TIME.value


@pytest.fixture
async def setup_finished_operation(setup_operations_api_test, test_agent, test_operation):
    operation = (await BaseService.get_service('data_svc').locate('operations', {'id': test_operation['id']}))[0]
    operation.agents.append(test_agent)
    operation.state = operation.States.FINISHED.value


class TestAppService:
    async def test_mark_agent_as_untrusted_running_operation(self, setup_running_operation, test_agent, app_svc, mocker,
                                                             async_return, test_operation):
        with mocker.patch('app.objects.c_operation.Operation.all_facts') as mock_all_facts:
            mock_all_facts.return_value = async_return([])
            with mocker.patch('app.objects.c_objective.Objective.completed') as mock_completed:
                mock_completed.return_value = False
                operation = (await BaseService.get_service('data_svc').locate('operations',
                                                                              {'id': test_operation['id']}))[0]
                test_agent.trusted = False
                await app_svc.update_operations_with_untrusted_agent(test_agent)
                assert operation.state == operation.States.RUNNING.value
                assert test_agent in operation.agents
                assert test_agent.paw in operation.untrusted_agents

    async def test_mark_agent_as_untrusted_run_one_link_operation(self, setup_run_one_link_operation, test_agent,
                                                                  app_svc, mocker, async_return, test_operation):
        with mocker.patch('app.objects.c_operation.Operation.all_facts') as mock_all_facts:
            mock_all_facts.return_value = async_return([])
            with mocker.patch('app.objects.c_objective.Objective.completed') as mock_completed:
                mock_completed.return_value = False
                operation = (await BaseService.get_service('data_svc').locate('operations',
                                                                              {'id': test_operation['id']}))[0]
                test_agent.trusted = False
                await app_svc.update_operations_with_untrusted_agent(test_agent)
                assert operation.state == operation.States.RUN_ONE_LINK.value
                assert test_agent in operation.agents
                assert test_agent.paw in operation.untrusted_agents

    async def test_mark_agent_as_untrusted_paused_operation(self, setup_paused_operation, test_agent, app_svc, mocker,
                                                            async_return, test_operation):
        with mocker.patch('app.objects.c_operation.Operation.all_facts') as mock_all_facts:
            mock_all_facts.return_value = async_return([])
            with mocker.patch('app.objects.c_objective.Objective.completed') as mock_completed:
                mock_completed.return_value = False
                operation = (await BaseService.get_service('data_svc').locate('operations',
                                                                              {'id': test_operation['id']}))[0]
                test_agent.trusted = False
                await app_svc.update_operations_with_untrusted_agent(test_agent)
                assert operation.state == operation.States.PAUSED.value
                assert test_agent in operation.agents
                assert test_agent.paw in operation.untrusted_agents

    async def test_mark_agent_as_untrusted_out_of_time_operation(self, setup_out_of_time_operation, test_agent, app_svc,
                                                                 mocker, async_return, test_operation):
        with mocker.patch('app.objects.c_operation.Operation.all_facts') as mock_all_facts:
            mock_all_facts.return_value = async_return([])
            with mocker.patch('app.objects.c_objective.Objective.completed') as mock_completed:
                mock_completed.return_value = False
                operation = (await BaseService.get_service('data_svc').locate('operations',
                                                                              {'id': test_operation['id']}))[0]
                test_agent.trusted = False
                await app_svc.update_operations_with_untrusted_agent(test_agent)
                assert operation.state == operation.States.OUT_OF_TIME.value
                assert test_agent in operation.agents
                assert not operation.untrusted_agents

    async def test_mark_agent_as_untrusted_finished_operation(self, setup_finished_operation, test_agent, app_svc,
                                                              mocker, async_return, test_operation):
        with mocker.patch('app.objects.c_operation.Operation.all_facts') as mock_all_facts:
            mock_all_facts.return_value = async_return([])
            with mocker.patch('app.objects.c_objective.Objective.completed') as mock_completed:
                mock_completed.return_value = False
                operation = (await BaseService.get_service('data_svc').locate('operations',
                                                                              {'id': test_operation['id']}))[0]
                test_agent.trusted = False
                await app_svc.update_operations_with_untrusted_agent(test_agent)
                assert operation.state == operation.States.FINISHED.value
                assert test_agent in operation.agents
                assert not operation.untrusted_agents

    async def test_mark_agent_as_untrusted_cleanup_operation(self, setup_cleanup_operation, test_agent, app_svc, mocker,
                                                             async_return, test_operation):
        with mocker.patch('app.objects.c_operation.Operation.all_facts') as mock_all_facts:
            mock_all_facts.return_value = async_return([])
            with mocker.patch('app.objects.c_objective.Objective.completed') as mock_completed:
                mock_completed.return_value = False
                operation = (await BaseService.get_service('data_svc').locate('operations',
                                                                              {'id': test_operation['id']}))[0]
                test_agent.trusted = False
                await app_svc.update_operations_with_untrusted_agent(test_agent)
                assert operation.state == operation.States.CLEANUP.value
                assert test_agent in operation.agents
                assert not operation.untrusted_agents


class _StopWatcher(Exception):
    pass


def _started_by_resume(running_loop, svc, during_wait):
    """Run resume_operations with Operation.run faked and during_wait as its wait; return the ids it started."""
    started = []

    async def fake_run(op, services):
        """Record the operation's id instead of running it."""
        started.append(op.id)

    with mock.patch.object(Operation, 'run', fake_run):
        with mock.patch('app.service.app_svc.asyncio.sleep', new=during_wait):
            running_loop.run_until_complete(svc.resume_operations())
        running_loop.run_until_complete(asyncio.sleep(0))
    return started


class TestOperationStartup:
    def test_resume_operations_starts_on_running_loop(self, event_loop, data_svc, build_app_svc_before_loop):
        svc, construction_loop = build_app_svc_before_loop(event_loop)
        operation = Operation(name='resume check', id='resume-check-op')
        event_loop.run_until_complete(data_svc.store(operation))
        started = []

        async def fake_run(op, services):
            started.append(op.id)

        try:
            with mock.patch.object(Operation, 'run', fake_run):
                with mock.patch('app.service.app_svc.asyncio.sleep', new=mock.AsyncMock()):
                    event_loop.run_until_complete(svc.resume_operations())
                event_loop.run_until_complete(asyncio.sleep(0))
        finally:
            construction_loop.close()
            event_loop.run_until_complete(data_svc.remove('operations', dict(id=operation.id)))
        assert operation.id in started

    def test_resume_operations_finishes_links_whose_output_was_being_parsed(self, event_loop, data_svc, build_app_svc_before_loop):
        svc, construction_loop = build_app_svc_before_loop(event_loop)
        operation = Operation(name='stopped while parsing', id='stopped-while-parsing-op')
        parsing, waiting, discarded = [Link(id=str(status), status=status) for status in (0, -3, -2)]
        operation.chain = [parsing, waiting, discarded]
        event_loop.run_until_complete(data_svc.store(operation))
        try:
            _started_by_resume(event_loop, svc, during_wait=mock.AsyncMock())
        finally:
            construction_loop.close()
            event_loop.run_until_complete(data_svc.remove('operations', dict(id=operation.id)))
        assert parsing.finish
        assert not waiting.finish
        assert not discarded.finish

    def test_resume_operations_leaves_an_operation_created_during_the_wait(self, event_loop, data_svc, build_app_svc_before_loop):
        """resume_operations starts the operation restored at startup but not one created during its wait."""
        svc, construction_loop = build_app_svc_before_loop(event_loop)
        restored = Operation(name='restored', id='restored-op')
        created = Operation(name='created during the wait', id='created-during-the-wait-op')
        event_loop.run_until_complete(data_svc.store(restored))

        async def create_an_operation(_seconds):
            """Store a new operation while resume_operations waits."""
            await data_svc.store(created)

        try:
            started = _started_by_resume(event_loop, svc, during_wait=create_an_operation)
        finally:
            construction_loop.close()
            for operation in (restored, created):
                event_loop.run_until_complete(data_svc.remove('operations', dict(id=operation.id)))
        assert restored.id in started
        assert created.id not in started

    def test_resume_operations_leaves_an_operation_finished_during_the_wait(self, event_loop, data_svc, build_app_svc_before_loop):
        """resume_operations does not start a restored operation that finished during its wait."""
        svc, construction_loop = build_app_svc_before_loop(event_loop)
        restored = Operation(name='restored', id='finished-during-the-wait-op')
        event_loop.run_until_complete(data_svc.store(restored))

        async def finish_the_operation(_seconds):
            """Mark the restored operation finished while resume_operations waits."""
            restored.finish = restored.get_current_timestamp()

        try:
            started = _started_by_resume(event_loop, svc, during_wait=finish_the_operation)
        finally:
            construction_loop.close()
            event_loop.run_until_complete(data_svc.remove('operations', dict(id=restored.id)))
        assert restored.id not in started

    def test_resume_operations_leaves_an_operation_deleted_during_the_wait(self, event_loop, data_svc, build_app_svc_before_loop):
        """resume_operations does not start a restored operation that was deleted during its wait."""
        svc, construction_loop = build_app_svc_before_loop(event_loop)
        restored = Operation(name='restored', id='deleted-during-the-wait-op')
        event_loop.run_until_complete(data_svc.store(restored))

        async def delete_the_operation(_seconds):
            """Delete the restored operation while resume_operations waits."""
            await data_svc.remove('operations', dict(id=restored.id))

        try:
            started = _started_by_resume(event_loop, svc, during_wait=delete_the_operation)
        finally:
            construction_loop.close()
        assert restored.id not in started

    def test_scheduled_operation_uses_stored_objects_and_running_loop(self, event_loop, data_svc,
                                                                      build_app_svc_before_loop, stop_scheduler):
        svc, construction_loop = build_app_svc_before_loop(event_loop)
        adversary = Adversary(adversary_id='sched-adv', name='scheduled adversary', atomic_ordering=['sched-ability'])
        planner = Planner(planner_id='sched-planner', name='scheduled planner', module='app.planners.atomic')
        source = Source(id='sched-source', name='scheduled source', facts=[])
        for obj in (adversary, planner, source):
            event_loop.run_until_complete(data_svc.store(obj))
        # Stand-ins that carry only the identifiers, so the assertions below show that
        # run_scheduler() replaced them with the objects stored in data_svc.
        task = Operation(name='scheduled op', adversary=Adversary(adversary_id='sched-adv', atomic_ordering=[]),
                         planner=Planner(planner_id='sched-planner'), source=Source(id='sched-source'))
        schedule = Schedule(schedule='* * * * *', task=task, id='sched-check')
        event_loop.run_until_complete(data_svc.store(schedule))
        started = []

        async def fake_run(op, services):
            started.append(op)

        async def no_agents(op, services):
            op.agents = []

        try:
            with mock.patch.object(Operation, 'run', fake_run), \
                    mock.patch.object(Operation, 'update_operation_agents', no_agents):
                with mock.patch('app.service.app_svc.asyncio.sleep', new=mock.AsyncMock(side_effect=stop_scheduler)):
                    with pytest.raises(stop_scheduler):
                        event_loop.run_until_complete(svc.run_scheduler())
                event_loop.run_until_complete(asyncio.sleep(0))
        finally:
            construction_loop.close()
            event_loop.run_until_complete(data_svc.remove('schedules', dict(id=schedule.id)))
            for op in started:
                event_loop.run_until_complete(data_svc.remove('operations', dict(id=op.id)))
            event_loop.run_until_complete(data_svc.remove('adversaries', dict(adversary_id=adversary.adversary_id)))
            event_loop.run_until_complete(data_svc.remove('planners', dict(planner_id=planner.planner_id)))
            event_loop.run_until_complete(data_svc.remove('sources', dict(id=source.id)))
        assert len(started) == 1
        scheduled = started[0]
        assert scheduled.name.startswith('scheduled op (')
        assert scheduled.adversary.atomic_ordering == ['sched-ability']
        adversary.atomic_ordering.append('ability of a plugin that is turned on later')
        assert scheduled.adversary.atomic_ordering == ['sched-ability']
        assert scheduled.planner.module == 'app.planners.atomic'
        assert scheduled.source.name == 'scheduled source'

    @pytest.mark.parametrize('supports_steps', [True, False])
    def test_scheduled_operation_with_steps_gets_its_own_profile_or_does_not_start(self, event_loop, data_svc, build_app_svc_before_loop,
                                                                                   stop_scheduler, supports_steps):
        svc, construction_loop = build_app_svc_before_loop(event_loop)
        step = {'ability_id': 'sched-ability', 'metadata': {'step_id': 'a'}}
        refused = Adversary(adversary_id='sched-steps', name='profile with steps', atomic_ordering=[step])
        plain = Adversary(adversary_id='sched-plain', name='plain profile', atomic_ordering=['sched-ability'])
        planner = Planner(planner_id='sched-steps-planner', name='sched steps planner', supports_steps=supports_steps)
        stored = [('adversaries', dict(adversary_id=adversary.adversary_id)) for adversary in (refused, plain)]
        stored.append(('planners', dict(planner_id=planner.planner_id)))
        for obj in (refused, plain, planner):
            event_loop.run_until_complete(data_svc.store(obj))
        for adversary in (refused, plain):
            task = Operation(name=adversary.name, adversary=adversary, planner=planner)
            schedule = Schedule(schedule='* * * * *', task=task, id=adversary.adversary_id)
            event_loop.run_until_complete(data_svc.store(schedule))
            stored.append(('schedules', dict(id=schedule.id)))
        started = []

        async def fake_run(op, services):
            started.append(op)

        async def no_agents(op, services):
            op.agents = []

        try:
            with mock.patch.object(Operation, 'run', fake_run), \
                    mock.patch.object(Operation, 'update_operation_agents', no_agents):
                with mock.patch('app.service.app_svc.asyncio.sleep', new=mock.AsyncMock(side_effect=stop_scheduler)):
                    with pytest.raises(stop_scheduler):
                        event_loop.run_until_complete(svc.run_scheduler())
                event_loop.run_until_complete(asyncio.sleep(0))
            kept = event_loop.run_until_complete(data_svc.locate('operations'))
        finally:
            construction_loop.close()
            stored.extend(('operations', dict(id=op.id)) for op in started)
            for ram_key, match in stored:
                event_loop.run_until_complete(data_svc.remove(ram_key, match))
        assert [op.adversary.adversary_id for op in started] == (['sched-steps'] if supports_steps else []) + ['sched-plain']
        assert all(op in kept for op in started) and not any(op.name.startswith(refused.name) for op in kept if op not in started)
        for op, adversary in zip(reversed(started), (plain, refused)):
            assert op.adversary is not adversary
        refused.atomic_ordering[0]['metadata']['step_id'] = 'changed'
        assert not any(op.adversary.atomic_ordering == refused.atomic_ordering for op in started)

    @pytest.mark.parametrize('source_access, name', [('RED', 'stored'), ('APP', 'stored'), ('BLUE', 'of the schedule')])
    def test_scheduled_operation_uses_no_source_of_the_other_team(self, event_loop, data_svc, build_app_svc_before_loop,
                                                                  stop_scheduler, source_access, name):
        svc, construction_loop = build_app_svc_before_loop(event_loop)
        source = Source(id='sched-team-source', name='stored', facts=[])
        source.access = data_svc.Access[source_access]
        task = Operation(name='scheduled for a team', source=Source(id=source.id, name='of the schedule', facts=[]))
        schedule = Schedule(schedule='* * * * *', task=task, id='sched-team')
        schedule.access = data_svc.Access.RED
        for obj in (source, schedule):
            event_loop.run_until_complete(data_svc.store(obj))
        started = []

        async def fake_run(op, services):
            started.append(op)

        try:
            with mock.patch.object(Operation, 'run', fake_run), \
                    mock.patch('app.service.app_svc.asyncio.sleep', new=mock.AsyncMock(side_effect=stop_scheduler)):
                with pytest.raises(stop_scheduler):
                    event_loop.run_until_complete(svc.run_scheduler())
            event_loop.run_until_complete(asyncio.sleep(0))
        finally:
            construction_loop.close()
            event_loop.run_until_complete(data_svc.remove('schedules', dict(id=schedule.id)))
            event_loop.run_until_complete(data_svc.remove('sources', dict(id=source.id)))
            for op in started:
                event_loop.run_until_complete(data_svc.remove('operations', dict(id=op.id)))
        assert [(op.access, op.source.name) for op in started] == [(data_svc.Access.RED, name)]


SLOW_HOOK = '''
import asyncio

from aiohttp import web

description = address = ''


async def page(request):
    return web.Response()


async def enable(services):
    await asyncio.sleep(0.05)
    services.get('app_svc').application.router.add_route('GET', '/plugin/slow/gui', page)
    if {fail}:
        raise ValueError('no')


async def expansion(services):
    services.get('app_svc').application.router.add_route('GET', '/plugin/slow/more', page)
'''


class TestPluginsOfARunningServer:
    async def _start(self, app_svc, data_svc, plugin_on_disk, monkeypatch, fail):
        plugin_on_disk('slow', **{'hook.py': SLOW_HOOK.format(fail=fail)})
        monkeypatch.setitem(BaseWorld._app_configuration, 'main', dict(plugins=['slow']))
        await app_svc.load_plugins(['slow'])
        await app_svc.load_plugin_expansions(await data_svc.locate('plugins', dict(enabled=True)))
        plugin = Plugin(name='slow')
        assert not len(app_svc.plugin_routes)
        for _ in range(500):
            await asyncio.sleep(0.01)
            plugin = next(iter(await data_svc.locate('plugins', dict(name='slow'))), plugin)
            if plugin.state != 'off' and not plugin.changing:
                break
        await data_svc.remove('plugins', dict(name='slow'))
        return plugin, sorted({route.resource.canonical for route in app_svc.plugin_routes})

    @pytest.mark.parametrize('fail, state, pages', [
        (False, 'on', ['/plugin/slow/gui', '/plugin/slow/more']),
        (True, 'failed', []),
    ])
    async def test_plugin_that_outlasts_the_start(self, data_svc, plugin_on_disk, monkeypatch, fail, state, pages):
        plugin, served = await self._start(AppService(web.Application()), data_svc, plugin_on_disk, monkeypatch, fail)
        assert (plugin.state, served) == (state, pages)

    @pytest.mark.parametrize('error', [None, RuntimeError('of a test')], ids=['slow', 'fails'])
    async def test_start_does_not_wait_for_the_search_for_the_older_interface(self, data_svc, plugin_on_disk, monkeypatch, caplog, error):
        """However long that takes and however it ends, the plugin is expanded once and has the pages of both hooks."""
        go_on, expanded, expand = threading.Event(), [], Plugin.expand

        def search(plugin):
            assert go_on.wait(TOO_LONG)
            if error:
                raise error
            return []

        async def note(plugin, services):
            expanded.append(plugin.name)
            await expand(plugin, services)
        monkeypatch.setattr(older_interface, 'find_uses', search)
        monkeypatch.setattr(Plugin, 'expand', note)
        monkeypatch.setitem(BaseWorld._app_configuration, 'main', dict(plugins=['slow']))
        plugin_on_disk('slow', **{'hook.py': SLOW_HOOK.format(fail=False)})
        app_svc, enabled = AppService(web.Application()), []
        await app_svc.load_plugins(['slow'])
        try:
            while not enabled:
                await asyncio.sleep(0.01)
                enabled = await data_svc.locate('plugins', dict(enabled=True))
            await app_svc.load_plugin_expansions(enabled)
        finally:
            go_on.set()
        await asyncio.wait(asyncio.all_tasks() - {asyncio.current_task()}, timeout=TOO_LONG)
        await data_svc.remove('plugins', dict(name='slow'))
        assert expanded == ['slow'] and enabled[0].state == 'on'
        assert sorted({route.resource.canonical for route in app_svc.plugin_routes}) == ['/plugin/slow/gui', '/plugin/slow/more']
        assert [record.getMessage() for record in caplog.records if 'older interface' in record.getMessage()] == (
            ['The search for the older interface in the slow plugin failed: RuntimeError: of a test'] if error else [])

    async def test_watcher_leaves_the_files_of_a_plugin_that_is_off(self, data_svc, monkeypatch, tmp_path):
        app_svc, plugin, rounds = AppService(None), Plugin(name='watched', enabled=True, data_dir=str(tmp_path)), []
        (tmp_path / 'abilities').mkdir()
        (tmp_path / 'abilities' / 'a.yml').write_text('')
        monkeypatch.setitem(BaseWorld._app_configuration, 'main', dict(ability_refresh=1000))
        monkeypatch.setattr(data_svc, 'load_ability_file', mock.AsyncMock())
        await data_svc.store(plugin)

        async def sleep(seconds):
            rounds.append(data_svc.load_ability_file.await_count)
            plugin.enabled = len(rounds) < 2
            if len(rounds) == 3:
                raise _StopWatcher
        with mock.patch('app.service.app_svc.asyncio.sleep', new=sleep):
            with pytest.raises(_StopWatcher):
                await app_svc.watch_ability_files()
        await data_svc.remove('plugins', dict(name='watched'))
        assert rounds[0] == 0 and rounds[1] == rounds[2] > 0

    async def test_shutdown_ends_a_plugin_change_first(self, monkeypatch):
        app_svc, order = AppService(None), []

        def note(name):
            async def step(*args, **kwargs):
                order.append(name)
            return step
        steps = ('_destroy_plugins', '_deregister_contacts', '_save_configurations', '_write_reports')
        for step in steps:
            monkeypatch.setattr(app_svc, step, note(step))
        services = {'plugin_svc': mock.Mock(close=note('close')), 'app_svc': app_svc,
                    **{name: mock.Mock(save_state=note(name)) for name in ('data_svc', 'knowledge_svc')}}
        monkeypatch.setattr(BaseService, '_services', services)
        await app_svc.teardown()
        assert order[0] == 'close' and set(steps) < set(order)


class TestJobsThatGoOn:
    """The search for silent agents and the watch over the ability files go on whatever happens in a round. Up to 5.3.0 the
    server saved any value for their pauses."""

    @pytest.fixture
    def start(self, monkeypatch, tmp_path, caplog):
        """Starts a job with a setting, in a folder with one new ability, and stops it at its fifth pause -> (its pauses, the
        ids of the abilities, the errors and warnings). The setting is `later` from the third pause on, if that is given. It
        is ... for a settings file that holds nothing."""
        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr(BaseService, '_services', {})
        monkeypatch.setattr(BaseWorld, '_unusable_settings', {})
        app_svc, data_svc, abilities = AppService(None), DataService(), tmp_path / 'data' / 'abilities'
        abilities.mkdir(parents=True)
        (abilities / 'new.yml').write_text('- {id: new, name: new, description: new, tactic: new, technique_id: new, technique_name: new, executors: []}')

        async def _start(job, value=30, later=None):
            pauses, settings = [], None if value is ... else dict.fromkeys(SECONDS, value)

            async def sleep(seconds):
                pauses.append(seconds)
                if later and len(pauses) == 3:
                    settings.update(dict.fromkeys(SECONDS, later))
                if len(pauses) == 5:
                    raise _StopWatcher
            monkeypatch.setattr(BaseWorld, '_app_configuration', dict.fromkeys(('main', 'agents'), settings))
            with mock.patch('app.service.app_svc.asyncio.sleep', new=sleep), pytest.raises(_StopWatcher):
                await getattr(app_svc, job)()
            logged = [record.getMessage() for record in caplog.records if record.levelno >= logging.WARNING and
                      record.name != 'asyncio']  # which also logs what other tests leave behind
            return pauses, [ability.ability_id for ability in data_svc.ram['abilities']], logged
        return _start

    @pytest.mark.parametrize('value, silent, trusted', [
        ('120', 170, True), ('120', 190, False), (120, 170, True), (120, 190, False), (0, 50, True), (0, 70, False),
        ('', 140, True), ('', 160, False), (None, 160, False), (-1, 140, True), (10 ** 400, 160, False), (..., 140, True), (..., 160, False)])
    async def test_an_agent_is_trusted_as_long_as_the_setting_says(self, start, value, silent, trusted):
        agent = Agent(paw='silent', sleep_max=60)
        agent.last_trusted_seen -= timedelta(seconds=silent)
        BaseService.get_service('data_svc').ram['agents'].append(agent)
        pauses, _, logged = await start('start_sniffer_untrusted_agents', value)
        usable = value in ('120', 120, 0)
        assert (bool(agent.trusted), pauses[0]) == (trusted, (int(value) if usable else SECONDS['untrusted_timer'][1]) + 1)
        assert sum('untrusted_timer' in line for line in logged) == (not usable)  # once, although each round asks for it

    async def test_an_agent_that_cannot_be_looked_at_does_not_shield_the_next(self, start):
        agents = [Agent(paw='odd'), Agent(paw='silent')]
        for agent in agents:
            agent.last_trusted_seen -= timedelta(days=1)
        agents[0].sleep_max = 'often'
        BaseService.get_service('data_svc').ram['agents'] += agents
        _, _, logged = await start('start_sniffer_untrusted_agents')
        assert [bool(agent.trusted) for agent in agents] == [True, False]
        assert logged and all('agent odd' in line and 'often' in line for line in logged)

    async def test_every_running_operation_learns_that_an_agent_has_gone_silent(self, start):
        """Also when one of them cannot be told."""
        agent = Agent(paw='silent')
        agent.last_trusted_seen -= timedelta(days=1)
        ram = BaseService.get_service('data_svc').ram
        ram['agents'].append(agent)
        running, finished = Operation.States.RUNNING.value, Operation.States.FINISHED.value
        operations = [Operation(id=name, name=name, agents=agents, state=state) for name, agents, state in (
            ('odd', [agent], running), ('other', [Agent(paw='other')], running), ('ended', [agent], finished), ('good', [agent], running))]
        operations[0].agents = None
        ram['operations'] += operations
        _, _, logged = await start('start_sniffer_untrusted_agents')
        assert not agent.trusted
        assert {operation.name: operation.untrusted_agents for operation in operations if operation.untrusted_agents} == {'good': {'silent'}}
        assert ['operation odd' in line and 'agent silent' in line for line in logged] == [True]

    async def test_the_next_search_comes_when_the_first_agent_can_be_too_silent(self, start):
        for seconds in (10, 50, 0):
            agent = Agent(paw='silent for %d' % seconds)
            agent.last_trusted_seen -= timedelta(seconds=seconds)
            BaseService.get_service('data_svc').ram['agents'].append(agent)
        pauses, _, _ = await start('start_sniffer_untrusted_agents', 90)
        assert pauses == pytest.approx([91, 15, 41, 15, 41], abs=5)

    @pytest.mark.parametrize('job, pauses', [('start_sniffer_untrusted_agents', [31, 15, 31, 15, 6]), ('watch_ability_files', [30, 30, 30, 5, 5])])
    async def test_a_setting_that_changes_counts_from_the_next_round_on(self, start, job, pauses):
        assert (await start(job, 30, later=5))[0] == pauses

    @pytest.mark.parametrize('value, pause', [('30', 30), (30, 30), *((value, SECONDS['ability_refresh'][1]) for value in ('', 'often', None, 0, -1, 10 ** 400))])
    async def test_the_ability_files_are_read_as_often_as_the_setting_says(self, start, value, pause):
        pauses, abilities, logged = await start('watch_ability_files', value)
        assert (set(pauses), abilities) == ({pause}, ['new'])
        assert sum('ability_refresh' in line for line in logged) == (pause != 30)

    async def test_a_file_that_cannot_be_looked_at_is_left_out(self, start):
        for name, target in (('a.yml', 'a.yml'), ('b.yml', 'new.yml/b.yml'), ('c.yml', 'nowhere')):
            Path('data/abilities', name).symlink_to(target)
        assert (await start('watch_ability_files'))[1:] == (['new'], [])

    async def test_a_changed_file_gives_the_same_ability_as_a_start(self, start, monkeypatch):
        """Also one that says little about it."""
        path, running = Path('data/abilities/new.yml'), BaseService.get_service('data_svc')
        await start('watch_ability_files')
        before = running.ram['abilities'][0].display
        path.write_text('- {id: new, executors: []}')
        await start('watch_ability_files')
        started = DataService()
        monkeypatch.setitem(BaseService._services, 'file_svc', mock.Mock(special_payloads={}))
        await started.load_ability_file(str(path), BaseWorld.Access.APP)
        await started._verify_abilities()
        assert [ability.display for ability in running.ram['abilities']] == [ability.display for ability in started.ram['abilities']] != [before]

    @pytest.mark.parametrize('job', ['start_sniffer_untrusted_agents', 'watch_ability_files'])
    async def test_an_error_in_a_round_is_logged_and_the_next_round_comes(self, start, monkeypatch, job):
        locate = mock.AsyncMock(side_effect=[OSError('mock error'), [], [], [], []])
        monkeypatch.setattr(BaseService.get_service('data_svc'), 'locate', locate)
        _, _, logged = await start(job)
        assert locate.await_count >= 2
        assert ["it goes on: OSError('mock error')" in line for line in logged] == [True]

    def test_the_pauses_are_those_of_the_shipped_settings(self):
        conf = Path(__file__).parents[2] / 'conf'
        shipped = {**BaseWorld.strip_yml(conf / 'default.yml')[0], **BaseWorld.strip_yml(conf / 'agents.yml')[0]}
        assert {name: seconds for name, (_, seconds) in SECONDS.items()} == {name: shipped[name] for name in SECONDS}


class TestChangedAbilityFiles:
    """The server loads ability files again that have changed. Others get their turn meanwhile, and can change something, too."""

    REFRESH = 60

    @pytest.fixture
    def folder(self, monkeypatch, tmp_path):
        """The abilities of a plugin, with a clock that only a test moves."""
        clock = SimpleNamespace(now=time.time())
        monkeypatch.setattr('app.service.app_svc.time', SimpleNamespace(time=lambda: clock.now, monotonic=lambda: clock.now))
        monkeypatch.chdir(tmp_path)
        abilities = tmp_path / 'watched' / 'abilities'
        abilities.mkdir(parents=True)

        def write(name, ability_id):
            path = abilities / name
            path.write_text('- {id: %s, name: %s, tactic: discovery}' % (ability_id, ability_id))
            os.utime(path, (clock.now, clock.now))
        return SimpleNamespace(clock=clock, write=write, delete=lambda name: (abilities / name).unlink(),
                               plugin=Plugin(name='watched', enabled=True, data_dir=str(abilities.parent)))

    async def _watch(self, monkeypatch, folder, rounds, seconds, meanwhile=None):
        """Runs some rounds -> the ids of the stored abilities after each. To read a file takes some seconds. In the first one
        `meanwhile` is called."""
        monkeypatch.setattr(BaseService, '_services', {})
        monkeypatch.setitem(BaseWorld._app_configuration, 'main', dict(ability_refresh=self.REFRESH))
        app_svc, data_svc, stored, left, real_sleep = AppService(None), DataService(), [], [meanwhile] if meanwhile else [], asyncio.sleep
        await data_svc.store(folder.plugin)

        async def read(*args):
            abilities = await DataService.read_ability_file(data_svc, *args)
            folder.clock.now += seconds
            if left:
                left.pop()(folder)
            return abilities

        async def sleep(wait):
            stored.append(sorted(ability.ability_id for ability in data_svc.ram['abilities']))
            if len(stored) > rounds:
                raise _StopWatcher
            folder.clock.now += wait
            await real_sleep(0)

        monkeypatch.setattr(data_svc, 'read_ability_file', read)
        folder.clock.now -= 1  # the first wait began before the files were written
        with mock.patch('app.service.app_svc.asyncio.sleep', new=sleep), pytest.raises(_StopWatcher):
            await app_svc.watch_ability_files()
        return stored[1:]

    @pytest.mark.parametrize('meanwhile, stored', [
        (lambda folder: None, [['old'], ['old']]),
        (lambda folder: folder.write('a.yml', 'new'), [[], ['new']]),
        (lambda folder: folder.delete('a.yml'), [[], []]),
        (lambda folder: setattr(folder.plugin, 'enabled', False), [[], []]),
    ], ids=['nothing', 'changed', 'deleted', 'plugin turned off'])
    async def test_what_happens_while_a_file_is_read(self, monkeypatch, folder, meanwhile, stored):
        folder.write('a.yml', 'old')
        assert await self._watch(monkeypatch, folder, 2, 5, meanwhile) == stored

    async def test_a_round_that_takes_longer_than_the_time_between_two(self, monkeypatch, folder):
        """Each file is loaded, also one that is new in a folder that was looked at before."""
        names = ['a', 'b', 'c']
        for name in names:
            folder.write(name + '.yml', name)
        stored = await self._watch(monkeypatch, folder, 2, self.REFRESH, lambda folder: folder.write('d.yml', 'd'))
        assert stored == [names, [*names, 'd']]


class TestScheduleTimes:
    """A schedule starts one operation for each of its times, also when the server starts again in between."""

    @pytest.fixture
    def run_at(self, monkeypatch, stop_scheduler):
        """Runs one pass of the scheduler at each time, in a server that has just started again -> the times at which an
        operation started. A time is in UTC, the local time is that of New York."""
        started = []

        class Clock(datetime):
            time = None

            @classmethod
            def now(cls, tz=None):
                return datetime.fromtimestamp(cls.time.timestamp(), tz)

        async def run(operation, _services):
            started.append(Clock.time.strftime('%H:%M:%S'))

        async def _run_at(cron, *times):
            schedule = Schedule(schedule=cron, task=Operation(name='scheduled'))
            for when in times:
                Clock.time = datetime.fromisoformat(when + '+00:00')
                data_svc = DataService()
                await data_svc.store(pickle.loads(pickle.dumps(schedule)))
                with pytest.raises(stop_scheduler):
                    await AppService(None).run_scheduler()
                (schedule,) = await data_svc.locate('schedules')
                await asyncio.gather(*(asyncio.all_tasks() - {asyncio.current_task()}))
            return started

        with monkeypatch.context() as patch:
            patch.setattr(BaseService, '_services', {})
            patch.setenv('TZ', 'America/New_York')
            time.tzset()
            patch.setattr('app.service.app_svc.datetime', Clock)
            patch.setattr('app.service.app_svc.asyncio.sleep', mock.AsyncMock(side_effect=stop_scheduler))
            patch.setattr(Operation, 'update_operation_agents', mock.AsyncMock())
            patch.setattr(Operation, 'run', run)
            yield _run_at
        time.tzset()

    async def test_once_for_each_time(self, run_at):
        assert await run_at('* * * * *', '2026-07-01T10:00:01', '2026-07-01T10:00:20', '2026-07-01T10:00:59', '2026-07-01T10:01:00.5',
                            '2026-07-01T10:01:30', '2026-07-01T11:01:30') == ['10:00:01', '10:01:00', '11:01:30']

    async def test_not_at_other_times(self, run_at):
        assert await run_at('0 6 * * *', '2026-07-01T09:59:30', '2026-07-01T10:00:30', '2026-07-01T10:01:30') == ['10:00:30']

    async def test_in_both_hours_when_the_clock_goes_back(self, run_at):
        """In New York it is 01:05 twice on this day."""
        assert await run_at('5 * * * *', '2026-11-01T05:05:10', '2026-11-01T05:05:40', '2026-11-01T06:05:10', '2026-11-01T06:05:40') == \
            ['05:05:10', '06:05:10']


class TestConstruction:
    """Checks that AppService can be built where no event loop is running."""

    def test_builds_in_a_thread_with_no_event_loop(self):
        """AppService builds in a worker thread that has no event loop."""
        with ThreadPoolExecutor(max_workers=1) as executor:
            svc = executor.submit(AppService, None).result()
        assert isinstance(svc, AppService)


async def _fail():
    raise OSError('mock error')


async def _hang():
    await asyncio.Event().wait()


def _log_a_leftover():
    """Log an error as asyncio does for a task that another test left behind. Python cleans up such a task at any time, so
    also in the middle of a test that has nothing to do with it."""
    logging.getLogger('asyncio').error('Task was destroyed but it is pending!')


@pytest.fixture
def stopped_server(tmp_path, monkeypatch, caplog, init_base_world):
    """Starts and stops the services that save something, in a new folder each time. Returns the files that are there
    after it, what the stop returned and the errors that these services logged."""
    async def _stopped_server(blocked=None, settings=None):
        folder = tmp_path / str(len(list(tmp_path.iterdir())))
        for name in ('conf', 'data'):
            (folder / name).mkdir(parents=True)
        for name in ('agents', 'payloads'):
            (folder / 'conf' / name).with_suffix('.yml').write_text('old content')
        if blocked:
            (folder / blocked).unlink(missing_ok=True)
            (folder / blocked).mkdir(parents=True)  # a folder in its place, so that nobody can write the file
        config = {name: dict(content) for name, content in BaseWorld._app_configuration.items()}
        config['main'].update(exfil_dir='exfil', reports_dir='reports')
        config.update(settings or {})
        monkeypatch.chdir(folder)
        monkeypatch.setattr(BaseWorld, '_app_configuration', config)
        monkeypatch.setattr(BaseService, '_services', {})
        app_svc, data_svc = AppService(None), DataService()
        for service in (ContactService, KnowledgeService, FileSvc):
            service()
        for name in ('one', 'two'):
            operation = Operation(id=name, name=name, adversary=Adversary(name=name), planner=Planner(name=name))
            operation.objective = Objective(name=name)
            operation.set_start_details()
            await data_svc.store(operation)
        caplog.clear()
        _log_a_leftover()
        saved = await app_svc.teardown()
        files = {path.relative_to(folder).as_posix() for path in folder.rglob('*') if path.is_file()}
        return SimpleNamespace(files=files, saved=saved, read=lambda name: (folder / name).read_text(),
                               errors=[record.getMessage() for record in caplog.records if record.levelno >= logging.ERROR and
                                       record.name in BaseService._services])
    return _stopped_server


class TestTeardown:
    @pytest.mark.parametrize('bad_stop', [_fail, _hang])
    async def test_state_is_saved_whatever_a_contact_does(self, monkeypatch, app_svc, bad_stop):
        """teardown saves the objects and the facts when a contact cannot be stopped."""
        monkeypatch.setattr('app.service.contact_svc.STOP_TIMEOUT', 0.2, raising=False)
        contact_svc = ContactService()
        contact_svc.contacts = [mock.Mock(stop=bad_stop)]
        data_svc = mock.Mock(locate=mock.AsyncMock(return_value=[]), save_state=mock.AsyncMock())
        knowledge_svc = mock.Mock(save_state=mock.AsyncMock())
        with mock.patch.dict(app_svc._services, contact_svc=contact_svc, data_svc=data_svc, knowledge_svc=knowledge_svc), \
                mock.patch.object(app_svc, '_save_configurations', mock.AsyncMock()) as save_configurations, \
                mock.patch.object(app_svc, '_write_reports', mock.AsyncMock()):
            await asyncio.wait_for(app_svc.teardown(), timeout=TOO_LONG)

        for save in (save_configurations, data_svc.save_state, knowledge_svc.save_state):
            save.assert_awaited_once()

    @pytest.mark.parametrize('error', [OSError('mock error'), asyncio.CancelledError(), None], ids=['fails', 'is-cancelled', 'never-ends'])
    async def test_state_is_saved_whatever_a_plugin_does(self, monkeypatch, caplog, app_svc, error):
        """teardown stops the other plugins and saves the objects and the facts when a plugin fails to stop, waits for
        a task that it cancelled, or never ends."""
        async def destroy(_services):
            if error:
                raise error
            await _hang()

        monkeypatch.setattr('app.service.app_svc.PLUGIN_STOP_TIMEOUT', 0.2, raising=False)
        hooks = dict(broken=destroy, working=mock.AsyncMock())
        monkeypatch.setattr(Plugin, '_load_module', lambda plugin: SimpleNamespace(destroy=hooks[plugin.name]))
        plugins = [Plugin(name=name, enabled=True) for name in hooks]
        data_svc = mock.Mock(locate=mock.AsyncMock(return_value=plugins), save_state=mock.AsyncMock())
        knowledge_svc = mock.Mock(save_state=mock.AsyncMock())
        contact_svc = mock.Mock(deregister_contacts=mock.AsyncMock())
        with mock.patch.dict(app_svc._services, contact_svc=contact_svc, data_svc=data_svc, knowledge_svc=knowledge_svc), \
                mock.patch.object(app_svc, '_save_configurations', mock.AsyncMock()) as save_configurations, \
                mock.patch.object(app_svc, '_write_reports', mock.AsyncMock()):
            await asyncio.wait({asyncio.ensure_future(app_svc.teardown())}, timeout=TOO_LONG)

        for step in (hooks['working'], contact_svc.deregister_contacts, save_configurations, data_svc.save_state,
                     knowledge_svc.save_state):
            step.assert_awaited_once()
        assert any('broken' in record.getMessage() for record in caplog.records if record.levelno == logging.ERROR)

    async def test_a_settings_file_that_cannot_be_written_changes_nothing_else(self, stopped_server):
        """The other settings and the state are saved, and a file whose new content cannot be made keeps the old one."""
        before = await stopped_server()
        after = await stopped_server(blocked='conf/agents.yml', settings=dict(payloads=dict(broken=(n for n in ()))))
        assert before.files - after.files == {'conf/agents.yml'}
        assert after.read('conf/payloads.yml') == 'old content'
        assert {'data/object_store', 'data/fact_store'} <= after.files
        for name in ('conf/agents.yml', 'conf/payloads.yml'):
            assert any(name in text for text in after.errors)


def _steps_of_a_stop():
    """What AppService.teardown calls, read from its code: {call: (the code of the object it belongs to, its name)}."""
    code = ast.walk(ast.parse(textwrap.dedent(inspect.getsource(AppService.teardown))))
    calls = [node.value.func for node in code if isinstance(node, (ast.Await, ast.Expr)) and isinstance(node.value, ast.Call)]
    return {ast.unparse(call): (ast.unparse(call.value), call.attr) for call in calls
            if not ast.unparse(call).startswith('self.log.')}


STEPS_OF_A_STOP = _steps_of_a_stop()


class _AnyService(dict):
    """Has a stand-in for each service that is asked for."""

    def get(self, name, default=None):
        return self.setdefault(name, mock.Mock())


class TestAStopLosesNothingElse:
    """One part of a stop that fails takes no other part with it. The parts are the steps of AppService.teardown, read
    from its code, and the files that a stop writes, found in the folder of a stopped server."""

    def test_steps_are_found(self):
        assert len(STEPS_OF_A_STOP) >= 6, STEPS_OF_A_STOP

    @pytest.mark.parametrize('error', [OSError('no space in [/data]'), asyncio.CancelledError(), KeyboardInterrupt(), SystemExit(1)],
                             ids=lambda error: type(error).__name__)
    @pytest.mark.parametrize('name', STEPS_OF_A_STOP)
    async def test_the_other_steps_run(self, monkeypatch, caplog, app_svc, name, error):
        """Each step in turn ends with an error, as if it was cancelled, on Ctrl+C or with exit(). teardown tells if it was one that saves."""
        def run_step(step):
            steps.append(step)
            if step == name:
                raise error
            return asyncio.sleep(0)

        steps, saved, came_out = [], None, None
        monkeypatch.setattr(BaseService, '_services', _AnyService())
        for step, (owner, method) in STEPS_OF_A_STOP.items():
            setattr(eval(owner, dict(self=app_svc)), method, lambda *args, _step=step, **kwargs: run_step(_step))
        console = RichHandler(markup=True, console=mock.Mock())  # as server.py logs
        app_svc.log.addHandler(console)
        _log_a_leftover()
        try:
            saved = await app_svc.teardown()
        except (KeyboardInterrupt, SystemExit, asyncio.CancelledError) as e:  # would end the run of the tests
            came_out = e
        finally:
            app_svc.log.removeHandler(console)
        assert sorted(steps) == sorted(STEPS_OF_A_STOP)
        assert came_out is None
        assert saved == ('save' not in name)
        errors = [record.getMessage() for record in caplog.records if record.levelno == logging.ERROR and
                  record.name == app_svc.log.name]  # asyncio also logs what other tests leave behind
        assert len(errors) == 1 and '%s: %s' % (type(error).__name__, error) in errors[0]

    async def test_the_other_files_are_written(self, stopped_server):
        """Each file that a stop writes in turn cannot be written. The log names it, and teardown tells if it is not only a report."""
        stop = await stopped_server()
        assert len(stop.files) >= 8, stop.files
        assert stop.errors == [] and stop.saved
        problems = {}
        for name in stop.files:
            after = await stopped_server(blocked=name)
            missing = stop.files - after.files - {name}
            if missing or after.saved != name.startswith('exfil/') or not any(name.split('/')[-1] in text for text in after.errors):
                problems[name] = dict(missing=missing, saved=after.saved, errors=after.errors)
        assert problems == {}


class TestUntrustedAgentSniffer:
    async def test_stale_agent_is_marked_untrusted_with_a_boolean(self, init_base_world, app_svc, data_svc):
        agent = Agent(paw='stale-agent', sleep_min=1, sleep_max=1, watchdog=0)
        agent.last_trusted_seen = datetime.now(timezone.utc) - timedelta(days=1)
        await data_svc.store(agent)
        # first sleep returns, the second one ends the endless sniffer loop
        sleep = mock.AsyncMock(side_effect=[None, asyncio.CancelledError()])
        try:
            with mock.patch('app.service.app_svc.asyncio.sleep', new=sleep):
                with pytest.raises(asyncio.CancelledError):
                    await app_svc.start_sniffer_untrusted_agents()
        finally:
            await data_svc.remove('agents', dict(paw=agent.paw))
        assert agent.trusted is False
        assert AgentSchema().dump(agent)['trusted'] is False
