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
operation was created with, whatever planner the request body names, and still applies the other fields. And tests for
get_hosts: a host of an operation is described by the agent of the link, or by one that the caller can use."""
from unittest import mock
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.api.v2.managers.operation_api_manager import OperationApiManager
from app.objects.c_adversary import Adversary
from app.objects.c_agent import Agent
from app.objects.c_operation import Operation
from app.objects.c_planner import Planner
from app.utility.base_world import BaseWorld

Access = BaseWorld.Access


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


@pytest.mark.usefixtures('init_base_world')
class TestHostsOfAnOperation:
    """Several agents are on hosts with the same name."""

    @staticmethod
    def _agent(paw, owner):
        agent = Agent(paw=paw, host='host', platform='linux of %s' % paw, host_ip_addrs=['address of %s' % paw])
        agent.access = owner
        return agent

    async def _hosts(self, agents, access):
        """The hosts of an operation of the red team in which the agent `mine` has run a link."""
        data_svc = MagicMock(ram=dict(agents=agents))
        knowledge_svc = MagicMock(get_facts=AsyncMock(return_value=[]))
        manager = OperationApiManager(dict(data_svc=data_svc, file_svc=MagicMock(), knowledge_svc=knowledge_svc))
        chain = [dict(paw=None, host=None), dict(paw='mine', host='host')]
        return await manager.get_hosts(dict(chain=chain), dict(access=access))

    @pytest.mark.parametrize('owner', (Access.RED, Access.HIDDEN))
    @pytest.mark.parametrize('others', (['mine'], ['new', 'mine'], ['new']))
    async def test_a_host_is_described_by_an_agent_that_the_caller_can_use(self, owner, others):
        """By the agent of the link, or by a newer one on the same host if that one was deleted."""
        agents = [self._agent('other', Access.BLUE), *(self._agent(paw, owner) for paw in others)]
        hosts = await self._hosts(agents, (owner, Access.APP))
        paw = 'mine' if 'mine' in others else 'new'
        assert hosts == dict(host=dict(host='host', platform='linux of %s' % paw, host_ip_addrs=['address of %s' % paw],
                                       reachable_hosts=[]))

    async def test_an_agent_that_has_moved_to_another_host_does_not_describe_this_one(self):
        moved = self._agent('mine', Access.RED)
        moved.host = 'other host'
        hosts = await self._hosts([moved, self._agent('new', Access.RED)], (Access.RED, Access.APP))
        assert hosts['host']['host_ip_addrs'] == ['address of new']

    async def test_without_an_agent_there_is_no_host(self):
        assert await self._hosts([self._agent('other', Access.BLUE)], (Access.RED, Access.APP)) == {}

    async def test_the_agent_of_the_link_comes_first(self):
        agents = [self._agent('other', Access.BLUE), self._agent('mine', Access.RED)]
        hosts = await self._hosts(agents, (Access.RED, Access.BLUE, Access.APP))
        assert hosts['host']['host_ip_addrs'] == ['address of mine']
