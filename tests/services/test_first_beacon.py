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

"""A new agent is always checked in and gets the abilities that the settings name for it, whatever is wrong with one of them.

The settings are found by watching a check-in, the fields of an ability in its schema.
"""

import json
from unittest import mock

import marshmallow as ma
import pytest

from app.objects.c_ability import Ability
from app.objects.c_agent import Agent
from app.objects.c_obfuscator import Obfuscator
from app.objects.secondclass.c_executor import Executor
from app.service.app_svc import AppService
from app.service.contact_svc import ContactService
from app.service.data_svc import DataService
from app.service.knowledge_svc import KnowledgeService
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld

NOT_A_VALUE = (None, '', 'unknown', 0, [])
FIELDS = [(cls, field.name) for cls in (Ability, Executor) for field in cls.schema.load_fields.values()
          if field.name not in ('ability_id', 'executors', 'access')]  # by these it is found


def _ability(name, **executor):
    return Ability(ability_id=name, name=name, tactic='discovery', executors=[
        Executor(**{**dict(name='sh', platform='linux', command='echo %s' % name), **executor})])


@pytest.fixture
async def check_in(monkeypatch):
    """Checks in a new agent with these abilities in each setting -> the commands it gets. The names of the settings are in
    check_in.settings."""
    settings = {}

    def get_config(prop=None, name=None):
        return settings.setdefault(prop, None) if name == 'agents' and prop.endswith('_abilities') else config[name or 'main'].get(prop)

    async def run(*abilities):
        data_svc.ram['agents'].clear()
        data_svc.ram['abilities'][:] = abilities
        settings.update({name: [ability.ability_id for ability in abilities] for name in settings})
        agent, instructions = await contact_svc.handle_heartbeat(paw='agent', platform='linux', executors=['sh'], contact='HTTP',
                                                                 server='http://localhost:8888', deadman_enabled=True)
        assert data_svc.ram['agents'] == [agent]
        json.dumps([instruction.display for instruction in instructions])
        return [BaseWorld.decode_bytes(instruction.command) for instruction in instructions]

    config = dict(main={}, agents=dict(sleep_min=30, sleep_max=60, watchdog=0, untrusted_timer=90))
    monkeypatch.setattr(BaseService, '_services', dict(event_svc=mock.Mock(fire_event=mock.AsyncMock()), file_svc=mock.Mock()))
    monkeypatch.setattr(BaseWorld, '_app_configuration', config)
    AppService(None)
    KnowledgeService()
    contact_svc, data_svc = ContactService(), DataService()
    await data_svc.store(Obfuscator(name='plain-text', description='', module='app.obfuscators.plain_text'))
    monkeypatch.setattr(Agent, 'get_config', staticmethod(get_config))
    await run()
    run.settings = settings
    return run


class TestFirstBeacon:
    async def test_the_settings_and_fields_are_found(self, check_in):
        assert sorted(check_in.settings) == ['bootstrap_abilities', 'deadman_abilities']
        assert len(FIELDS) >= 25
        assert all(isinstance(cls.schema.fields[name], ma.fields.Field) for cls, name in FIELDS)

    async def test_an_ability_without_a_command_is_left_out(self, check_in, caplog):
        assert await check_in(_ability('one'), _ability('broken', command=None), _ability('two')) == ['echo one', 'echo two'] * 2
        assert 'ERROR' not in caplog.text

    async def test_another_executor_of_an_ability_is_used_if_one_has_no_command(self, check_in):
        with mock.patch.object(Ability, 'find_executors', lambda self, *_: list(self.executors)):
            ability = _ability('one', command=None)
            ability.add_executor(Executor(name='bash', platform='linux', command='echo bash'))
            assert await check_in(ability) == ['echo bash'] * 2

    @pytest.mark.parametrize('cls, name', FIELDS, ids=lambda value: getattr(value, '__name__', value))
    async def test_an_ability_with_a_wrong_field_does_not_keep_the_others_away(self, check_in, cls, name):
        for value in NOT_A_VALUE:
            broken = _ability('broken')
            setattr(broken if cls is Ability else next(broken.executors), name, value)
            commands = await check_in(_ability('one'), broken, _ability('two'))
            assert [command for command in commands if command in ('echo one', 'echo two')] == ['echo one', 'echo two'] * 2, value

    async def test_an_ability_that_fails_is_named_in_the_log(self, check_in, caplog):
        broken = _ability('broken')
        broken.privilege = 'unknown'
        await check_in(broken)
        assert all('broken of %s left out' % setting in caplog.text for setting in check_in.settings)
