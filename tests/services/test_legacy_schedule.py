# Tests for schedules made through the legacy PUT /api/rest index 'schedule' (RestService.create_schedule), which
# stored a datetime.time before 5.4.0, and for the scheduler (AppService.run_scheduler), which must skip a schedule
# it cannot run (a time of day is converted to cron) and keep running the others.
import asyncio
from datetime import datetime, time
from unittest import mock
from unittest.mock import MagicMock

import croniter
import pytest
from aiohttp import web

from tests.services.test_app_svc import _StopScheduler, _build_app_svc_before_loop
from tests.services.test_rest_svc import setup_rest_svc_test  # noqa: F401  (reuse fixture)

from app.objects.c_operation import Operation
from app.objects.c_planner import Planner
from app.objects.c_schedule import Schedule
from app.objects.c_source import Source


@pytest.mark.usefixtures("setup_rest_svc_test")
class TestLegacyScheduleCreate:

    def test_stores_a_daily_cron_and_refuses_a_bad_time(self, event_loop, rest_svc, data_svc, app_svc, file_svc):
        svc = rest_svc(event_loop)
        for name, s in (('app_svc', app_svc), ('data_svc', data_svc), ('file_svc', file_svc)):
            svc.add_service(name, s)
        event_loop.run_until_complete(data_svc.store(
            Planner(name='atomic', planner_id='ls-atomic', module='app.planners.atomic', params={},
                    description='atomic')))
        event_loop.run_until_complete(data_svc.store(Source(id='ls-basic', name='basic', facts=[])))
        access = dict(access=(svc.Access.RED, svc.Access.APP))

        def schedule_ids():
            return {s.id for s in event_loop.run_until_complete(data_svc.locate('schedules'))}

        def create(when):
            event_loop.run_until_complete(svc.create_schedule(access, dict(operation=dict(name='ls-op'),
                                                                           schedule=when)))

        before = schedule_ids()
        create(dict(hour=3, minute=4))
        new = schedule_ids() - before
        try:
            assert len(new) == 1
            stored = event_loop.run_until_complete(data_svc.locate('schedules', match=dict(id=new.pop())))[0]
            assert stored.schedule == '4 3 * * *' and croniter.croniter.is_valid(stored.schedule)
            assert stored.task.name == 'ls-op' and stored.task.access == svc.Access.RED
            for bad in (dict(hour=24, minute=0), dict(hour=3, minute=60), dict(hour=-1, minute=0),
                        dict(hour='3', minute=4), dict(hour=3.0, minute=4), dict(hour=True, minute=0),
                        dict(hour=3), None, '03:04'):
                with pytest.raises(web.HTTPBadRequest):
                    create(bad)
            assert schedule_ids() == before | {stored.id}   # nothing stored for a refused time
        finally:
            for sid in schedule_ids() - before:
                event_loop.run_until_complete(data_svc.remove('schedules', dict(id=sid)))
            event_loop.run_until_complete(data_svc.remove('planners', dict(planner_id='ls-atomic')))
            event_loop.run_until_complete(data_svc.remove('sources', dict(id='ls-basic')))


class TestSchedulerSkipsBadSchedules:

    def test_bad_schedules_do_not_stop_the_scheduler(self, event_loop, data_svc):
        svc, construction_loop = _build_app_svc_before_loop(event_loop)
        svc.log = MagicMock()
        hour = (datetime.now().hour + 12) % 24   # a time of day that is not due while the test runs
        # stored before 5.4.0 by the legacy PUT: a datetime.time, which croniter cannot read
        legacy = Schedule(schedule=time(hour, 7), task=Operation(name='ls-legacy'), id='ls-legacy')
        no_task = Schedule(schedule='* * * * *', task=None, id='ls-no-task')     # cannot be copied into a run
        not_text = Schedule(schedule=12345, task=Operation(name='ls-int'), id='ls-int')
        good = Schedule(schedule='* * * * *', task=Operation(name='ls-good'), id='ls-good')
        schedules = (legacy, no_task, not_text, good)   # the valid one comes after the bad ones
        for s in schedules:
            event_loop.run_until_complete(data_svc.store(s))
        started = []

        async def fake_run(op, services):
            started.append(op)

        async def no_agents(op, services):
            op.agents = []

        sleep = mock.AsyncMock(side_effect=[None, _StopScheduler])   # two full passes, then stop
        try:
            with mock.patch.object(Operation, 'run', fake_run), \
                    mock.patch.object(Operation, 'update_operation_agents', no_agents):
                with mock.patch('app.service.app_svc.asyncio.sleep', new=sleep):
                    with pytest.raises(_StopScheduler):
                        event_loop.run_until_complete(svc.run_scheduler())
                event_loop.run_until_complete(asyncio.sleep(0))
        finally:
            construction_loop.close()
            for s in schedules:
                event_loop.run_until_complete(data_svc.remove('schedules', dict(id=s.id)))
            for op in started:
                event_loop.run_until_complete(data_svc.remove('operations', dict(id=op.id)))
        assert sleep.await_count == 2   # the scheduler finished both passes
        assert [op.name.split(' (')[0] for op in started if op.name.startswith('ls-')] == ['ls-good', 'ls-good']
        assert legacy.schedule == '07 %02d * * *' % hour and croniter.croniter.is_valid(legacy.schedule)
        logged = ' '.join(str(c) for c in svc.log.error.call_args_list + svc.log.warning.call_args_list)
        assert 'ls-no-task' in logged and 'ls-int' in logged
