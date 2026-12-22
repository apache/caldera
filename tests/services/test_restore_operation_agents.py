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

"""Tests for restoring saved state (DataService.restore_state): an unfinished operation owned by a team (RED or BLUE)
keeps the agents of that team, also those deleted or moved to another group since they joined. Finished, HIDDEN and APP
operations keep all the agents they were saved with."""
import os
import shutil

import pytest

from app.objects.c_agent import Agent
from app.objects.c_operation import Operation
from app.service.data_svc import DataService
from app.service.file_svc import FileSvc
from app.service.rest_svc import RestService
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld

A = BaseWorld.Access
STORE = 'data/object_store'


@pytest.fixture
async def services(init_base_world, tmp_path):
    saved_registry = dict(BaseService._services)
    backup = tmp_path / 'object_store'
    if os.path.exists(STORE):
        shutil.copy(STORE, backup)

    def start():
        """Starts the services as the server does -> its DataService."""
        data_svc = DataService()
        FileSvc()
        RestService()
        return data_svc
    try:
        yield start
    finally:
        if os.path.exists(STORE):
            os.remove(STORE)
        if backup.exists():
            shutil.copy(backup, STORE)
        BaseService._services.clear()
        BaseService._services.update(saved_registry)


async def test_restored_team_operations_hold_their_own_agents(services):
    data_svc = services()
    red = Agent(paw='restore-red', group='red', sleep_min=1, sleep_max=2, watchdog=0)
    blue = Agent(paw='restore-blue', group='blue', sleep_min=1, sleep_max=2, watchdog=0)
    assert (red.access, blue.access) == (A.RED, A.BLUE)
    for agent in (red, blue):
        await data_svc.store(agent)
    for name, access, state in (('red-op', A.RED, 'paused'), ('blue-op', A.BLUE, 'running'),
                                ('hidden-op', A.HIDDEN, 'running'), ('app-op', A.APP, 'running'),
                                ('red-finished', A.RED, 'finished')):
        op = Operation(name=name, id=name, agents=[red, blue], adversary=None, access=access, state=state)
        if state == 'finished':
            op.finish = BaseWorld.get_current_timestamp()
        await data_svc.store(op)
    await data_svc.save_state()

    data_svc = services()                 # a restart: new services restore the saved state
    await data_svc.restore_state()

    def held(name):
        op = data_svc.ram['operations'][[o.id for o in data_svc.ram['operations']].index(name)]
        return sorted(a.paw for a in op.agents)
    assert held('red-op') == ['restore-red']
    assert held('blue-op') == ['restore-blue']
    for kept in ('hidden-op', 'app-op', 'red-finished'):
        assert held(kept) == ['restore-blue', 'restore-red'], kept


async def test_restored_operation_keeps_deleted_and_moved_agents(services):
    data_svc = services()
    agents = [Agent(paw='restore-%s' % name, group='red', sleep_min=1, sleep_max=2, watchdog=0)
              for name in ('stays', 'deleted', 'moved')]
    for agent in agents:
        await data_svc.store(agent)
    await data_svc.store(Operation(name='red-op', id='red-op', agents=list(agents), adversary=None, access=A.RED,
                                   state='running'))
    await data_svc.remove('agents', dict(paw='restore-deleted'))
    agents[2].group = 'lateral'
    await data_svc.save_state()

    data_svc = services()
    await data_svc.restore_state()

    operation = (await data_svc.locate('operations', dict(id='red-op')))[0]
    assert sorted(a.paw for a in operation.agents) == ['restore-deleted', 'restore-moved', 'restore-stays']
