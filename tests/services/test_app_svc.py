import asyncio
from concurrent.futures import ThreadPoolExecutor
from unittest import mock

import pytest

from app.objects.c_adversary import Adversary
from app.objects.c_operation import Operation
from app.objects.c_planner import Planner
from app.objects.c_schedule import Schedule
from app.objects.c_source import Source
from app.objects.secondclass.c_link import Link
from app.service.app_svc import AppService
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


class _StopScheduler(Exception):
    pass


def _build_app_svc_before_loop(running_loop):
    """Construct AppService the way server.py does: before run_tasks() creates the loop that runs it."""
    construction_loop = asyncio.new_event_loop()
    asyncio.set_event_loop(construction_loop)
    try:
        svc = AppService(None)
    finally:
        asyncio.set_event_loop(running_loop)
    return svc, construction_loop


def _started_by_resume(running_loop, svc, during_wait):
    started = []

    async def fake_run(op, services):
        started.append(op.id)

    with mock.patch.object(Operation, 'run', fake_run):
        with mock.patch('app.service.app_svc.asyncio.sleep', new=during_wait):
            running_loop.run_until_complete(svc.resume_operations())
        running_loop.run_until_complete(asyncio.sleep(0))
    return started


class TestOperationStartup:
    def test_resume_operations_starts_on_running_loop(self, event_loop, data_svc):
        svc, construction_loop = _build_app_svc_before_loop(event_loop)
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

    def test_resume_operations_finishes_links_whose_output_was_being_parsed(self, event_loop, data_svc):
        svc, construction_loop = _build_app_svc_before_loop(event_loop)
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

    def test_resume_operations_leaves_an_operation_created_during_the_wait(self, event_loop, data_svc):
        svc, construction_loop = _build_app_svc_before_loop(event_loop)
        restored = Operation(name='restored', id='restored-op')
        created = Operation(name='created during the wait', id='created-during-the-wait-op')
        event_loop.run_until_complete(data_svc.store(restored))

        async def create_an_operation(_seconds):
            await data_svc.store(created)

        try:
            started = _started_by_resume(event_loop, svc, during_wait=create_an_operation)
        finally:
            construction_loop.close()
            for operation in (restored, created):
                event_loop.run_until_complete(data_svc.remove('operations', dict(id=operation.id)))
        assert restored.id in started
        assert created.id not in started

    def test_resume_operations_leaves_an_operation_finished_during_the_wait(self, event_loop, data_svc):
        svc, construction_loop = _build_app_svc_before_loop(event_loop)
        restored = Operation(name='restored', id='finished-during-the-wait-op')
        event_loop.run_until_complete(data_svc.store(restored))

        async def finish_the_operation(_seconds):
            restored.finish = restored.get_current_timestamp()

        try:
            started = _started_by_resume(event_loop, svc, during_wait=finish_the_operation)
        finally:
            construction_loop.close()
            event_loop.run_until_complete(data_svc.remove('operations', dict(id=restored.id)))
        assert restored.id not in started

    def test_resume_operations_leaves_an_operation_deleted_during_the_wait(self, event_loop, data_svc):
        svc, construction_loop = _build_app_svc_before_loop(event_loop)
        restored = Operation(name='restored', id='deleted-during-the-wait-op')
        event_loop.run_until_complete(data_svc.store(restored))

        async def delete_the_operation(_seconds):
            await data_svc.remove('operations', dict(id=restored.id))

        try:
            started = _started_by_resume(event_loop, svc, during_wait=delete_the_operation)
        finally:
            construction_loop.close()
        assert restored.id not in started

    def test_scheduled_operation_uses_stored_objects_and_running_loop(self, event_loop, data_svc):
        svc, construction_loop = _build_app_svc_before_loop(event_loop)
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
                with mock.patch('app.service.app_svc.asyncio.sleep', new=mock.AsyncMock(side_effect=_StopScheduler)):
                    with pytest.raises(_StopScheduler):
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

    @pytest.mark.parametrize('supports_steps', [True, False])
    def test_scheduled_operation_with_steps_gets_its_own_profile_or_does_not_start(self, event_loop, data_svc, supports_steps):
        svc, construction_loop = _build_app_svc_before_loop(event_loop)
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
                with mock.patch('app.service.app_svc.asyncio.sleep', new=mock.AsyncMock(side_effect=_StopScheduler)):
                    with pytest.raises(_StopScheduler):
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


class TestConstruction:
    def test_builds_in_a_thread_with_no_event_loop(self):
        with ThreadPoolExecutor(max_workers=1) as executor:
            svc = executor.submit(AppService, None).result()
        assert isinstance(svc, AppService)
