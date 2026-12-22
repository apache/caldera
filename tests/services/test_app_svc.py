import asyncio
from concurrent.futures import ThreadPoolExecutor
from unittest import mock

import pytest
from aiohttp import web

from app.objects.c_adversary import Adversary
from app.objects.c_operation import Operation
from app.objects.c_planner import Planner
from app.objects.c_plugin import Plugin
from app.objects.c_schedule import Schedule
from app.objects.c_source import Source
from app.service.app_svc import AppService
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld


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


class _StopWatcher(Exception):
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
        adversary.atomic_ordering.append('ability of a plugin that is turned on later')
        assert scheduled.adversary.atomic_ordering == ['sched-ability']
        assert scheduled.planner.module == 'app.planners.atomic'
        assert scheduled.source.name == 'scheduled source'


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


class TestConstruction:
    def test_builds_in_a_thread_with_no_event_loop(self):
        with ThreadPoolExecutor(max_workers=1) as executor:
            svc = executor.submit(AppService, None).result()
        assert isinstance(svc, AppService)
