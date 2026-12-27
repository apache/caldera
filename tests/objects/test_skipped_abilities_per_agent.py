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

import pytest

from app.objects.c_ability import Ability
from app.objects.c_adversary import Adversary
from app.objects.c_agent import Agent
from app.objects.c_objective import Objective
from app.objects.c_operation import Operation
from app.objects.c_planner import Planner
from app.objects.c_source import Source
from app.objects.secondclass.c_executor import Executor
from app.objects.secondclass.c_link import Link
from app.utility.base_world import BaseWorld


@pytest.fixture
def agents(data_svc):
    BaseWorld.apply_config(name='agents', config=dict(sleep_max=5, sleep_min=5, watchdog=0, untrusted_timer=90))
    return [Agent(paw=paw, host=paw, platform=platform, executors=[executor])
            for paw, platform, executor in (('linux1', 'linux', 'sh'), ('win1', 'windows', 'psh'))]


async def test_manual_link_is_not_skipped_for_other_agent(data_svc, knowledge_svc, agents):
    executor = Executor(name='sh', platform='linux', command='whoami')
    manual = Ability(ability_id='manual', name='manual', executors=[executor])
    await data_svc.store(manual)
    op = Operation(name='op', agents=agents, state='finished', adversary=Adversary(name='empty', atomic_ordering=[]))

    before = await op.get_skipped_abilities_by_agent(data_svc)
    assert before == [dict(linux1=[]), dict(win1=[])]

    # what Add Potential Link does for one agent
    link = Link(command='d2hvYW1p', paw='linux1', ability=manual, executor=executor, status=0)
    link.finish = '2026-12-27T00:00:00Z'
    op.add_link(link)

    after = await op.get_skipped_abilities_by_agent(data_svc)
    assert after == [dict(linux1=[]), dict(win1=[])]


def _about(part, paw):
    """What a part of the report says about the agent, None if it does not go by agents."""
    if isinstance(part, list):
        return next((entry[paw] for entry in part if isinstance(entry, dict) and paw in entry), None)
    return part.get(paw) if isinstance(part, dict) else None


@pytest.mark.parametrize('order', [1, -1])
async def test_link_changes_nothing_in_the_report_about_other_agents(init_base_world, data_svc, knowledge_svc, file_svc, agents, order):
    """The parts of the report that go by agents are found in the report itself."""
    executor = Executor(name='sh', platform='linux', command='whoami')
    in_profile, manual = [Ability(ability_id=name, name=name, executors=[executor]) for name in ('in-profile', 'manual')]
    for ability in (in_profile, manual):
        await data_svc.store(ability)
    op = Operation(name='op', agents=agents[::order], state='finished', planner=Planner('planner', 'planner', 'module', {}),
                   adversary=Adversary(name='one', atomic_ordering=['in-profile']), source=Source(id='source', name='source'))
    op.objective = Objective(id='objective', name='objective')
    op.set_start_details()
    before = await op.report(file_svc, data_svc)
    parts = [name for name, part in before.items() if _about(part, 'win1') is not None]
    assert len(parts) >= 3

    link = Link(command='d2hvYW1p', paw='linux1', ability=manual, executor=executor, status=0)
    link.finish = '2026-12-27T00:00:00Z'
    op.add_link(link)
    after = await op.report(file_svc, data_svc)
    assert {name: _about(after[name], 'win1') for name in parts} == {name: _about(before[name], 'win1') for name in parts}
    assert _about(after['steps'], 'linux1') != _about(before['steps'], 'linux1')
