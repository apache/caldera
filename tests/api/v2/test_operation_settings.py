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

"""A running operation looks at every setting that a request may give it. One that it only stores and shows has no effect."""

import asyncio
import sys
from http import HTTPStatus
from pathlib import Path
from unittest.mock import AsyncMock

from app.objects.c_ability import Ability
from app.objects.c_adversary import Adversary, DEFAULT_OBJECTIVE_ID
from app.objects.c_agent import Agent
from app.objects.c_obfuscator import Obfuscator
from app.objects.c_objective import Objective
from app.objects.c_operation import Operation, OperationSchema
from app.objects.c_planner import Planner
from app.objects.c_source import Adjustment, Source
from app.objects.secondclass.c_executor import Executor
from app.objects.secondclass.c_fact import Fact
from app.utility.base_service import BaseService

APP = str(Path(__file__).parents[3] / 'app')
AT_LEAST = 13  # settings: 13 were found when the test was written
STORING = ('store', 'update')  # functions that only copy a setting


def find_settings():
    """The fields of an operation that a request can fill: the schema reads them and does not throw them away."""
    schema = OperationSchema()
    return set(schema.remove_properties(dict.fromkeys(schema.load_fields)))


async def test_running_operation_looks_at_every_setting(api_v2_client, monkeypatch):
    settings, used, sleep = find_settings(), set(), asyncio.sleep
    assert len(settings) >= AT_LEAST, settings
    services = BaseService.get_services()
    data_svc = services['data_svc']
    for collection in data_svc.ram.values():
        collection.clear()
    steps = [Ability(ability_id=name, name=name, tactic='discovery', executors=[Executor(name='sh', platform='linux', command=name)])
             for name in ('plain', 'adjusted')]
    source = Source(id='source', name='source', facts=[Fact('host.av', 'on')], adjustments=[Adjustment('adjusted', 'host.av', 'on', 3)])
    for stored in (*steps, source, Agent(paw='paw', group='red', platform='linux', executors=['sh']),
                   Adversary(adversary_id='adversary', name='adversary', atomic_ordering=['plain', 'adjusted']),
                   Planner(planner_id='planner', name='planner', description='', module='app.planners.atomic', params={}),
                   Obfuscator(name='plain-text', description='', module='app.obfuscators.plain_text'),
                   Objective(id=DEFAULT_OBJECTIVE_ID, name='default')):
        await data_svc.store(stored)
    monkeypatch.setattr(services['app_svc'], 'save_state', AsyncMock())
    monkeypatch.setattr(Operation, 'write_event_logs_to_disk', AsyncMock())
    monkeypatch.setattr(services['file_svc'], 'write_result_file', lambda *args: None)
    monkeypatch.setattr(asyncio, 'sleep', lambda delay, *args: sleep(min(delay, 0.001), *args))

    def note_use(operation, name):
        caller = sys._getframe(1).f_code
        if name in settings and caller.co_filename.startswith(APP) and caller.co_name not in STORING:
            used.add(name)
        return object.__getattribute__(operation, name)

    monkeypatch.setattr(Operation, '__getattribute__', note_use)
    answer = await api_v2_client.post('/api/v2/operations', headers=dict(KEY='ADMIN123'), json=dict(
        name='operation', group='red', auto_close=True, adversary=dict(adversary_id='adversary'),
        planner=dict(id='planner'), source=dict(id='source')))
    assert answer.status == HTTPStatus.OK, await answer.text()
    operation = data_svc.ram['operations'][0]
    for _ in range(500):
        for instruction in (await services['contact_svc'].handle_heartbeat(paw='paw'))[1]:
            await services['contact_svc'].handle_heartbeat(paw='paw', results=[
                dict(id=instruction.id, output=operation.encode_string('uid=0'), stderr='', exit_code='0', status=0, pid=1)])
        if operation.finish:
            break
        await sleep(0.01)
    assert len(operation.chain) == len(steps) and operation.finish, 'The operation did not run to its end'
    assert settings - used == set()
