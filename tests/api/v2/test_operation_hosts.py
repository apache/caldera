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

from app.objects.c_agent import Agent
from tests.api.v2.changes_page import KEYS


@pytest.mark.parametrize('team', KEYS)
async def test_hosts_of_one_operation_are_those_of_the_summary(server, team):
    """The agents have no links here, because these come with the operation."""
    operation = server.get('operations', team)
    for name in ('one', 'two'):
        agent = Agent(paw=name, host=name, group=team, platform='linux', executors=['sh'])
        await server.data_svc.store(agent)
        operation.add_link(server.make_link(name, name))
    status, summary = await server.request('GET', '/api/v2/operations/summary', team)
    expected, = [entry for entry in summary if entry['id'] == team]
    assert all(agent.pop('links') for agent in expected['agents'].values())
    status, answer = await server.request('GET', '/api/v2/operations/%s/hosts' % team, team)
    assert status == 200 and answer == dict(agents=expected['agents'], hosts=expected['hosts'])
    assert answer['agents'].keys() == answer['hosts'].keys() == {team, 'one', 'two'}


async def test_an_operation_without_links_has_no_hosts(server):
    server.get('operations', 'red').chain = []
    assert await server.request('GET', '/api/v2/operations/red/hosts') == (200, dict(agents={}, hosts={}))
