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

"""Tests for OperationApiManager.update_object (PATCH /api/v2/operations/{id}): an update keeps the planner the
operation was created with, whatever planner the request body names, and still applies the other fields."""
from unittest import mock
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.api.v2.managers.operation_api_manager import OperationApiManager
from app.objects.c_adversary import Adversary
from app.objects.c_operation import Operation
from app.objects.c_planner import Planner


@pytest.fixture
def stored_operation():
    planner = Planner(planner_id='stored-planner', name='stored planner', module='app.planners.atomic', params={},
                      description='the planner the operation was created with')
    adversary = Adversary(adversary_id='stored-adversary', name='adversary', description='', atomic_ordering=[])
    return Operation(id='stored-operation', name='operation', adversary=adversary, planner=planner, state='paused')


class TestOperationApiManager:

    async def test_update_keeps_the_stored_planner(self, stored_operation):
        manager = OperationApiManager(dict(data_svc=MagicMock(), file_svc=MagicMock(), knowledge_svc=MagicMock()))
        stored_planner = stored_operation.schema.dump(stored_operation)['planner']
        sent_planner = dict(id='other-planner', name='other planner', module='app.planners.batch',
                            params=dict(other='value'))
        with mock.patch.object(manager, 'validate_operation_state', AsyncMock()), \
                mock.patch.object(manager, 'replace_object') as replace_object:
            await manager.update_object(stored_operation, dict(state='running', planner=sent_planner))
        replace_object.assert_called_once()
        loaded = replace_object.call_args.args[1]
        assert loaded['planner'] == stored_planner
        assert loaded['state'] == 'running'
