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

"""Tests for the times at which schedules start operations. Each test runs the scheduler for hours or days on clocks that only go
on when the scheduler waits or is made to be busy, so nothing here takes long."""
import asyncio
import itertools
import pickle
import random
import time as real_time
from datetime import datetime, time, timedelta, timezone
from types import SimpleNamespace
from unittest import mock
from zoneinfo import ZoneInfo

import pytest

from app.objects.c_operation import Operation
from app.objects.c_schedule import Schedule
from app.service.app_svc import AppService
from app.service.data_svc import DataService
from app.utility.base_service import BaseService

MINUTE = timedelta(minutes=1)
# cron line -> whether a minute of local time is one of its times, worked out without the library that the scheduler uses
LINES = {
    '* * * * *': lambda t: True,
    '*/7 * * * *': lambda t: t.minute % 7 == 0,
    '5 * * * *': lambda t: t.minute == 5,
    '30 1 * * *': lambda t: (t.hour, t.minute) == (1, 30),
    '59 1 * * *': lambda t: (t.hour, t.minute) == (1, 59),
    '0 3 * * *': lambda t: (t.hour, t.minute) == (3, 0),
    '0 2-5 * * 0': lambda t: 2 <= t.hour <= 5 and t.minute == 0 and t.isoweekday() == 7,
    '10,20 4 1 11 *': lambda t: (t.month, t.day, t.hour) == (11, 1, 4) and t.minute in (10, 20),
}
ZONES = ('UTC', 'America/New_York', 'Europe/Berlin', 'Asia/Kolkata', 'Australia/Lord_Howe')  # the last one changes by half an hour
# around these times, in UTC, the clocks of the zone go forward or back; the zones that have none use those of New York
CHANGES = {
    'America/New_York': ('2026-03-08T07:00', '2026-11-01T06:00'),
    'Europe/Berlin': ('2026-03-29T01:00', '2026-10-25T01:00'),
    'Australia/Lord_Howe': ('2026-04-04T15:00', '2026-10-03T15:30'),
}
# how many seconds the server is busy in a round, while no job of it goes on
BUSY = {
    'a little': lambda number: 0.02,
    'often': lambda number: random.Random(number).uniform(0, 5),
    'long': lambda number: 200 if number % 20 == 7 else 0.5,
}


class Machine:
    """A machine with a server that has schedules, and its two clocks."""

    def __init__(self, monkeypatch, start, zone='UTC', busy=lambda number: 0):
        self.now, self.monotonic, self.zone, self.busy = datetime.fromisoformat(start + '+00:00'), 0, ZoneInfo(zone), busy
        self.jump = lambda number: timedelta()  # by how much the time changes at the end of a round, while the other clock stands still
        self.schedules, self.started, self.rounds, self.first, self.end = [], {}, 0, None, None
        machine, sleep = self, asyncio.sleep

        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return machine.now.astimezone(tz) if tz else machine.now.astimezone().replace(tzinfo=None)

        async def wait(seconds, *_):
            await sleep(0)
            left = (machine.end - machine.now).total_seconds()
            if seconds and seconds > left:
                machine.go_on(max(left, 0))
                raise InterruptedError
            machine.go_on(seconds)
            if seconds:
                machine.now += machine.jump(machine.rounds)

        async def run(operation, _services):
            machine.started.setdefault(operation.name.split(' (')[0], []).append(machine.now)

        monkeypatch.setenv('TZ', zone)
        real_time.tzset()
        monkeypatch.setattr('app.service.app_svc.datetime', Clock)
        monkeypatch.setattr('app.service.app_svc.time', SimpleNamespace(monotonic=lambda: machine.monotonic))
        monkeypatch.setattr('app.service.app_svc.asyncio.sleep', wait)
        monkeypatch.setattr(Operation, 'update_operation_agents', mock.AsyncMock())
        monkeypatch.setattr(Operation, 'run', run)

    def go_on(self, seconds):
        self.now += timedelta(seconds=seconds)
        self.monotonic += seconds

    def add(self, *whens):
        """Schedules as they are saved: one that an older version has saved does not have the newer values."""
        self.schedules += [Schedule(id=str(when), schedule=when, task=Operation(name=str(when))) for when in whens]

    async def serve(self, until):
        """Start the server, let it run until this time and stop it."""
        self.end, self.first = datetime.fromisoformat(until + '+00:00'), self.now
        data_svc = DataService()
        data_svc.ram['schedules'] = pickle.loads(pickle.dumps(self.schedules))
        locate = data_svc.locate

        async def slow_locate(object_name, *args, **kwargs):
            if object_name == 'schedules':
                self.last = self.now
                self.go_on(self.busy(self.rounds))
                self.rounds += 1
            return await locate(object_name, *args, **kwargs)

        data_svc.locate = slow_locate
        with pytest.raises(InterruptedError):
            await AppService(None).run_scheduler()
        self.schedules = data_svc.ram['schedules']

    def times(self, is_time):
        """The times that a schedule has from the minute in which the server started until its last look."""
        minute, found = self.first.replace(second=0, microsecond=0), []
        while minute <= self.last:
            found += [minute] if is_time(minute.astimezone(self.zone)) else []
            minute += MINUTE
        return found


