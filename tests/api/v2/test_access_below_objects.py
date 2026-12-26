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

import re
from http import HTTPStatus

import pytest

from app.objects.c_obfuscator import Obfuscator
from app.objects.secondclass.c_fact import Fact
from app.objects.secondclass.c_goal import Goal
from app.objects.secondclass.c_link import Link
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld

REFUSED = (HTTPStatus.UNAUTHORIZED, HTTPStatus.FORBIDDEN, HTTPStatus.NOT_FOUND)

# The object of the test data behind each route that has reading routes below it: collection, values for the path.
OBJECTS = {'/api/v2/operations/{id}': ('operations', dict(id='123', link_id='456', paw='123')),
           '/api/v2/agents/{paw}': ('agents', dict(paw='123', link_id='of the agent'))}


def reading_routes_below_objects(app):
    """Every route that reads something below one object, by the route of that object."""
    routes = [(route.resource.canonical, route) for resource in app.router.resources() if 'app' in resource.get_info()
              for route in resource.get_info()['app'].router.routes() if route.method != 'HEAD']
    parents = [path for path, route in routes if route.method == 'GET' and path.endswith('}') and path.count('{') == 1]
    return {parent: [(path, route.method) for path, route in routes if path.startswith(parent + '/')
                     and (route.method == 'GET' or route.handler.__name__.startswith('get_'))] for parent in parents}


@pytest.fixture
def agent_with_a_link(setup_operations_api_test, active_link):
    """An agent that got a command without an operation."""
    agent, = BaseService.get_service('data_svc').ram['agents']
    agent.links = [Link.load(dict(active_link, id='of the agent'))]


@pytest.mark.usefixtures('agent_with_a_link')
class TestAccessBelowObjects:

    async def test_a_route_below_an_object_refuses_whom_the_object_refuses(self, api_v2_client):
        """Who may not read an object may not read a part of it either, and who may read it gets its parts."""
        routes = {parent: below for parent, below in reading_routes_below_objects(api_v2_client.app).items() if below}
        assert set(routes) == set(OBJECTS), 'Add an object of the test data for the new route'
        assert sum(len(below) for below in routes.values()) >= 9
        different, answers = [], set()
        for parent, below in routes.items():
            collection, path_values = OBJECTS[parent]
            stored, = BaseService.get_service('data_svc').ram[collection]
            for access in BaseWorld.Access:
                stored.access = access
                for key in (None, 'ADMIN123', 'BLUEADMIN123'):
                    headers = dict(KEY=key) if key else {}
                    expected = (await api_v2_client.get(parent.format(**path_values), headers=headers)).status
                    answers.add(expected)
                    for path, method in below:
                        status = (await api_v2_client.request(method, path.format(**path_values), headers=headers)).status
                        if status != expected and (status in REFUSED or expected in REFUSED):
                            different.append((method, path, access.name, key, status, expected))
        assert different == []
        assert answers == {HTTPStatus.OK, HTTPStatus.UNAUTHORIZED, HTTPStatus.FORBIDDEN}

    async def test_a_route_below_an_object_answers_whatever_a_fact_holds(self, api_v2_client, api_cookies):
        """A parser or a plugin decides what a fact holds. The object still answers, so what is below it has to answer too."""
        services = BaseService.get_service
        operation, = services('data_svc').ram['operations']
        await services('data_svc').store(Obfuscator(name='plain-text', description='', module='app.obfuscators.plain_text'))
        values = ['5', 'text', '', 5, 1.5, True, None, ['5'], {'a': 1}]
        for value in values:
            await services('knowledge_svc').add_fact(Fact('odd', value, source=operation.id))
        for operator in ('==', '<', '>', '<=', '>=', 'in', '*'):
            operation.objective.goals = [Goal('odd', '5', len(values) + 1, operator)]
            for parent, below in reading_routes_below_objects(api_v2_client.app).items():
                for path, method in [(parent, 'GET'), *below] if below else []:
                    url = path.format(**OBJECTS[parent][1])
                    assert (await api_v2_client.request(method, url, cookies=api_cookies)).status == HTTPStatus.OK, (url, operator)

    async def test_an_unknown_object_has_nothing_below_it(self, api_v2_client, api_cookies):
        for parent, below in reading_routes_below_objects(api_v2_client.app).items():
            for path, method in below:
                url = path.format(**dict(OBJECTS[parent][1], **{re.search('{(.*)}', parent)[1]: '999'}))
                assert (await api_v2_client.request(method, url, cookies=api_cookies)).status == HTTPStatus.NOT_FOUND, url
