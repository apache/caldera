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
import base64
import json
import os
from unittest import mock

import marshmallow as ma
import pytest

from app.objects.c_agent import Agent
from app.service.contact_svc import ContactService
from app.service.rest_svc import RestService
from app.objects.secondclass.c_executor import Executor
from app.objects.secondclass.c_result import Result
from app.utility.depth_limit import MAX_DEPTH
from tests.many_levels import nested, walk


class TestProcessor:

    async def preprocess(self, blob):
        return base64.b64encode(blob)

    async def postprocess(self, blob):
        return str(base64.b64decode(blob), 'utf-8')


@pytest.fixture
def setup_contact_service(event_loop, data_svc, agent, ability, operation, link, adversary):
    texecutor = Executor(name='special_executor', platform='darwin', command='whoami', payloads=['wifi.sh'])
    tability = ability(tactic='discovery', technique_id='T1033', technique_name='Find', name='test',
                       description='find active user', privilege=None, executors=[texecutor])
    tability.HOOKS['special_executor'] = TestProcessor()
    event_loop.run_until_complete(data_svc.store(tability))
    tagent = agent(sleep_min=10, sleep_max=60, watchdog=0, executors=['special_executor'])
    event_loop.run_until_complete(data_svc.store(tagent))
    toperation = operation(name='sample', agents=[tagent], adversary=adversary())
    tlink = link(command='', paw=tagent.paw, ability=tability, id='5212fca4-6544-49ce-a78d-a95d30e95705',
                 executor=texecutor)
    event_loop.run_until_complete(toperation.apply(tlink))
    event_loop.run_until_complete(data_svc.store(toperation))
    yield tlink


@pytest.mark.usefixtures(
    'app_svc',
    'data_svc',
    'file_svc',
    'learning_svc',
    'obfuscator'
)
class TestContactSvc:
    async def test_save_ability_hooks(self, setup_contact_service, contact_svc, event_svc):
        test_string = b'test_string'
        err_string = b'err_string'
        test_exit_code = "-1"
        link = setup_contact_service
        rest_svc = RestService()
        result = dict(
            id=link.id,
            output=str(base64.b64encode(base64.b64encode(test_string)), 'utf-8'),
            stderr=str(base64.b64encode(err_string), 'utf-8'),
            exit_code=test_exit_code,
            pid=0,
            status=0
        )
        await contact_svc._save(Result(**result))
        result = await rest_svc.display_result(dict(link_id=link.id))
        result_dict = json.loads(base64.b64decode(result['output']))

        assert result_dict['stdout'] == test_string.decode()
        assert result_dict['stderr'] == err_string.decode()
        assert result_dict['exit_code'] == test_exit_code

        # cleanup test
        try:
            os.remove(os.path.join('data', 'results', link.id))
        except FileNotFoundError:
            print('Unable to cleanup test_save_ability_hooks result file')

    async def test_save_ability_hooks_with_no_link(self, setup_contact_service, contact_svc, event_svc, file_svc):
        test_string = b'test_string'
        err_string = b'err_string'
        test_exit_code = "0"
        # Send version with link for comparison
        result = dict(
            id="12345",
            output=str(base64.b64encode(test_string), 'utf-8'),
            stderr=str(base64.b64encode(err_string), 'utf-8'),
            exit_code=test_exit_code,
            pid=0,
            status=0
        )

        await contact_svc._save(Result(**result))

        result = file_svc.read_result_file("12345")
        result_dict = json.loads(base64.b64decode(result))
        assert result_dict['stdout'] == test_string.decode()
        assert result_dict['stderr'] == err_string.decode()
        assert result_dict['exit_code'] == test_exit_code

        # cleanup test
        try:
            os.remove(os.path.join('data', 'results', '12345'))
        except FileNotFoundError:
            print('Unable to cleanup test_save_ability_hooks_with_no_link result files')