@pytest.fixture
def machine(monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(BaseService, '_services', {})
        yield lambda *args, **kwargs: Machine(patch, *args, **kwargs)
    real_time.tzset()


class TestScheduleTimes:
    @pytest.mark.parametrize('busy', BUSY)
    @pytest.mark.parametrize('zone', ZONES)
    async def test_each_time_starts_one_operation(self, machine, zone, busy):
        """However long the server is busy and whatever part of a minute it looks at, also when clocks go back or forward."""
        found = 0
        for change, second in itertools.product(CHANGES.get(zone, CHANGES['America/New_York']), ('00', '29.5', '59.999999')):
            start = datetime.fromisoformat('%s:%s' % (change, second)) - timedelta(hours=1)
            server = machine(start.isoformat(), zone, BUSY[busy])
            server.add(*LINES)
            await server.serve((start + timedelta(hours=2)).isoformat())
            for line, is_time in LINES.items():
                due, started = server.times(is_time), server.started.get(line, [])
                assert len(started) == len(due), (line, start)
                assert all(when - 5 * MINUTE < time <= when for time, when in zip(due, started)), (line, start)
                found += len(due)
        assert found >= 800

    @pytest.mark.parametrize('pause', ['off', 'killed and off', 'asleep'])
    async def test_times_without_a_server_are_left_out(self, machine, caplog, pause):
        """Those of the minute in which it starts are not over yet."""
        server = machine('2026-07-01T10:00:20')
        server.add('* * * * *', '30 11 * * *', '4 12 * * *', '5 12 * * *')
        if pause == 'asleep':
            server.jump = lambda number: timedelta(hours=2) if number == 5 else timedelta()
        else:
            saved = server.schedules
            await server.serve('2026-07-01T10:04:00')
            server.schedules = saved if pause == 'killed and off' else server.schedules
            server.now += timedelta(hours=2, minutes=1)
        await server.serve('2026-07-01T12:07:00')
        started = {line: [when.strftime('%H:%M') for when in whens] for line, whens in server.started.items()}
        assert started == {'* * * * *': ['10:00', '10:01', '10:02', '10:03', '10:04', '12:05', '12:06', '12:07'], '5 12 * * *': ['12:05']}
        assert ('The machine slept' in caplog.text) == (pause == 'asleep')

    async def test_no_time_is_lost_when_the_server_starts_again(self, machine):
        """At any second of a minute, if it is back within the same minute or soon after the next one began."""
        server = machine('2026-07-01T10:00:00')
        server.add('* * * * *')
        for number in range(40):
            await server.serve((server.now + timedelta(seconds=number * 7)).isoformat()[:-6])
            server.go_on(3)
        due = [datetime(2026, 7, 1, 10, tzinfo=timezone.utc) + number * MINUTE for number in range(len(server.started['* * * * *']))]
        assert [moment.replace(second=0, microsecond=0) for moment in server.started['* * * * *']] == due and len(due) > 90

    async def test_no_time_starts_two_operations_when_the_clock_is_corrected(self, machine):
        """By less than a minute, in both directions and again and again."""
        for step in (-59, -30, -1, -0.001, 0.001, 1, 30, 59):
            server = machine('2026-07-01T10:00:20')
            server.add('* * * * *')
            server.jump = lambda number, step=step: timedelta(seconds=step if number % 5 == 3 else 0)
            await server.serve('2026-07-01T11:00:00')
            assert len(server.started['* * * * *']) == len(server.times(LINES['* * * * *'])), step

    @pytest.mark.parametrize('place', ['busy', 'jump'])
    async def test_it_goes_on_when_the_clock_is_set_back(self, machine, place):
        """While it looks at the schedules or while it waits."""
        def set_back(number):
            change = timedelta(minutes=-30 if number == 5 else 0)
            if place == 'jump':
                return change
            server.now += change
            return 0

        server = machine('2026-07-01T10:00:20')
        server.add('* * * * *')
        setattr(server, place, set_back)
        await server.serve('2026-07-01T10:10:00')
        minutes = [when.strftime('%H:%M') for when in server.started['* * * * *']]
        assert minutes[:5] == ['10:0%d' % minute for minute in range(5)]
        assert minutes[-36:] == ['09:%d' % minute for minute in range(35, 60)] + ['10:%02d' % minute for minute in range(11)]


class TestTimesOfOlderVersions:
    """Before 5.1.0 a schedule had a time of day in UTC."""

    @pytest.mark.parametrize('zone', ZONES)
    async def test_it_runs_at_the_same_moment_as_before(self, machine, zone):
        """At any hour, also on the days on which the clocks of the zone go forward or back. The server looks every ten minutes here."""
        whens = [time(hour, 40 * (hour % 2)) for hour in range(24)]
        for change in map(datetime.fromisoformat, CHANGES.get(zone, CHANGES['America/New_York'])):
            server = machine((change - timedelta(hours=14, seconds=-20)).isoformat(), zone)
            server.jump = lambda number: timedelta(minutes=9)
            server.add(*whens[:12], *map('{:%H:%M:%S.%f}'.format, whens[12:]))  # it is a time, or its text
            await server.serve((change + timedelta(hours=14)).isoformat())
            for schedule, when in zip(server.schedules, whens):
                due = server.times(lambda t, when=when: t.astimezone(timezone.utc).time() == when)
                started = [moment.replace(second=0) for moment in server.started[schedule.task.name]]
                assert started == due and len(due) in (1, 2), (when, change)
                now = server.now.astimezone(server.zone)
                shown = datetime.combine(now, when, timezone.utc).astimezone(timezone(now.utcoffset()))
                assert schedule.schedule == f'{shown:%M %H} * * *', 'Users see the time in the local time of today.'

    async def test_a_time_that_a_user_gives_it_is_local(self, machine):
        """The user sees the line in local time and writes the new one in local time. Another change leaves it in UTC."""
        server = machine('2026-10-31T07:59:30', 'America/New_York')
        server.add(time(8), time(9), time(10))
        await server.serve('2026-10-31T08:01:00')
        kept, changed, back = server.schedules
        assert [schedule.schedule for schedule in server.schedules] == ['00 04 * * *', '00 05 * * *', '00 06 * * *']
        ram = dict(schedules=server.schedules)
        for stored, line in ((kept, kept.schedule), (changed, '0 6 * * *'), (back, '0 7 * * *')):
            task = Operation(name='other', obfuscator='base64')
            assert Schedule(id=stored.id, schedule=line, task=task).store(ram) is stored and stored.task.obfuscator == 'base64'
        await server.serve('2026-10-31T08:05:00')
        server.schedules[-1].schedule = '00 06 * * *'  # the line that it had, but now a user wrote it
        await server.serve('2026-11-02T12:00:00')
        assert [when.strftime('%d %H:%M') for when in server.started['08:00:00']] == ['31 08:00', '01 08:00', '02 08:00']
        for name in ('09:00:00', '10:00:00'):
            assert [when.strftime('%d %H:%M') for when in server.started[name]] == ['31 10:00', '01 11:00', '02 11:00']
