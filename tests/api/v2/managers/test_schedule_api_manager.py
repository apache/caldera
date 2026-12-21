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

"""Tests for ScheduleApiManager.update_object (PATCH /api/v2/schedules/{id}): an update keeps the planner of the
schedule's stored task, whatever planner the request body names for the task, and still applies the other fields."""
from unittest import mock
from unittest.mock import MagicMock

import pytest

from app.api.v2.managers.schedule_api_manager import ScheduleApiManager
from app.objects.c_adversary import Adversary
from app.objects.c_operation import Operation
from app.objects.c_planner import Planner
from app.objects.c_schedule import Schedule


@pytest.fixture
def stored_schedule():
    planner = Planner(planner_id='stored-planner', name='stored planner', module='app.planners.atomic', params={},
                      description='the planner the schedule was created with')
    adversary = Adversary(adversary_id='stored-adversary', name='adversary', description='', atomic_ordering=[])
    task = Operation(id='stored-task', name='scheduled operation', adversary=adversary, planner=planner,
                     state='paused')
    return Schedule(id='stored-schedule', schedule='0 3 * * *', task=task)


class TestScheduleApiManager:

    def test_update_keeps_the_stored_task_planner(self, stored_schedule):
        manager = ScheduleApiManager(dict(data_svc=MagicMock(), file_svc=MagicMock(), knowledge_svc=MagicMock()))
        stored_planner = stored_schedule.schema.dump(stored_schedule)['task']['planner']
        sent_planner = dict(id='other-planner', name='other planner', module='app.planners.batch',
                            params=dict(other='value'))
        with mock.patch.object(manager, 'replace_object') as replace_object:
            manager.update_object(stored_schedule, dict(schedule='0 4 * * *',
                                                        task=dict(state='running', planner=sent_planner)))
        replace_object.assert_called_once()
        loaded = replace_object.call_args.args[1]
        assert loaded['task']['planner'] == stored_planner
        assert loaded['schedule'] == '0 4 * * *'
        assert loaded['task']['state'] == 'running'