@pytest.mark.usefixtures('app_svc', 'event_svc', 'obfuscator')
class TestReportAccess:
    RED, BLUE, APP = ContactService.Access.RED, ContactService.Access.BLUE, ContactService.Access.APP

    async def _beacon(self, contact_svc, group):
        with mock.patch.object(contact_svc.get_service('event_svc'), 'fire_event', mock.AsyncMock()):
            await contact_svc.handle_heartbeat(paw='agent', group=group, contact='HTTP', platform='linux', executors=['sh'])

    def _count(self, contact_svc, *access):
        return len(contact_svc.get_report('HTTP', dict(access=access)))

    async def test_entries_stay_with_the_team_of_a_moved_and_deleted_agent(self, contact_svc, data_svc):
        await self._beacon(contact_svc, 'red')
        agent = (await data_svc.locate('agents', dict(paw='agent')))[0]
        agent.group = 'blue'  # a new group does not change who may access the agent
        await self._beacon(contact_svc, 'blue')
        await data_svc.remove('agents', dict(paw='agent'))
        assert (self._count(contact_svc, self.RED, self.APP), self._count(contact_svc, self.BLUE, self.APP)) == (2, 0)

    async def test_paw_used_by_both_teams_needs_access_to_both(self, contact_svc, data_svc):
        for group in ('red', 'blue'):
            await self._beacon(contact_svc, group)
            await data_svc.remove('agents', dict(paw='agent'))
        assert [self._count(contact_svc, team, self.APP) for team in (self.RED, self.BLUE)] == [0, 0]
        assert self._count(contact_svc, self.RED, self.BLUE, self.APP) == 2
        assert contact_svc.get_report('HTTP') == contact_svc.report['HTTP']


@pytest.mark.usefixtures('app_svc', 'event_svc', 'obfuscator')
class TestLevelsOfABeacon:
    """Where a value of an agent is kept as it came, it has only a few levels of lists and objects."""

    FIELDS = sorted({*Agent.schema.fields, 'results', 'unknown'})

    @pytest.fixture
    def send(self, contact_svc):
        async def send(profile):
            with mock.patch.object(contact_svc.get_service('event_svc'), 'fire_event', mock.AsyncMock()):
                await contact_svc.handle_heartbeat(**{**dict(contact='HTTP', platform='linux', executors=['sh']), **profile})
        return send

    async def test_every_field(self, send, data_svc):
        await send(dict(paw='known'))
        agent, = data_svc.ram['agents']
        usual, kept = dict(vars(agent)), set()
        for name in self.FIELDS:
            for kind in ('list', 'object'):
                try:
                    await send({'paw': 'known', name: json.loads(nested(2, kind, '"mark"'))})
                except Exception:  # noqa: B902  a value of a wrong kind is another matter
                    pass
                if any(part == 'mark' for _, part in walk(agent)):
                    kept.add(name)
                vars(agent).update(usual)
                data_svc.ram['agents'][:] = [agent]
                for paw in ('known', 'new'):
                    with pytest.raises(ma.ValidationError):
                        await send({'paw': paw, name: json.loads(nested(2 * MAX_DEPTH, kind))})
                    assert data_svc.ram['agents'] == [agent] and vars(agent) == usual, name
        assert len(kept) >= 17, kept


class _Contact:
    """A contact that behaves as told when it is stopped: it stops, fails, is cancelled or never gets done."""

    def __init__(self, behaviour):
        self.name = behaviour
        self.behaviour = behaviour
        self.stopped = False

    async def stop(self):
        if self.behaviour == 'fails':
            raise OSError('mock error')
        if self.behaviour == 'is cancelled':
            raise asyncio.CancelledError
        if self.behaviour == 'hangs':
            await asyncio.Event().wait()
        self.stopped = True


class TestDeregisterContacts:
    @pytest.mark.parametrize('bad', ['fails', 'is cancelled', 'hangs'])
    async def test_one_bad_contact_keeps_no_other_open(self, monkeypatch, bad):
        monkeypatch.setattr('app.service.contact_svc.STOP_TIMEOUT', 0.2, raising=False)
        svc = ContactService()
        svc.log = mock.Mock()
        without_stop = mock.Mock(spec=['name'])  # a contact need not have a stop method
        svc.contacts = [_Contact('stops'), _Contact(bad), without_stop, _Contact('stops')]

        await asyncio.wait_for(svc.deregister_contacts(), timeout=5)

        assert [contact.stopped for contact in (svc.contacts[0], svc.contacts[3])] == [True, True]
        assert [bad in call.args[0] for call in svc.log.error.mock_calls] == [True]

    async def test_no_contacts(self):
        svc = ContactService()
        await svc.deregister_contacts()
