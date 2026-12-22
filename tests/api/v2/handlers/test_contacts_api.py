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

from http import HTTPStatus
from unittest import mock

import pytest

from app.api.v2 import make_app
from app.objects.c_obfuscator import Obfuscator
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld


CONTACTS_REPORT = {
    'HTTP': [
        {
            "paw": "test_1",
            "instructions": [],
            "date": "2021-08-29 15:00:00"
        }
    ],
    'HTML': [
        {
            "paw": "test_2",
            "instructions": [],
            "date": "2021-08-31 15:00:00"
        }
    ]
}


@pytest.fixture
def contact_report_data(contact_svc):
    contact_svc.report = CONTACTS_REPORT
    contact_svc.report_access = {'test_1': {BaseWorld.Access.RED}, 'test_2': {BaseWorld.Access.RED}}
    return contact_svc.report


ROUTES = sorted({route.resource.canonical for route in make_app(mock.MagicMock()).router.routes()
                 if route.method == 'GET' and 'contact' in route.resource.canonical})
CALLERS = {
    'red user': ('red', 'admin', 'admin'),
    'blue user': ('blue', 'blue', 'admin'),
    'red API key': ('red', 'ADMIN123'),
    'blue API key': ('blue', 'BLUEADMIN123'),
    'user of both teams': ('red blue', 'both', 'admin'),
}


@pytest.fixture
async def beacons(api_v2_client, agent_profile):
    """An agent of each team and one of each that is deleted later, all with a beacon to the HTTP contact."""
    contact_svc, data_svc = BaseService.get_service('contact_svc'), BaseService.get_service('data_svc')
    await data_svc.store(Obfuscator(name='plain-text', description='', module='app.obfuscators.plain_text'))
    with mock.patch.object(BaseService.get_service('event_svc'), 'fire_event', mock.AsyncMock()):
        for paw in ('red-agent', 'blue-agent', 'red-deleted', 'blue-deleted'):
            await contact_svc.handle_heartbeat(contact='HTTP', **agent_profile(paw=paw, group=paw.split('-')[0]))
            if paw.endswith('deleted'):
                await data_svc.remove('agents', dict(paw=paw))
        contact_svc.report['HTTP'].append(dict(paw='unknown-agent', instructions=[], date=''))
        yield {entry['paw'] for entry in contact_svc.report['HTTP']}


@pytest.fixture
async def request_as(api_v2_client):
    async def _request_as(caller, method, path, **kwargs):
        _, name, *password = CALLERS[caller]
        if not password:
            return await api_v2_client.request(method, path, headers=dict(KEY=name), **kwargs)
        auth_svc = BaseService.get_service('auth_svc')
        both = auth_svc.user_map['admin']._replace(username='both', permissions=('red', 'blue', 'app'))
        auth_svc.user_map['both'] = both
        login = await api_v2_client.post('/enter', allow_redirects=False, data=dict(username=name, password=password[0]))
        return await api_v2_client.request(method, path, cookies=login.cookies, **kwargs)
    return _request_as


def _visible(caller, paws):
    teams = CALLERS[caller][0].split()
    return paws if len(teams) == 2 else {paw for paw in paws if paw.split('-')[0] in teams}


@pytest.mark.parametrize('caller', CALLERS)
class TestContactReportOfTwoTeams:
    async def test_report_has_the_beacons_of_the_own_team(self, request_as, beacons, caller):
        resp = await request_as(caller, 'GET', '/api/v2/contacts/http')
        assert resp.status == HTTPStatus.OK
        report = await resp.json()
        assert {entry['paw'] for entry in report} == _visible(caller, beacons)
        assert all(set(entry) == {'paw', 'instructions', 'date'} for entry in report)

    async def test_legacy_report_has_the_beacons_of_the_own_team(self, request_as, beacons, caller):
        resp = await request_as(caller, 'POST', '/api/rest', json=dict(index='contact', contact='HTTP'))
        assert resp.status == HTTPStatus.OK
        assert {entry['paw'] for entry in (await resp.json())['contacts']} == _visible(caller, beacons)

    @pytest.mark.parametrize('route', ROUTES)
    async def test_no_route_names_an_agent_of_the_other_team(self, request_as, beacons, caller, route):
        resp = await request_as(caller, 'GET', '/api/v2' + route.format(name='HTTP'))
        assert resp.status == HTTPStatus.OK
        answer = await resp.text()
        assert not [paw for paw in beacons - _visible(caller, beacons) if paw in answer]


class TestContactsApi:
    async def test_get_uppercase_contact_report(self, api_v2_client, api_cookies, contact_report_data):
        resp = await api_v2_client.get('/api/v2/contacts/HTTP', cookies=api_cookies)
        assert resp.status == HTTPStatus.OK
        output = await resp.json()
        assert output == CONTACTS_REPORT['HTTP']

    async def test_get_lowercase_contact_report(self, api_v2_client, api_cookies, contact_report_data):
        resp = await api_v2_client.get('/api/v2/contacts/html', cookies=api_cookies)
        assert resp.status == HTTPStatus.OK
        output = await resp.json()
        assert output == contact_report_data['HTML']

    async def test_unauthorized_get_contact_report(self, api_v2_client, contact_report_data):
        resp = await api_v2_client.get('/api/v2/contacts/HTML')
        assert resp.status == HTTPStatus.UNAUTHORIZED

    async def test_nonexistent_get_contact_report(self, api_v2_client, api_cookies, contact_report_data):
        resp = await api_v2_client.get('/api/v2/contacts/invalid_contact', cookies=api_cookies)
        assert resp.status == HTTPStatus.NOT_FOUND

    async def test_get_available_contact_report(self, api_v2_client, api_cookies, contact_report_data):
        resp = await api_v2_client.get('/api/v2/contacts', cookies=api_cookies)
        assert resp.status == HTTPStatus.OK
        output = await resp.json()
        assert output == ['HTTP', 'HTML']
