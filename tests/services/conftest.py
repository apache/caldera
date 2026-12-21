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

import asyncio

import pytest

from app.objects.c_ability import Ability
from app.objects.c_adversary import Adversary
from app.objects.c_agent import Agent
from app.objects.c_obfuscator import Obfuscator
from app.objects.c_objective import Objective
from app.objects.c_operation import Operation
from app.objects.c_planner import Planner
from app.objects.c_source import Source
from app.objects.secondclass.c_executor import Executor
from app.objects.secondclass.c_goal import Goal
from app.service.app_svc import AppService
from app.utility.base_world import BaseWorld


class StopScheduler(Exception):
    """Raised by a patched asyncio.sleep to end AppService.run_scheduler."""


@pytest.fixture
async def setup_rest_svc_test(init_base_world, data_svc):
    BaseWorld.apply_config(name='main', config={'app.contact.http': '0.0.0.0',
                                                'plugins': ['sandcat', 'stockpile'],
                                                'crypt_salt': 'BLAH',
                                                'api_key': 'ADMIN123',
                                                'encryption_key': 'ADMIN123',
                                                'exfil_dir': '/tmp'}, apply_hash=True)
    await data_svc.store(
        Ability(ability_id='123', name='testA', executors=[
            Executor(name='psh', platform='windows', command='curl #{app.contact.http}')
        ])
    )
    await data_svc.store(
        Ability(ability_id='456', name='testB', executors=[
            Executor(name='sh', platform='linux', command='whoami')
        ])
    )
    await data_svc.store(
        Ability(ability_id='789', name='testC', executors=[
            Executor(name='sh', platform='linux', command='hostname')
        ])
    )
    adversary = Adversary(adversary_id='123', name='test', description='test', atomic_ordering=[])
    await data_svc.store(adversary)

    agent = Agent(paw='123', sleep_min=2, sleep_max=8, watchdog=0, executors=['pwsh', 'psh'], platform='windows')
    await data_svc.store(agent)

    await data_svc.store(
        Objective(id='495a9828-cab1-44dd-a0ca-66e58177d8cc', name='default', goals=[Goal()])
    )

    await data_svc.store(
        Planner(planner_id='123', name='test', module='test', params=dict())
    )

    source = Source(id='123', name='test', facts=[], adjustments=[])
    await data_svc.store(source)

    await data_svc.store(
        Operation(name='test', agents=[agent], adversary=adversary, id='123', source=source)
    )

    await data_svc.store(
        Obfuscator(name='plain-text',
                   description='Does no obfuscation to any command, instead running it in plain text',
                   module='app.obfuscators.plain_text')
    )


@pytest.fixture
def stop_scheduler():
    return StopScheduler


@pytest.fixture
def build_app_svc_before_loop():
    def _build_app_svc_before_loop(running_loop):
        """Construct AppService the way server.py does: before run_tasks() creates the loop that runs it."""
        construction_loop = asyncio.new_event_loop()
        asyncio.set_event_loop(construction_loop)
        try:
            svc = AppService(None)
        finally:
            asyncio.set_event_loop(running_loop)
        return svc, construction_loop
    return _build_app_svc_before_loop
