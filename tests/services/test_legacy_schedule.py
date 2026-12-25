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

"""Tests for schedules made through the legacy PUT /api/rest index 'schedule' (RestService.create_schedule), which
stored a datetime.time before 5.4.0, and for the scheduler (AppService.run_scheduler), which must skip a schedule
it cannot run (a time of day is converted to cron) and keep running the others."""
import asyncio
from datetime import datetime, time, timezone
from unittest import mock
from unittest.mock import MagicMock

import croniter
import pytest
from aiohttp import web

from app.objects.c_operation import Operation
from app.objects.c_planner import Planner
from app.objects.c_schedule import Schedule
from app.objects.c_source import Source
from app.utility.base_service import BaseService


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

    def test_bad_schedules_do_not_stop_the_scheduler(self, event_loop, data_svc, build_app_svc_before_loop,
                                                     stop_scheduler):
        svc, construction_loop = build_app_svc_before_loop(event_loop)
        svc.log = MagicMock()
        hour = (datetime.now(timezone.utc).hour + 12) % 24   # a time of day that is not due while the test runs
        # stored before 5.4.0 by the legacy PUT: a datetime.time, which croniter cannot read
        legacy = Schedule(schedule=time(hour, 7), task=Operation(name='ls-legacy'), id='ls-legacy')
        no_task = Schedule(schedule='* * * * *', task=None, id='ls-no-task')     # cannot be copied into a run
        not_text = Schedule(schedule=12345, task=Operation(name='ls-int'), id='ls-int')
        now = datetime.now()   # the good one is due all day, and croniter reads this form only through Schedule.cron
        good = Schedule(schedule='* * * * {0}-{0}#{1}'.format(now.isoweekday(), (now.day + 6) // 7), task=Operation(name='ls-good'), id='ls-good')
        minute = (datetime.now().minute + 30) % 60
        not_due = Schedule(schedule=f'0{minute}-{minute} * * * *', task=Operation(name='ls-not-due'), id='ls-not-due')   # one minute an hour
        schedules = (legacy, no_task, not_text, not_due, good)   # the valid one comes after the bad ones
        for s in schedules:
            event_loop.run_until_complete(data_svc.store(s))
        started = []

        async def fake_run(op, services):
            started.append(op)

        async def no_agents(op, services):
            op.agents = []

        async def next_minute(_seconds):
            if sleep.await_count == 2:   # two full passes, then stop
                raise stop_scheduler
            good.last_run = None   # both passes are in the same minute, for which it runs once

        sleep = mock.AsyncMock(side_effect=next_minute)
        try:
            with mock.patch.object(Operation, 'run', fake_run), \
                    mock.patch.object(Operation, 'update_operation_agents', no_agents):
                with mock.patch('app.service.app_svc.asyncio.sleep', new=sleep):
                    with pytest.raises(stop_scheduler):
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
        assert legacy.utc_time == time(hour, 7) and croniter.croniter.is_valid(legacy.schedule)
        logged = ' '.join(str(c) for c in svc.log.error.call_args_list + svc.log.warning.call_args_list)
        assert 'ls-no-task' in logged and 'ls-int' in logged


class TestLegacyScheduleAccess:
    """A schedule made through the legacy PUT is owned by the caller's access, as one made through v2 is."""

    async def test_legacy_schedule_is_owned_by_the_caller(self, api_v2_client):
        data_svc = BaseService.get_service('data_svc')
        await data_svc.store(Planner(name='atomic', planner_id='lsa-atomic', module='app.planners.atomic', params={},
                                     description='atomic'))
        await data_svc.store(Source(id='lsa-basic', name='basic', facts=[]))
        keys = dict(red={'KEY': 'ADMIN123'}, blue={'KEY': 'BLUEADMIN123'})
        before = {s.id for s in await data_svc.locate('schedules')}

        async def listed(caller):
            resp = await api_v2_client.get('/api/v2/schedules', headers=keys[caller])
            return {s['id'] for s in await resp.json()}

        try:
            resp = await api_v2_client.put('/api/rest', headers=keys['blue'], json=dict(
                index='schedule', schedule=dict(hour=3, minute=4), operation=dict(name='lsa-op')))
            assert resp.status == 200
            new = [s for s in await data_svc.locate('schedules') if s.id not in before]
            assert len(new) == 1
            schedule = new[0]
            assert schedule.access == BaseService.Access.BLUE and schedule.task.access == BaseService.Access.BLUE

            # another access neither lists, changes nor deletes it
            assert schedule.id not in await listed('red')
            resp = await api_v2_client.patch('/api/v2/schedules/%s' % schedule.id, headers=keys['red'],
                                             json=dict(schedule='5 5 * * *'))
            assert resp.status == 404 and schedule.schedule == '4 3 * * *'
            resp = await api_v2_client.delete('/api/v2/schedules/%s' % schedule.id, headers=keys['red'])
            assert resp.status == 404 and await data_svc.locate('schedules', match=dict(id=schedule.id))

            # the owner lists, changes and deletes it
            assert schedule.id in await listed('blue')
            resp = await api_v2_client.patch('/api/v2/schedules/%s' % schedule.id, headers=keys['blue'],
                                             json=dict(schedule='5 5 * * *'))
            assert resp.status == 200 and schedule.schedule == '5 5 * * *'
            resp = await api_v2_client.delete('/api/v2/schedules/%s' % schedule.id, headers=keys['blue'])
            assert resp.status == 204 and not await data_svc.locate('schedules', match=dict(id=schedule.id))
        finally:
            for s in await data_svc.locate('schedules'):
                if s.id not in before:
                    await data_svc.remove('schedules', dict(id=s.id))
            await data_svc.remove('planners', dict(planner_id='lsa-atomic'))
            await data_svc.remove('sources', dict(id='lsa-basic'))
