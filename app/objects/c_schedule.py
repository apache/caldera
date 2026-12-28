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

import re
import uuid

import marshmallow as ma
from croniter import croniter
from croniter.croniter import DAY_FIELD, DOW_FIELD

from app.objects.interfaces.i_object import FirstClassObjectInterface
from app.objects.c_operation import OperationSchema
from app.utility.base_object import BaseObject

# One entry of a field: a value, a range or a day of the week with #, each with or without a step.
CRON_ENTRY = re.compile(r'(?<![^,])(\w+)(?:-(\w+))?(/0*[1-9]\d*)?(?![^,#])', re.ASCII)


def cron_for_croniter(schedule: str) -> str:
    """The schedule in the form that croniter reads as cron does. A range from a value to itself (5-5, 05-5, fri-5, 7-0, 31-L) is that
    value, and days of the week with a step (5/2) go on to Sunday (7). From version 7 on, croniter takes the first for the whole field
    and the second only to Saturday."""
    def entry(found: re.Match) -> str:
        """Rewrite one entry of the field at place. found is a match of CRON_ENTRY; the entry comes back unchanged if there is nothing to rewrite."""
        low, high, step = found.groups()
        if place == DOW_FIELD and step and not high:
            high = '7'
        elif place == DAY_FIELD and high in ('L', 'l'):
            high = '31'
        ends = [str(croniter.ALPHACONV[place].get(end.lower(), end)) for end in (low, high) if end]
        if len(ends) < 2 or not all(end.isdecimal() for end in ends):
            return found[0]
        try:
            first, last, _ = map(int, (*ends, step[1:] if step else 1))
        except ValueError:  # a number that is too long for int(): croniter refuses it
            return found[0]
        if first == last or (place, first, last) == (DOW_FIELD, 7, 0):
            return str(first)
        return f'{low}-{high}{step or ""}'

    fields = schedule.split()
    for place, field in enumerate(fields[:len(croniter.ALPHACONV)]):
        fields[place] = CRON_ENTRY.sub(entry, field)
    return ' '.join(fields)


class ScheduleSchema(ma.Schema):
    """The fields of a schedule in requests and answers. Loading makes a Schedule; unknown fields are ignored."""

    class Meta:
        unknown = ma.EXCLUDE

    id = ma.fields.String()
    schedule = ma.fields.String(required=True, metadata={"example": "5 4 * * *"})
    task = ma.fields.Nested(OperationSchema(), required=True)

    @ma.validates('schedule')
    def validate_schedule(self, value, **_):
        """Refuse a value that is no cron line, such as `5 4 * * *`, with marshmallow.ValidationError."""
        if not croniter.is_valid(cron_for_croniter(value)):
            raise ma.ValidationError("Invalid cron syntax for schedule field.")

    @ma.post_load
    def build_schedule(self, data, **kwargs):
        return None if kwargs.get('partial') is True else Schedule(**data)


class Schedule(FirstClassObjectInterface, BaseObject):
    """Starts an operation again and again at the times of a cron line, in local time. The scheduler of the server runs a copy of `task` each time."""

    schema = ScheduleSchema()

    # The time, in UTC, for which the schedule started its last operation. It is saved with the schedule, so that a server
    # that starts again within the same minute does not start a second one. A schedule saved before this attribute existed
    # does not have it.
    last_run = None

    # The time of day, in UTC, of a schedule that was saved before schedules had cron lines, and the line that the scheduler made
    # of it. The line is in local time like every other, so it changes with daylight saving time. The time is None if there is no
    # such time, or if somebody gave the schedule another line.
    utc_time = utc_line = None

    @property
    def unique(self):
        return self.hash('%s' % self.id)

    @property
    def cron(self):
        """The cron line in the form that croniter reads, see cron_for_croniter."""
        return cron_for_croniter(self.schedule)

    def __init__(self, schedule, task, id=''):
        super().__init__()
        self.id = str(id) if id else str(uuid.uuid4())
        self.schedule = schedule
        self.task = task

    def store(self, ram):
        existing = self.retrieve(ram['schedules'], self.unique)
        if not existing:
            ram['schedules'].append(self)
            return self.retrieve(ram['schedules'], self.unique)
        existing.update('schedule', self.schedule)
        existing.task.update('state', self.task.state)
        existing.task.update('autonomous', self.task.autonomous)
        existing.task.update('obfuscator', self.task.obfuscator)
        return existing
