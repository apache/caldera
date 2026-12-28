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

from marshmallow.schema import SchemaMeta
from typing import Any

from app.api.v2.managers.operation_api_manager import OperationApiManager
from app.api.v2.responses import JsonHttpBadRequest
from app.objects.c_operation import Operation
from app.objects.c_schedule import Schedule
from app.utility.base_world import BaseWorld


class ScheduleApiManager(OperationApiManager):
    """Makes and changes the schedules for the API. A schedule starts an operation, so the checks of its task are those of OperationApiManager."""

    def __init__(self, services):
        super().__init__(services)
        self.services = services

    def find_and_update_object(self, ram_key: str, data: dict, search: dict = None):
        return super(OperationApiManager, self).find_and_update_object(ram_key, data, search)

    def update_object(self, obj: Any, data: dict):
        """Change the time of a schedule, and the state, autonomous and obfuscator of its task. The rest of the task stays as it is.

        :param obj: the stored Schedule
        :param data: the new values by the name of the field; what is not given stays
        :return: the stored schedule
        :raises JsonHttpBadRequest: the obfuscator or the jitter of the task cannot be used
        """
        task_data = data.get('task')
        if isinstance(task_data, dict):
            # Same rationale as OperationApiManager.update_object: the task's
            # planner isn't part of what this PATCH is meant to change, so
            # drop whatever the client sent for it and let the merge below
            # backfill the schedule's existing planner.
            task_data.pop('planner', None)
            self.validate_run_settings(task_data)
        dumped_obj = obj.schema.dump(obj)
        data = self._merge_dictionaries(dumped_obj, self._filter_loadable_fields(data, type(obj)))
        return self.replace_object(obj, data)

    def replace_schedule(self, schedule: Schedule, data: dict) -> Schedule:
        """Give a stored schedule the time and the whole task of data. It keeps its team and when it last started an operation."""
        new = schedule.schema.load(data)
        schedule.schedule, schedule.task = new.schedule, new.task
        return schedule

    def create_object_from_schema(self, schema: SchemaMeta, data: dict, access: BaseWorld.Access):
        return super(OperationApiManager, self).create_object_from_schema(schema, data, access)

    async def validate_and_setup_task(self, data: dict, access: BaseWorld.Access, existing: Operation = None):
        """Check the task of a schedule, and make the operation from it that the schedule starts later.

        :param data: the task as a request gives it; what is missing gets its default
        :param access: the access of the caller as {'access': (...)}; it decides which team the operation belongs to
        :param existing: the task that the schedule has now, or None; its planner, adversary and fact source count also if they were deleted
        :return: the Operation, which does not run yet
        :raises JsonHttpBadRequest: there is no task, or one of its values cannot be used
        """
        if data is None:
            raise JsonHttpBadRequest('A schedule needs a task: the operation that it starts')
        if data.get('state'):
            await self.validate_operation_state(data, None)
        self.validate_run_settings(data)
        return await self.setup_operation(data, access, existing)

    def _merge_dictionaries(self, dict1, dict2):
        for key in dict1.keys():
            if key not in dict2:
                dict2[key] = dict1[key]
            elif isinstance(dict1[key], dict):
                self._merge_dictionaries(dict1[key], dict2[key])
        return dict2
