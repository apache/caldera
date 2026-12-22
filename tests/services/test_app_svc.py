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

import asyncio
from concurrent.futures import ThreadPoolExecutor
from unittest import mock

import pytest

from app.objects.c_adversary import Adversary
from app.objects.c_operation import Operation
from app.objects.c_planner import Planner
from app.objects.c_schedule import Schedule
from app.objects.c_source import Source
from app.service.app_svc import AppService
from app.service.contact_svc import ContactService
from app.utility.base_service import BaseService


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
        assert scheduled.planner.module == 'app.planners.atomic'
        assert scheduled.source.name == 'scheduled source'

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
            await asyncio.wait_for(app_svc.teardown(), timeout=5)

        for save in (save_configurations, data_svc.save_state, knowledge_svc.save_state):
            save.assert_awaited_once()
