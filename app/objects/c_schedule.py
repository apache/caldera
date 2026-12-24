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

import uuid

import marshmallow as ma
from croniter import croniter

from app.objects.interfaces.i_object import FirstClassObjectInterface
from app.objects.c_operation import OperationSchema
from app.utility.base_object import BaseObject


class ScheduleSchema(ma.Schema):

    class Meta:
        unknown = ma.EXCLUDE

    id = ma.fields.String()
    schedule = ma.fields.String(required=True, metadata={"example": "5 4 * * *"})
    task = ma.fields.Nested(OperationSchema(), required=True)

    @ma.validates('schedule')
    def validate_schedule(self, value, **_):
        if not croniter.is_valid(value):
            raise ma.ValidationError("Invalid cron syntax for schedule field.")

    @ma.post_load
    def build_schedule(self, data, **kwargs):
        return None if kwargs.get('partial') is True else Schedule(**data)


class Schedule(FirstClassObjectInterface, BaseObject):
    schema = ScheduleSchema()

    # The time, in UTC, for which the schedule started its last operation. It is saved with the schedule, so that a server
    # that starts again within the same minute does not start a second one. A schedule saved before this attribute existed
    # does not have it.
    last_run = None

    @property
    def unique(self):
        return self.hash('%s' % self.id)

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
