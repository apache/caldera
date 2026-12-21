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

from app.api.v2.managers.agent_api_manager import AgentApiManager
from app.api.v2.responses import JsonHttpNotFound
from app.objects.c_agent import Agent
from app.utility.base_world import BaseWorld


class StubDataService:
    def __init__(self, agents):
        self.agents = agents

    async def locate(self, object_name, match=None):
        assert object_name == 'agents'
        return [agent for agent in self.agents if agent.match(match)]


@pytest.fixture
def agents():
    return {group: Agent(paw='paw-%s' % group, group=group, sleep_min=2, sleep_max=8, watchdog=0,
                         executors=['sh'], platform='linux') for group in ('red', 'blue')}


@pytest.fixture
def agent_api_manager(agents):
    return AgentApiManager(data_svc=StubDataService(list(agents.values())), file_svc=None)


class TestAgentApiManager:
    async def test_kill_agent_requires_access(self, agent_api_manager):
        with pytest.raises(TypeError):
            await agent_api_manager.kill_agent('paw-red')

    async def test_kill_agent_within_access(self, agent_api_manager, agents):
        access = dict(access=(BaseWorld.Access.RED, BaseWorld.Access.APP))
        assert await agent_api_manager.kill_agent('paw-red', access) == {'response': 'Ok'}
        assert agents['red']._marked_for_stop

    @pytest.mark.parametrize('access', [(BaseWorld.Access.RED, BaseWorld.Access.APP), ()])
    async def test_kill_agent_outside_access_is_not_found(self, agent_api_manager, agents, access):
        with pytest.raises(JsonHttpNotFound):
            await agent_api_manager.kill_agent('paw-blue', dict(access=access))
        assert not agents['blue']._marked_for_stop
