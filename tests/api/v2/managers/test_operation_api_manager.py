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
get_hosts and get_agents: an operation names each host and agent of its links, also when the agent was deleted, and shows
nothing of the other team."""
from datetime import timedelta
from unittest import mock
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.api.v2.managers.operation_api_manager import OperationApiManager
from app.objects.c_ability import Ability
from app.objects.c_adversary import Adversary
from app.objects.c_agent import Agent
from app.objects.c_operation import Operation
from app.objects.c_planner import Planner
from app.objects.secondclass.c_executor import Executor
from app.objects.secondclass.c_fact import Fact
from app.objects.secondclass.c_link import Link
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


@pytest.mark.usefixtures('own_config')
class TestHostsOfAnOperation:
    """Several agents are on hosts with the same name."""

    @staticmethod
    def _agent(paw, owner):
        agent = Agent(paw=paw, host='host', platform='linux of %s' % paw, host_ip_addrs=['address of %s' % paw])
        agent.access = owner
        return agent

    async def _hosts(self, agents, access, known=(), id='operation'):
        """The hosts of an operation of the red team in which the agent `mine` has run a link. The operation still knows the
        given agents."""
        operation = Operation(id='operation', name='operation', agents=list(known), access=Access.RED)
        data_svc = MagicMock(ram=dict(agents=agents, operations=[operation]))
        knowledge_svc = MagicMock(get_facts=AsyncMock(return_value=[]))
        manager = OperationApiManager(dict(data_svc=data_svc, file_svc=MagicMock(), knowledge_svc=knowledge_svc))
        chain = [dict(paw=None, host=None), dict(paw='mine', host='host')]
        return await manager.get_hosts(dict(id=id, chain=chain), dict(access=access))

    @pytest.mark.parametrize('is_known', (True, False))
    @pytest.mark.parametrize('owner', (Access.RED, Access.HIDDEN))
    @pytest.mark.parametrize('others', (['mine'], ['new', 'mine'], ['new']))
    async def test_a_host_is_described_by_an_agent_that_the_caller_can_use(self, owner, others, is_known):
        """By the agent of the link, or by a newer one on the same host if that one was deleted, also when the operation still
        knows the deleted one."""
        agents = [self._agent('other', Access.BLUE), *(self._agent(paw, owner) for paw in others)]
        hosts = await self._hosts(agents, (owner, Access.APP), [self._agent('mine', owner)] if is_known else [])
        paw = 'mine' if 'mine' in others else 'new'
        assert hosts == dict(host=dict(host='host', platform='linux of %s' % paw, host_ip_addrs=['address of %s' % paw],
                                       reachable_hosts=[]))

    async def test_an_agent_that_has_moved_to_another_host_does_not_describe_this_one(self):
        moved = self._agent('mine', Access.RED)
        moved.host = 'other host'
        hosts = await self._hosts([moved, self._agent('new', Access.RED)], (Access.RED, Access.APP))
        assert hosts['host']['host_ip_addrs'] == ['address of new']

    @pytest.mark.parametrize('owner', (Access.BLUE, Access.HIDDEN))
    async def test_without_an_agent_that_the_caller_can_use_the_link_describes_the_host(self, owner):
        hosts = await self._hosts([self._agent('other', owner)], (Access.RED, Access.APP))
        assert hosts == dict(host=dict(host='host', platform='unknown', host_ip_addrs=[], reachable_hosts=[]))

    @pytest.mark.parametrize('is_deleted', (True, False))
    async def test_the_agent_of_the_link_comes_before_one_of_the_other_team(self, is_deleted):
        mine = self._agent('mine', Access.RED)
        agents = [self._agent('other', Access.BLUE), *([] if is_deleted else [mine])]
        hosts = await self._hosts(agents, (Access.RED, Access.BLUE, Access.APP), [mine])
        assert hosts['host']['host_ip_addrs'] == ['address of mine']

    async def test_without_its_operation_only_the_link_describes_the_host(self):
        """Nobody can tell then whose the agents are."""
        hosts = await self._hosts([self._agent('mine', Access.RED)], (Access.RED, Access.APP), id=None)
        assert hosts['host']['host_ip_addrs'] == []


@pytest.mark.usefixtures('init_base_world')
class TestDeletedAgentOfAnOperation:
    """The red operation has a link of the agent `mine`. An agent of the blue team has the same paw, on a host with the same
    name. The stand-in for the fact store returns the hosts that both teams have found, whatever it is asked for."""

    @pytest.fixture
    def mine(self):
        return Agent(paw='mine', host='host', platform='windows', privilege='Elevated', host_ip_addrs=['red address'])

    @pytest.fixture
    def blue(self):
        return Agent(paw='mine', host='host', platform='linux', group='blue', host_ip_addrs=['blue address'])

    @staticmethod
    async def _summary(monkeypatch, stored, known, caller=(Access.RED, Access.APP), owner=Access.RED, still_listed=True):
        monkeypatch.setitem(BaseWorld._app_configuration, 'main', dict(reachable_host_traits=['remote.host.fqdn']))
        facts = [Fact('remote.host.fqdn', 'red-found', collected_by=['mine']), Fact('remote.host.fqdn', 'blue-found', collected_by=['mine'])]
        facts[0].access, facts[1].access = Access.RED, Access.BLUE
        operation = Operation(id='operation', name='operation', agents=known, access=owner)
        operation.add_link(Link(id='link', paw='mine', host='host', executor=Executor(name='psh', platform='windows'), ability=Ability(ability_id='id')))
        if not still_listed:
            operation.agents = []
        data_svc = MagicMock(ram=dict(agents=stored, operations=[operation]))
        knowledge_svc = MagicMock(get_facts=AsyncMock(return_value=facts))
        manager = OperationApiManager(dict(data_svc=data_svc, file_svc=MagicMock(), knowledge_svc=knowledge_svc))
        shown = operation.display
        return manager.get_agents(shown)['mine'], (await manager.get_hosts(shown, dict(access=caller)))['host']

    async def test_the_operation_describes_it_as_before(self, monkeypatch, mine):
        """Only its status and trust are other ones."""
        before, host_before = await self._summary(monkeypatch, [mine], [mine])
        assert (before['status'], before['trusted'], before['privilege']) == ('alive', True, 'Elevated')
        assert host_before == dict(host='host', platform='windows', host_ip_addrs=['red address'], reachable_hosts=['red-found'])
        after, host_after = await self._summary(monkeypatch, [], [mine])
        assert after == {**before, 'status': 'dead', 'trusted': False, 'links': after['links']}
        assert [link['id'] for link in after['links']] == ['link']
        assert host_after == host_before
        assert mine.trusted, 'the agent itself is not changed'

    async def test_the_link_describes_it_if_the_operation_does_not_know_it_any_more(self, monkeypatch):
        agent, host = await self._summary(monkeypatch, [], [])
        assert (agent['paw'], agent['host'], agent['platform'], agent['status'], agent['trusted']) == ('mine', 'host', 'windows', 'dead', False)
        assert not {'created', 'last_seen', 'pid'} & set(agent), 'nobody knows these'
        assert host == dict(host='host', platform='windows', host_ip_addrs=[], reachable_hosts=['red-found'])

    @pytest.mark.parametrize('is_known', [True, False])
    async def test_an_agent_of_the_other_team_with_its_paw_is_another_one(self, monkeypatch, mine, blue, is_known):
        """It came to the server after the link was made."""
        blue.created += timedelta(minutes=1)
        agent, host = await self._summary(monkeypatch, [blue], [mine] if is_known else [])
        assert 'blue' not in str((agent, host))
        assert (agent['platform'], agent['status'], agent['trusted'], host['platform']) == ('windows', 'dead', False, 'windows')

    @pytest.mark.parametrize('is_known', [True, False])
    async def test_an_agent_that_only_left_the_operation_is_not_called_dead(self, monkeypatch, blue, is_known):
        """An operation keeps the agents of its own team only, also after a restart."""
        agent, host = await self._summary(monkeypatch, [blue], [blue] if is_known else [], still_listed=False)
        assert 'blue' not in str((agent, host))
        assert (agent['status'], agent['trusted'], agent['host'], host['host']) == ('alive', False, 'host', 'host')

    @pytest.mark.parametrize('owner', [Access.APP, Access.HIDDEN, Access.RED])
    async def test_an_agent_that_the_operation_has_stays_as_it_is(self, monkeypatch, blue, owner):
        """An operation without a team has agents of both. One of an older version can have such agents too."""
        agent, host = await self._summary(monkeypatch, [blue], [blue], caller=(Access.RED, Access.BLUE, Access.APP), owner=owner)
        assert (agent['status'], agent['trusted'], agent['host_ip_addrs'], host['host_ip_addrs']) == ('alive', True, ['blue address'], ['blue address'])

    async def test_an_agent_that_calls_again_is_alive(self, monkeypatch, mine):
        again = Agent(paw='mine', host='host', platform='windows', host_ip_addrs=['new address'])
        agent, host = await self._summary(monkeypatch, [again], [mine])
        assert (agent['status'], agent['trusted'], host['host_ip_addrs']) == ('alive', True, ['new address'])

    @pytest.mark.parametrize('is_stored', [True, False])
    async def test_an_agent_is_shown_on_the_host_where_it_got_its_last_link(self, monkeypatch, mine, is_stored):
        """The web pages draw an agent at its host, so this one has to be among the hosts."""
        mine.host = 'other host'
        agent, host = await self._summary(monkeypatch, [mine] if is_stored else [], [mine])
        assert (agent['host'], host['host']) == ('host', 'host')
        assert mine.host == 'other host'
