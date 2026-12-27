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

import copy
import glob
import importlib.util
import inspect
import itertools
import json
import logging
import pathlib
import re
import sys
import traceback

import marshmallow as ma
import pytest
import yaml

from unittest import mock
from unittest.mock import patch, call

from app.objects.c_ability import Ability, AbilitySchema
from app.objects.c_adversary import Adversary, AdversarySchema, DEFAULT_OBJECTIVE_ID, StepMetadataSchema, StepSchema
from app.objects.c_agent import Agent
from app.objects.c_obfuscator import Obfuscator
from app.objects.c_objective import LimitsSchema, Objective, ObjectiveSchema
from app.objects.c_operation import Operation
from app.objects.c_planner import Planner, PlannerLoadSchema
from app.objects.c_plugin import Plugin
from app.objects.c_source import Source, SourceSchema
from app.objects.secondclass.c_executor import Executor, ExecutorSchema
from app.objects.secondclass.c_fact import Fact, WILDCARD_STRING
from app.objects.secondclass.c_link import Link
from app.objects.secondclass.c_relationship import Relationship
from app.service.data_svc import DataService
from app.service.file_svc import FileSvc
from app.service.planning_svc import PlanningService
from app.utility.base_object import BaseObject
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld
from tests.wrong_kinds import KINDS


PAYLOAD_ID = '4c4a1d0e-7c7e-4a52-9a52-2b8b1f7f0a11'
PAYLOAD_CONFIG_YAMLS = {
    'path1': [yaml.safe_load('''
---
id: testid1
name: Plugin1 Payloads
standard_payloads:
  file.exe:
    description: file desc
    id: fileid1
  file.ps1:
    description: file desc
    id: fileid2
special_payloads:
  file.go:
    description: file desc
    id: specialid1
    service: stockpile_svc
    function: funcname
extensions:
  .donut: plugins.stockpile.app.donut.donut_handler
''')],
    'path2': [yaml.safe_load('''
---
id: testid2
name: Plugin1 Payloads 2
standard_payloads:
  file.py:
    description: file desc
    id: fileid3
  file.txt:
    description: file desc
    id: fileid4
special_payloads:
  file.cpp:
    description: file desc
    id: specialid2
    service: stockpile_svc
    function: funcname
''')],
    'path3': [yaml.safe_load('''
---
id: testid3
name: Plugin2 Payloads
special_payloads:
  special.py:
    description: file desc
    id: specialid3
    service: stockpile_svc
    function: funcname
  file.cpp:
    description: overridden desc
    id: overridden
    service: stockpile_svc
    function: overridden
extensions:
  .testext: handler
''')],
}


ABILITY_YAMLS = {
    'plugins/testing/data/discovery/764efa883dda1e11db47671c4a3bbd9e.yml': [yaml.safe_load('''
---

- id: 764efa883dda1e11db47671c4a3bbd9e
  name: Find deletable dirs (per user)
  description: Discover all directories containing deletable files by user
  tactic: discovery
  technique:
    attack_id: T1082
    name: System Information Discovery
  platforms:
    darwin:
      sh:
        command: |
          testcommand
    linux:
      sh:
        command: |
          testcommand
''')],
    'plugins/testing/data/discovery/848aa201-4b00-4f08-ae3a-3e84dfb5065c.yml': [yaml.safe_load('''
---

- id: 848aa201-4b00-4f08-ae3a-3e84dfb5065c
  name: Find deletable dirs (per user)
  description: Discover all directories containing deletable files by user
  tactic: discovery
  technique:
    attack_id: T1082
    name: System Information Discovery
  platforms:
    darwin:
      sh:
        command: |
          testcommand
    linux:
      sh:
        command: |
          testcommand
''')],
    'plugins/testing/data/discovery/101.yml': [yaml.safe_load('''
---

- id: 101
  name: Find deletable dirs (per user)
  description: Discover all directories containing deletable files by user
  tactic: purposefullywrongtactic
  technique:
    attack_id: T1082
    name: System Information Discovery
  platforms:
    darwin:
      sh:
        command: |
          testcommand
    linux:
      sh:
        command: |
          testcommand
''')],
    'plugins/testing/data/discovery/102.yml': [yaml.safe_load('''
malformed
''')],
}


def strip_payload_yaml(path):
    return PAYLOAD_CONFIG_YAMLS.get(path, [])


def strip_ability_yaml(path):
    return ABILITY_YAMLS.get(path, [])


@pytest.mark.usefixtures('own_config', 'data_svc', 'file_svc')
class TestDataService:
    mock_payload_config = dict()

    def test_no_duplicate_adversary(self, event_loop, data_svc):
        event_loop.run_until_complete(data_svc.store(
            Adversary(adversary_id='123', name='test', description='test adversary', atomic_ordering=list())
        ))
        event_loop.run_until_complete(data_svc.store(
            Adversary(adversary_id='123', name='test', description='test adversary', atomic_ordering=list())
        ))
        adversaries = event_loop.run_until_complete(data_svc.locate('adversaries'))

        assert len(adversaries) == 1
        for x in adversaries:
            json.dumps(x.display)

    def test_no_duplicate_planner(self, event_loop, data_svc):
        event_loop.run_until_complete(data_svc.store(Planner(name='test', planner_id='some_id', module='some.path.here', params=None, description='description')))
        event_loop.run_until_complete(data_svc.store(Planner(name='test', planner_id='some_id', module='some.path.here', params=None, description='description')))
        planners = event_loop.run_until_complete(data_svc.locate('planners'))

        assert len(planners) == 1
        for x in planners:
            json.dumps(x.display)

    def test_multiple_agents(self, event_loop, init_base_world, data_svc):
        event_loop.run_until_complete(data_svc.store(Agent(sleep_min=2, sleep_max=8, watchdog=0)))
        event_loop.run_until_complete(data_svc.store(Agent(sleep_min=2, sleep_max=8, watchdog=0)))
        agents = event_loop.run_until_complete(data_svc.locate('agents'))

        assert len(agents) == 2
        for x in agents:
            json.dumps(x.display)

    def test_no_duplicate_ability(self, event_loop, data_svc):
        executor = Executor(name='special_executor', platform='darwin', command='whoami', payloads=['wifi.sh'])
        event_loop.run_until_complete(data_svc.store(
            Ability(ability_id='123', tactic='discovery', technique_id='1', technique_name='T1033', name='test',
                    description='find active user', privilege=None, executors=[executor])
        ))
        event_loop.run_until_complete(data_svc.store(
            Ability(ability_id='123', tactic='discovery', technique_id='1', technique_name='T1033', name='test',
                    description='find active user', privilege=None, executors=[executor])
        ))
        abilities = event_loop.run_until_complete(data_svc.locate('abilities'))

        assert len(abilities) == 1

    def test_operation(self, event_loop, data_svc):
        adversary = event_loop.run_until_complete(data_svc.store(
            Adversary(adversary_id='123', name='test', description='test adversary', atomic_ordering=list())
        ))
        event_loop.run_until_complete(data_svc.store(Operation(name='my first op', agents=[], adversary=adversary)))

        operations = event_loop.run_until_complete(data_svc.locate('operations'))
        assert len(operations) == 1
        for x in operations:
            json.dumps(x.display)

    def test_remove(self, event_loop, data_svc):
        a1 = event_loop.run_until_complete(data_svc.store(Agent(sleep_min=2, sleep_max=8, watchdog=0)))
        agents = event_loop.run_until_complete(data_svc.locate('agents', match=dict(paw=a1.paw)))
        assert len(agents) == 1
        event_loop.run_until_complete(data_svc.remove('agents', match=dict(paw=a1.paw)))
        agents = event_loop.run_until_complete(data_svc.locate('agents', match=dict(paw=a1.paw)))
        assert len(agents) == 0

    def test_no_autogen_cleanup_cmds(self, event_loop, init_base_world, data_svc, file_svc):
        cleanup_executor = Executor(name='sh', platform='linux', cleanup='rm #{payload}')
        event_loop.run_until_complete(data_svc.store(
            Ability(ability_id='4cd4eb44-29a7-4259-91ae-e457b283a880', tactic='defense-evasion', technique_id='T1070.004',
                    technique_name='Indicator Removal on Host: File Deletion', name='Delete payload',
                    description='Remove a downloaded payload file', privilege=None, executors=[cleanup_executor])
        ))
        executor = Executor(name='special_executor', platform='darwin', command='whoami', payloads=['wifi.sh'])
        event_loop.run_until_complete(data_svc.store(
            Ability(ability_id='123', tactic='discovery', technique_id='1', technique_name='T1033', name='test',
                    description='find active user', privilege=None, executors=[executor])
        ))
        event_loop.run_until_complete(data_svc._verify_abilities())
        abilities = event_loop.run_until_complete(data_svc.locate('abilities', dict(ability_id='123')))

        for ability in abilities:
            for executor in ability.executors:
                assert not executor.cleanup

    @mock.patch.object(BaseWorld, 'strip_yml', wraps=strip_payload_yaml)
    @mock.patch.object(DataService, '_apply_special_payload_hooks', return_value=None)
    @mock.patch.object(DataService, '_apply_special_extension_hooks', return_value=None)
    def test_load_payloads(self, mock_ext_hooks, mock_payload_hooks, mock_strip_yml, event_loop, data_svc):
        def _mock_apply_payload_config(config=None, **_):
            TestDataService.mock_payload_config = config

        test_plugin = Plugin(data_dir='test_plugin/data')
        test_plugin2 = Plugin(data_dir='test_plugin2/data')
        with patch.object(glob, 'iglob', return_value=['path1', 'path2']) as mock_iglob:
            with patch.object(BaseWorld, 'apply_config', wraps=_mock_apply_payload_config) as mock_apply_config:
                with patch.object(DataService, 'get_config', return_value=self.mock_payload_config):
                    event_loop.run_until_complete(data_svc._load_payloads(test_plugin))
        mock_iglob.assert_called_once_with('test_plugin/data/payloads/*.yml', recursive=False)
        mock_strip_yml.assert_has_calls([call('path1'), call('path2')])
        mock_payload_hooks.assert_has_calls([
            call(PAYLOAD_CONFIG_YAMLS['path1'][0]['special_payloads']),
            call(PAYLOAD_CONFIG_YAMLS['path2'][0]['special_payloads']),
        ], any_order=True)
        mock_ext_hooks.assert_has_calls([
            call(PAYLOAD_CONFIG_YAMLS['path1'][0]['extensions']),
        ], any_order=True)

        expected_config_part1 = {
            'standard_payloads': {
                'file.exe': PAYLOAD_CONFIG_YAMLS['path1'][0]['standard_payloads']['file.exe'],
                'file.ps1': PAYLOAD_CONFIG_YAMLS['path1'][0]['standard_payloads']['file.ps1'],
                'file.py': PAYLOAD_CONFIG_YAMLS['path2'][0]['standard_payloads']['file.py'],
                'file.txt': PAYLOAD_CONFIG_YAMLS['path2'][0]['standard_payloads']['file.txt'],
            },
            'special_payloads': {
                'file.go': PAYLOAD_CONFIG_YAMLS['path1'][0]['special_payloads']['file.go'],
                'file.cpp': PAYLOAD_CONFIG_YAMLS['path2'][0]['special_payloads']['file.cpp'],
            },
            'extensions': {
                '.donut': PAYLOAD_CONFIG_YAMLS['path1'][0]['extensions']['.donut'],
            }
        }
        mock_apply_config.assert_called_once_with(name='payloads', config=expected_config_part1)

        with patch.object(glob, 'iglob', return_value=['path3']) as mock_iglob2:
            with patch.object(BaseWorld, 'apply_config', wraps=_mock_apply_payload_config) as mock_apply_config2:
                with patch.object(DataService, 'get_config', return_value=self.mock_payload_config):
                    event_loop.run_until_complete(data_svc._load_payloads(test_plugin2))
        mock_iglob2.assert_called_once_with('test_plugin2/data/payloads/*.yml', recursive=False)
        mock_strip_yml.assert_called_with('path3')
        mock_payload_hooks.assert_called_with(PAYLOAD_CONFIG_YAMLS['path3'][0]['special_payloads'])
        mock_ext_hooks.assert_called_with(PAYLOAD_CONFIG_YAMLS['path3'][0]['extensions'])

        expected_config_part2 = {
            'standard_payloads': {
                'file.exe': PAYLOAD_CONFIG_YAMLS['path1'][0]['standard_payloads']['file.exe'],
                'file.ps1': PAYLOAD_CONFIG_YAMLS['path1'][0]['standard_payloads']['file.ps1'],
                'file.py': PAYLOAD_CONFIG_YAMLS['path2'][0]['standard_payloads']['file.py'],
                'file.txt': PAYLOAD_CONFIG_YAMLS['path2'][0]['standard_payloads']['file.txt'],
            },
            'special_payloads': {
                'file.go': PAYLOAD_CONFIG_YAMLS['path1'][0]['special_payloads']['file.go'],
                # test override
                'file.cpp': PAYLOAD_CONFIG_YAMLS['path3'][0]['special_payloads']['file.cpp'],
                'special.py': PAYLOAD_CONFIG_YAMLS['path3'][0]['special_payloads']['special.py'],
            },
            'extensions': {
                '.donut': PAYLOAD_CONFIG_YAMLS['path1'][0]['extensions']['.donut'],
                '.testext': PAYLOAD_CONFIG_YAMLS['path3'][0]['extensions']['.testext'],
            }
        }
        mock_apply_config2.assert_called_once_with(name='payloads', config=expected_config_part2)

    @mock.patch.object(logging.Logger, 'warn')
    @mock.patch.object(BaseWorld, 'strip_yml', wraps=strip_ability_yaml)
    async def test_load_ability_file(self, mock_strip_yml, mock_warn, data_svc):
        want_executors = [
            Executor(name='sh', platform='darwin', command='testcommand',
                     code=None, language=None, build_target=None,
                     payloads=None, uploads=None, timeout=60,
                     parsers=[], cleanup=None, variations=[]),
            Executor(name='sh', platform='linux', command='testcommand',
                     code=None, language=None, build_target=None,
                     payloads=None, uploads=None, timeout=60,
                     parsers=[], cleanup=None, variations=[])
        ]
        with patch.object(DataService, '_create_ability', return_value=None) as mock_create_ability:
            await data_svc.load_ability_file('plugins/testing/data/discovery/764efa883dda1e11db47671c4a3bbd9e.yml', BaseWorld.Access.RED)
            mock_create_ability.assert_called_once_with(ability_id='764efa883dda1e11db47671c4a3bbd9e', name='Find deletable dirs (per user)',
                                                        description='Discover all directories containing deletable files by user',
                                                        tactic='discovery', technique_id='T1082', technique_name='System Information Discovery',
                                                        executors=want_executors, requirements=[], privilege=None,
                                                        repeatable=False, buckets=['discovery'], access=BaseWorld.Access.RED, singleton=False, plugin='testing')

        with patch.object(DataService, '_create_ability', return_value=None) as mock_create_ability:
            await data_svc.load_ability_file('plugins/testing/data/discovery/848aa201-4b00-4f08-ae3a-3e84dfb5065c.yml', BaseWorld.Access.RED)
            mock_create_ability.assert_called_once_with(ability_id='848aa201-4b00-4f08-ae3a-3e84dfb5065c', name='Find deletable dirs (per user)',
                                                        description='Discover all directories containing deletable files by user',
                                                        tactic='discovery', technique_id='T1082', technique_name='System Information Discovery',
                                                        executors=want_executors, requirements=[], privilege=None,
                                                        repeatable=False, buckets=['discovery'], access=BaseWorld.Access.RED, singleton=False, plugin='testing')

        with patch.object(DataService, '_create_ability', return_value=None) as mock_create_ability:
            await data_svc.load_ability_file('plugins/testing/data/discovery/101.yml', BaseWorld.Access.RED)
            mock_warn.assert_any_call('Tactic for ability=101 is not in the ability file path plugins/testing/data/discovery/101.yml.')
            mock_warn.assert_called_with('Please check that the ability is labeled with the correct tactic and is in the correct location.')
            mock_create_ability.assert_called_once_with(ability_id='101', name='Find deletable dirs (per user)',
                                                        description='Discover all directories containing deletable files by user',
                                                        tactic='purposefullywrongtactic', technique_id='T1082', technique_name='System Information Discovery',
                                                        executors=want_executors, requirements=[], privilege=None,
                                                        repeatable=False, buckets=['purposefullywrongtactic'], access=BaseWorld.Access.RED, singleton=False, plugin='testing')

        with patch.object(DataService, '_create_ability', return_value=None) as mock_create_ability:
            with patch.object(logging.Logger, 'error') as mock_error:
                await data_svc.load_ability_file('plugins/testing/data/discovery/102.yml', BaseWorld.Access.RED)
                mock_create_ability.assert_not_called()
                assert mock_error.called

        # Test exception
        with patch.object(DataService, '_create_ability', side_effect=Exception('mockexception')):
            with patch.object(logging.Logger, 'exception') as mock_exception:
                await data_svc.load_ability_file('plugins/testing/data/discovery/101.yml', BaseWorld.Access.RED)
                mock_exception.assert_called_once_with(mock.ANY)
                assert 'Failed to load ability file plugins/testing/data/discovery/101.yml' in mock_exception.call_args.args[0]

    @pytest.mark.parametrize('field', [name for name in AbilitySchema().fields if name not in ('ability_id', 'executors')])
    @pytest.mark.parametrize('null', [True, False])
    async def test_load_ability_file_without_a_value(self, tmp_path, data_svc, field, null):
        """An ability needs an id and executors, any other field can be null or left out."""
        ability_id = f'without-{field}-{null}'
        ability = Ability(ability_id=ability_id, name='test', description='test', tactic='discovery', technique_id='T1033',
                          technique_name='test', executors=[Executor(name='sh', platform='linux', command='id')])
        entry = AbilitySchema().dump(ability)
        entry['id'] = entry.pop('ability_id')
        entry.pop(field)
        if null:
            entry[field] = None
        path = tmp_path / 'discovery.yml'
        path.write_text(yaml.dump([entry]))
        await data_svc.load_ability_file(str(path), BaseWorld.Access.RED)
        assert len(await data_svc.locate('abilities', dict(ability_id=ability_id))) == 1

    async def test_remove_records_nothing_on_what_belongs_to_no_object(self, data_svc, knowledge_svc, fire_event_mock):
        """An agent chooses its paw, also the text that facts without a source have as their source."""
        agent, fact = Agent(paw=WILDCARD_STRING, sleep_min=1, sleep_max=2, watchdog=0), Fact('trait', 'value', source=WILDCARD_STRING)
        agent.access = BaseWorld.Access.RED
        await data_svc.store(agent)
        await knowledge_svc.add_fact(fact)
        await data_svc.remove('agents', dict(paw=WILDCARD_STRING))
        assert await data_svc.locate('agents', dict(paw=WILDCARD_STRING)) == []
        assert fact.access == BaseWorld.Access.APP

    async def test_all_removed_operations_know_it_at_once(self, data_svc, knowledge_svc, fire_event_mock, monkeypatch):
        """One call can remove several operations. Each may still run, also while the call waits or when it fails."""
        operations = [await self._store_with_id(data_svc, 'operations', name, BaseWorld.Access.RED) for name in ('first', 'second')]
        kept = await self._store_with_id(data_svc, 'operations', 'kept', BaseWorld.Access.RED)
        seen = []

        async def _fail(*_):
            seen.append([operation.is_deleted for operation in operations])
            raise RuntimeError('It cannot be recorded.')

        monkeypatch.setattr(knowledge_svc, 'record_access', _fail)
        await data_svc.remove('operations', dict(id=('first', 'second')))
        assert seen == [[True, True]]
        assert [operation.is_deleted for operation in operations] == [True, True] and not kept.is_deleted
        assert await data_svc.locate('operations', dict(id=('first', 'second', 'kept'))) == [kept]

    @staticmethod
    async def _store_with_id(data_svc, kind, object_id, access, source=None):
        obj = {'agents': lambda: Agent(paw=object_id, sleep_min=1, sleep_max=2, watchdog=0),
               'operations': lambda: Operation(id=object_id, name=object_id, source=source),
               'sources': lambda: Source(id=object_id, name=object_id, facts=[])}[kind]()
        obj.access = access
        return await data_svc.store(obj)

    @pytest.mark.parametrize('kind, first', [('agents', 'owner'), ('agents', 'other'), ('operations', 'other'), ('sources', 'other')])
    async def test_remove_keeps_the_facts_of_a_link_with_its_agent(self, data_svc, knowledge_svc, fire_event_mock, kind, first):
        """The other team has an object whose id is that of a link that the agent got."""
        owner = await self._store_with_id(data_svc, 'agents', 'paw', BaseWorld.Access.RED)
        executor = Executor('sh', 'linux')
        ability = Ability(ability_id='ability', executors=[executor])
        owner.links.extend(Link(id=link_id, paw='paw', command='', executor=executor, ability=ability) for link_id in ('first', 'link'))
        await self._store_with_id(data_svc, kind, 'link', BaseWorld.Access.BLUE)
        fact = Fact('trait', '%s %s' % (kind, first), source='link')
        await knowledge_svc.add_fact(fact)

        removals = {'owner': ('agents', dict(paw='paw')), 'other': (kind, dict(paw='link') if kind == 'agents' else dict(id='link'))}
        await data_svc.remove(*removals.pop(first))
        assert fact.access == (BaseWorld.Access.RED if first == 'owner' else BaseWorld.Access.APP)
        for removal in removals.values():
            await data_svc.remove(*removal)
        assert fact.access == BaseWorld.Access.RED

    @pytest.mark.parametrize('new_agent', [False, True])
    async def test_what_a_link_finds_after_its_agent_was_removed(self, data_svc, knowledge_svc, fire_event_mock, new_agent):
        """The results of a link may still be read when its agent is removed. They stay with its team, also when a new agent
        of the other team has the same paw."""
        agent = await self._store_with_id(data_svc, 'agents', 'late paw', BaseWorld.Access.BLUE)
        executor = Executor('sh', 'linux')
        link = Link(id='late link', paw=agent.paw, command='', executor=executor, ability=Ability(ability_id='ability', executors=[executor]))
        agent.links.append(link)
        await data_svc.remove('agents', dict(paw=agent.paw))
        if new_agent:
            await self._store_with_id(data_svc, 'agents', 'late paw', BaseWorld.Access.RED)
        await link.create_relationships([Relationship(Fact('one', '1'), 'has', Fact('two', '2'))], None)
        await data_svc.remove('agents', dict(paw=agent.paw))
        facts = await knowledge_svc.get_facts(dict(source=link.id))  # also finds what was added without a source
        assert [fact.access.name for fact in facts if fact.source == link.id] == ['BLUE', 'BLUE']
        assert [item.access.name for item in await knowledge_svc.get_relationships(dict(origin=link.id))] == ['BLUE']

    @pytest.mark.parametrize('used_by', ['stored source', 'copy in another operation', 'operation'])
    async def test_remove_records_nothing_on_facts_in_use(self, data_svc, knowledge_svc, fire_event_mock, used_by):
        """The facts of a fact source or operation that is still there stay as they are when another object goes."""
        red, blue, used = BaseWorld.Access.RED, BaseWorld.Access.BLUE, 'used by ' + used_by
        fact = Fact('trait', 'value', source=used)
        await knowledge_svc.add_fact(fact)
        if used_by == 'operation':
            await self._store_with_id(data_svc, 'operations', used, red)
            await self._store_with_id(data_svc, 'agents', used, blue)
            await data_svc.remove('agents', dict(paw=used))
        else:
            source = Source(id=used, name='used', facts=[])
            if used_by == 'stored source':
                await data_svc.store(source)
            else:
                await self._store_with_id(data_svc, 'operations', 'other', blue, source)
            await self._store_with_id(data_svc, 'operations', 'removed', red, source)
            await data_svc.remove('operations', dict(id='removed'))
        assert fact.access == BaseWorld.Access.APP

    @pytest.mark.parametrize('value', [*KINDS.values(), '', [], {}, 'maybe', 0, 'no', 1.5])
    async def test_ability_file_with_any_value_for_its_flags_is_loaded(self, data_svc, tmp_path, value):
        """Every flag of an ability, found in its schema. A value that is no flag counts as none, and a line in the log names it. The
        other abilities in the file are loaded too."""
        flags = [name for name, field in Ability.schema.fields.items() if isinstance(field, ma.fields.Boolean)]
        assert len(flags) >= 3, 'Fewer than on the day this test was written.'
        (tmp_path / 'discovery').mkdir()
        path, defaults = tmp_path / 'discovery' / 'flags.yml', Ability(ability_id='default')
        for flag in flags:
            data_svc, field = copy.copy(data_svc), Ability.schema.fields[flag]
            data_svc.ram = dict(abilities=[])
            path.write_text(yaml.dump([dict(id='first', name='first', tactic='discovery', executors=[], **{flag: value}),
                                       dict(id='second', name='second', tactic='discovery', executors=[])]))
            with patch.object(data_svc, 'log') as log:
                await data_svc.load_ability_file(str(path), BaseWorld.Access.RED)
            assert [ability.ability_id for ability in data_svc.ram['abilities']] == ['first', 'second'], flag
            try:
                expected, warnings = field.deserialize(value) if value is not None else None, 0
            except ma.ValidationError:
                expected, warnings = getattr(defaults, flag), 1
            assert getattr(data_svc.ram['abilities'][0], flag) is expected, flag
            assert log.warning.call_count == warnings and all(part in str(log.warning.call_args) for part in [flag, 'first'] * warnings)
            assert not log.exception.called

    @pytest.mark.parametrize('value, expected', [('false', False), ('true', True), (False, False), (True, True), (None, None)])
    async def test_load_ability_file_converts_flags(self, data_svc, value, expected):
        flags = dict(repeatable=value, singleton=value, delete_payload=value)
        ability = dict(id='123', tactic='discovery', technique_id='T1082', technique_name='name', executors=[], **flags)
        with patch.object(BaseWorld, 'strip_yml', return_value=[[ability]]), \
                patch.object(DataService, '_create_ability', return_value=None) as mock_create_ability:
            await data_svc.load_ability_file('plugins/testing/data/discovery/123.yml', BaseWorld.Access.RED)
        assert [mock_create_ability.call_args.kwargs[name] for name in flags] == [expected] * 3

    def test_get_plugin_name(self, data_svc):
        assert 'test' == data_svc._get_plugin_name('plugins/test')
        assert 'test' == data_svc._get_plugin_name('plugins/test/')
        assert 'test' == data_svc._get_plugin_name('plugins/test/data')
        assert 'test' == data_svc._get_plugin_name('plugins/test/data/abilities')
        assert 'test' == data_svc._get_plugin_name('plugins/test/data/abilities/collection/123.yml')
        assert 'test' == data_svc._get_plugin_name('/full/path/to/plugins/test/data/abilities/collection/123.yml')
        assert '' == data_svc._get_plugin_name('test')
        assert '' == data_svc._get_plugin_name('plugins')
        assert '' == data_svc._get_plugin_name('plugins/')
        assert '' == data_svc._get_plugin_name('/full/path/to/plugins')
        assert '' == data_svc._get_plugin_name('/full/path/to/plugins/')
        assert '' == data_svc._get_plugin_name('plugin/test')
        assert '' == data_svc._get_plugin_name('plugin/test/')
        assert '' == data_svc._get_plugin_name('plugin/test/data')
        assert '' == data_svc._get_plugin_name('plugin/test/data/abilities')
        assert '' == data_svc._get_plugin_name('plugin/test/data/abilities/collection/123.yml')
        assert '' == data_svc._get_plugin_name('/full/path/to/plugin/test/data/abilities/collection/123.yml')

    async def test_get_facts_from_source_logs_the_duplicate_id(self, caplog):
        """Fix test: two sources sharing an id must log that id, not lose it to a log formatting error."""
        duplicate_id = 'shared-source-id'
        data_svc = DataService()
        data_svc.ram['sources'] = [Source(id=duplicate_id, name='one', facts=[]),
                                   Source(id=duplicate_id, name='two', facts=[])]
        with caplog.at_level(logging.ERROR):
            assert await data_svc.get_facts_from_source(duplicate_id) == []
        errors = [record for record in caplog.records if record.levelno == logging.ERROR]
        assert len(errors) == 1
        assert duplicate_id in errors[0].getMessage()

    async def test_data_of_one_plugin(self, data_svc, file_svc, plugin_on_disk):
        """Loading it again does not touch anything else, and removing it leaves what belongs to others."""
        planner = 'id: %s\nname: %s\ndescription: of the plugin\nmodule: app.planners.atomic\n'
        source = 'id: %s\nname: of the plugin\nfacts: []\n'
        plugin_on_disk('one', **{
            'data/planners/a.yml': planner % ('a', 'planner a'),
            'data/planners/b.yml': planner % ('b', 'planner b'),
            'data/sources/c.yml': source % 'c',
            'data/sources/d.yml': source % 'd',
            'data/sources/broken.yml': 'id: [',
            'data/payloads/one.yml': 'standard_payloads: {one.txt: {description: a}, two.txt: {description: b}}\n',
        })
        plugin = Plugin(name='one', data_dir='plugins/one/data')
        own, other = Planner(name='planner a', planner_id='a', description='own copy'), Source(id='c', name='of another', plugin='two')
        await data_svc.store(own)
        await data_svc.store(other)
        payloads = {'standard_payloads': {'mine.txt': {}}, 'special_payloads': {}, 'extensions': {}}
        with patch.dict(BaseWorld._app_configuration, payloads=payloads):
            for _ in range(2):
                assert await data_svc.load_plugin_data(plugin) == [own, other]
                planners = {p.name: p.description for p in data_svc.ram['planners'] if p.name in ('planner a', 'planner b')}
                assert planners == {'planner a': 'own copy', 'planner b': 'of the plugin'}
                assert {s.id: s.name for s in data_svc.ram['sources'] if s.id in ('c', 'd')} == {'c': 'of another', 'd': 'of the plugin'}
                assert set(payloads['standard_payloads']) == {'mine.txt', 'one.txt', 'two.txt'}
            payloads['standard_payloads']['two.txt'] = dict(description='changed by the user')
            await data_svc.remove_plugin_data(plugin)
            assert set(payloads['standard_payloads']) == {'mine.txt', 'two.txt'}
        assert own in data_svc.ram['planners'] and other in data_svc.ram['sources']
        assert not [o for kind in data_svc.schema for o in data_svc.ram[kind] if getattr(o, 'plugin', None) == 'one']

    @pytest.mark.parametrize('own, entries', itertools.product(('own', None), ('abc', 'aba', 'aab')))
    @pytest.mark.parametrize('order', itertools.permutations(range(3)), ids=str)
    async def test_payload_settings_of_a_plugin_that_goes(self, data_svc, plugin_on_disk, own, entries, order):
        """What it has replaced is back: the entry of a plugin that is still there, or that of the user. Only that one is saved."""
        def in_settings(settings):
            return settings['standard_payloads'].get('text')

        names = ['p%d' % number for number in range(len(entries))]
        for name, entry in zip(names, entries):
            plugin_on_disk(name, **{'data/payloads/settings.yml': 'standard_payloads: {text: %s}\n' % entry})
        settings = dict(standard_payloads=dict(text=own) if own else {}, special_payloads={}, extensions={})
        with patch.dict(BaseWorld._app_configuration, payloads=settings):
            for _ in range(2):
                there = {}
                for name, entry in zip(names, entries):
                    await data_svc.load_plugin_data(Plugin(name=name, data_dir='plugins/%s/data' % name))
                    there[name] = entry
                    assert (in_settings(settings), in_settings(data_svc.get_payloads_config_to_save())) == (entry, own)
                for number in order:
                    await data_svc.remove_plugin_data(Plugin(name=names[number]))
                    del there[names[number]]
                    assert in_settings(settings) == next(reversed(there.values()), own)
                    assert in_settings(data_svc.get_payloads_config_to_save()) == own

    async def test_a_refused_adversary_file_does_not_stop_the_others(self, data_svc, tmp_path):
        (tmp_path / 'adversaries').mkdir()
        contents = dict(a_good='atomic_ordering: ["1"]', b_shape='atomic_ordering: [{metadata: {}}]',
                        c_yaml='atomic_ordering: [', d_good='atomic_ordering: [{ability_id: "1", metadata: {step_id: x}}]')
        for name, content in contents.items():
            (tmp_path / 'adversaries' / f'{name}.yml').write_text(f'id: {name}\nname: {name}\n{content}\n')
        with patch.object(data_svc, 'log') as log:
            await data_svc._load_adversaries(Plugin(data_dir=str(tmp_path), access=BaseWorld.Access.RED))
        loaded = [adversary.adversary_id for adversary in await data_svc.locate('adversaries')]
        assert {name: name in loaded for name in contents} == dict(a_good=True, b_shape=False, c_yaml=False, d_good=True)
        logged = ' '.join(str(argument) for entry in log.error.call_args_list for argument in entry.args)
        assert log.error.call_count == 2 and 'b_shape.yml' in logged and 'c_yaml.yml' in logged

    @pytest.mark.parametrize('module', ['app.planners.atomic', 'app.planners.other'])
    async def test_two_planner_files_with_the_same_id_are_two_planners(self, data_svc, tmp_path, module):
        """Whoever copies the file of a planner and changes its name has both, also when only the values are other ones."""
        data_svc, planner = copy.copy(data_svc), 'id: "1"\nname: %s\nmodule: %s\nparams: {depth: %d}\n'
        data_svc.ram = dict(planners=[])
        (tmp_path / 'planners').mkdir()
        (tmp_path / 'planners' / 'a.yml').write_text(planner % ('first', 'app.planners.atomic', 1))
        (tmp_path / 'planners' / 'b.yml').write_text(planner % ('second', module, 2))
        for _ in range(2):  # the second time as after a restart, with the planners of the saved state
            await data_svc._load_planners(Plugin(data_dir=str(tmp_path), access=BaseWorld.Access.RED))
            assert {p.name: (p.module, p.params) for p in data_svc.ram['planners']} == {
                'first': ('app.planners.atomic', dict(depth=1)), 'second': (module, dict(depth=2))}
            assert len(data_svc.ram['planners']) == 2

    async def test_only_the_atomic_planner_of_core_is_marked_for_steps(self, data_svc):
        await data_svc._load_planners(Plugin(data_dir='data', access=BaseWorld.Access.RED))
        planner = (await data_svc.locate('planners', dict(name='atomic')))[0]
        assert planner.supports_steps and planner.display['supports_steps']
        assert not Planner(name='another').supports_steps

    async def test_an_updated_planner_file_changes_the_mark(self, data_svc):
        for mark in (False, True):
            await data_svc.store(Planner(planner_id='marked', name='marked', supports_steps=mark))
            assert (await data_svc.locate('planners', dict(planner_id='marked')))[0].supports_steps is mark

    @pytest.mark.parametrize('file_name, bad_file', [
        ('bad.yml', 'id: bad\nname: bad\nlimits: {max_steps: ten}\n'),
        ('bad.yml', 'name: no id\nlimits: {max_step: 10}\n'),
        ('bad.yml', 'id: bad\nname: [\n'),
        ('bad.yml', 'bad'),
        ('other-name.yml', 'id: bad\nname: bad\ngoals: [{target: a, value: 5}]\n')])
    async def test_objective_file_that_cannot_be_read_blocks_only_itself(self, tmp_path, file_name, bad_file):
        data_svc = DataService()
        folder = tmp_path / 'objectives'
        folder.mkdir()
        for name in ('a', 'z'):
            (folder / f'{name}.yml').write_text(f'id: {name}\nname: {name}\nlimits: {{max_steps: 5}}\n')
        (folder / file_name).write_text(bad_file)
        # An earlier version of the objective, as restored from a saved state, must not be used either.
        await data_svc.store(Objective(id='bad', name='bad'))
        for _ in range(2):
            await data_svc._load_objectives(Plugin(data_dir=str(tmp_path), access=BaseWorld.Access.RED))
            limits = {objective.id: objective.limits for objective in await data_svc.locate('objectives')}
            assert limits == dict(a=dict(max_steps=5), z=dict(max_steps=5), bad=None)
        (folder / file_name).write_text('id: bad\nname: bad\n')
        await data_svc._load_objectives(Plugin(data_dir=str(tmp_path), access=BaseWorld.Access.RED))
        assert (await data_svc.locate('objectives', dict(id='bad')))[0].limits == {}

    async def test_default_objective_that_cannot_be_read_is_not_replaced(self, tmp_path):
        data_svc = DataService()
        (tmp_path / 'objectives').mkdir()
        (tmp_path / 'objectives' / f'{DEFAULT_OBJECTIVE_ID}.yml').write_text('name: default\nlimits: {max_steps: ten}\n')
        await data_svc._load_objectives(Plugin(data_dir=str(tmp_path)))
        await data_svc._verify_default_objective_exists()
        objectives = await data_svc.locate('objectives')
        assert [(o.id, o.name, o.limits) for o in objectives] == [(DEFAULT_OBJECTIVE_ID, 'default', None)]

    @pytest.mark.parametrize('collection, content, cause', [
        ('sources', 'name: b\nfacts: [{trait: a, value: 1}]\n', 'needs an id'),
        ('sources', 'id: b\nname: b\nrules: [{action: DENY, colour: red}]\n', 'colour'),
        ('planners', 'id: b\nname: b\nstopping_conditions: 5\n', 'stopping_conditions'),
        ('planners', 'id: b\nname: [\n', 'line 3')])
    async def test_source_or_planner_file_that_cannot_be_read(self, tmp_path, caplog, collection, content, cause):
        data_svc = DataService()
        (tmp_path / collection).mkdir()
        for name, text in dict(a='id: a\nname: a\n', b=content, z='id: z\nname: z\n').items():
            (tmp_path / collection / f'{name}.yml').write_text(text)
        await getattr(data_svc, f'_load_{collection}')(Plugin(data_dir=str(tmp_path)))
        assert {obj.name for obj in await data_svc.locate(collection)} == {'a', 'z'}
        messages = [record.getMessage() for record in caplog.records if record.levelno == logging.ERROR]
        assert len(messages) == 1 and str(tmp_path / collection / 'b.yml') in messages[0] and cause in messages[0]

    @pytest.mark.parametrize('field', ['payloads', 'uploads'])
    @pytest.mark.parametrize('names', ['[42]', '42', '[file, null]', 'file'])
    async def test_ability_file_with_a_file_name_that_is_no_text(self, tmp_path, caplog, field, names):
        data_svc = DataService()
        for name, value in dict(a='["42"]', b=names, z='[]').items():
            (tmp_path / f'{name}.yml').write_text(
                f'- id: {name}\n  name: {name}\n  platforms: {{linux: {{sh: {{command: id, {field}: {value}}}}}}}\n')
            await data_svc.load_ability_file(str(tmp_path / f'{name}.yml'), BaseWorld.Access.RED)
        assert {ability.name: [getattr(executor, field) for executor in ability.executors] for ability in await data_svc.locate('abilities')} == dict(a=[['42']], z=[[]])
        [message] = [record.getMessage() for record in caplog.records if record.levelno == logging.ERROR]
        assert str(tmp_path / 'b.yml') in message and f'{field} has to be a list of names' in message

    @pytest.mark.parametrize('values, field', [
        ('executor: {timeout: 60s}', 'timeout'), ('executor: {timeout: }', 'timeout'), ('executor: {timeout: [60]}', 'timeout'),
        ('ability: {buckets: 42}', 'buckets'), ('ability: {buckets: true}', 'buckets'), ('ability: {buckets: 2026-01-01}', 'buckets'),
        ('ability: {buckets: [own, null]}', 'buckets')])
    async def test_ability_file_with_a_value_of_another_kind(self, tmp_path, caplog, values, field):
        """No step can be made of such an ability, and an operation that has it could not go on. Text in digits is a number."""
        data_svc, wrong = DataService(), yaml.safe_load(values)
        for name in ('a', 'b', 'z'):
            of_file = wrong if name == 'b' else dict(executor=dict(timeout='30'), ability=dict(buckets=['own']))
            ability = dict(id=name, name=name, platforms=dict(linux=dict(sh=dict(command='id', **of_file.get('executor', {})))), **of_file.get('ability', {}))
            (tmp_path / f'{name}.yml').write_text(yaml.safe_dump([ability]))
            await data_svc.load_ability_file(str(tmp_path / f'{name}.yml'), BaseWorld.Access.RED)
        assert {ability.name: (ability.buckets, [executor.timeout for executor in ability.executors]) for ability in await data_svc.locate('abilities')} == \
            dict(a=(['own'], [30]), z=(['own'], [30]))
        [message] = [record.getMessage() for record in caplog.records if record.levelno == logging.ERROR]
        assert str(tmp_path / 'b.yml') in message and f'{field} has to be a ' in message

    @pytest.mark.parametrize('tactic', ['', 'tactic: ', 'tactic: ""'])
    async def test_ability_file_without_a_tactic(self, tmp_path, caplog, tactic):
        """It is in no bucket. A bucket without a name ended every operation that used the ability."""
        data_svc = DataService()
        (tmp_path / 'a.yml').write_text(f'- id: a\n  name: a\n  platforms: {{linux: {{sh: {{command: id}}}}}}\n  {tactic}\n')
        await data_svc.load_ability_file(str(tmp_path / 'a.yml'), BaseWorld.Access.RED)
        [ability] = await data_svc.locate('abilities')
        assert ability.buckets == []
        assert AbilitySchema().load(ability.display).ability_id == 'a'
        assert not [record for record in caplog.records if record.levelno == logging.ERROR]

    async def test_two_ability_files_without_a_name(self, tmp_path, caplog):
        data_svc = DataService()
        for name in ('a', 'b', 'c'):
            (tmp_path / f'{name}.yml').write_text(f'- id: {name}\n  name:\n  platforms: {{linux: {{sh: {{command: id}}}}}}\n')
            await data_svc.load_ability_file(str(tmp_path / f'{name}.yml'), BaseWorld.Access.RED)
        assert [ability.ability_id for ability in await data_svc.locate('abilities')] == ['a', 'b', 'c']
        assert not [record for record in caplog.records if record.levelno == logging.ERROR]

    async def test_objective_file_with_an_unknown_operator(self, tmp_path, caplog):
        data_svc = DataService()
        (tmp_path / 'objectives').mkdir()
        for name, operator in dict(a='=', b='=>', z='>=').items():
            (tmp_path / 'objectives' / f'{name}.yml').write_text(
                f'id: {name}\nname: {name}\ngoals: [{{target: t, value: "5", count: 1, operator: "{operator}"}}]\n')
        await data_svc._load_objectives(Plugin(data_dir=str(tmp_path)))
        assert {o.id: [goal.operator for goal in o.goals] for o in await data_svc.locate('objectives')} == dict(a=['='], b=[], z=['>='])
        assert 'b.yml' in caplog.text and 'Unknown operator "=>". Use one of these' in caplog.text
        operation = Operation(name='op', adversary=Adversary(adversary_id='adv', name='adv', objective='b'))
        assert await operation.get_start_error(data_svc) == 'The operation did not start: the objective "b" cannot be read.'


class TestUnreadableDataFiles:
    """A data file that cannot be read is named in the log and keeps no other data file from loading. The loaders and the
    folders they search come from the service itself, for core and for one plugin."""

    MIN_FOLDERS = 17
    GOOD_FILE = 'id: {0}\nname: {0}\n'
    GOOD_FILES = {  # For the folders where GOOD_FILE is not valid.
        'abilities': '- {{id: {0}, name: {0}, tactic: test, technique_id: T1, technique_name: test, executors: [{{name: sh, platform: linux, '
                     'command: run, payloads: [%s, own.made]}}]}}\n' % PAYLOAD_ID,
        'data_encoders': 'import app.data_encoders.plain_text as plain_text\n\n\ndef load():\n    encoder = plain_text.load()\n    encoder.name = "{0}"\n    return encoder\n',
        'packers': 'name = "{0}"\n\n\nasync def check_dependencies(app_svc):\n    return True\n',
        'payloads': 'standard_payloads: {{{0}: {{id: 1}}}}\nextensions: {{.made: os.path.join}}\n',
    }
    WRONG_VALUES = (None, True, 42, 'text', '', 'no\0name', [], [42], [None], ['no\0name'], {}, {42: 42})
    # An ability whose command needs the name of the payload in the full file.
    NEEDS_PAYLOAD = '- {id: needs_payload, name: needs_payload, tactic: test, executors: [{name: sh, platform: linux, command: "run #{payload:%s}"}]}\n' % PAYLOAD_ID
    WITHOUT_A_NAME = [{}]  # An ability like any other. The log says that its fields are missing.
    # Files that can be read, with every name that the loaders ask for. A list has one file after the other.
    FULL_FILES = {
        'abilities': [[dict(
            id='b', name='b', description='text', tactic='test', technique=dict(attack_id='T1', name='test'),
            privilege='User', repeatable=False, singleton=False, requirements=[{'module': [dict(source='a', edge='b')]}], buckets=['test'],
            access='RED', plugin='test', delete_payload=True,
            platforms=dict(linux=dict(sh=dict(
                command='run', cleanup='undo', code='source', language='go', build_target='program', payloads=['program', 'file'], uploads=['file'],
                timeout=60, variations=[dict(description='text', command='run')], parsers=dict(module=[dict(source='a', edge='b', target='c')])))))],
            [dict(id='b', name='b', description='text', tactic='test', technique_id='T1', technique_name='test', delete_payload=True,
                  requirements=[dict(module='module', relationship_match=[dict(source='a', edge='b')])],
                  executors=[dict(
                      name='sh', platform='linux', command='run', cleanup=['undo'], code='source', language='go', build_target='program',
                      payloads=['program', 'file'], uploads=['file'], timeout=60, variations=[dict(description='text', command='run')],
                      parsers=[dict(module='module', parserconfigs=[dict(source='a', edge='b', target='c')])], additional_info=dict(a='b'))])]],
        'adversaries': [
            dict(id='b', name='b', description='text', objective='b', tags=['text'], plugin='test', atomic_ordering=[
                'a', dict(ability_id='z', metadata=dict(step_id='1', group='text', executor_facts=dict(linux=[dict(trait='a', value='b')])))]),
            dict(adversary_id='b', name='b', phases={1: ['a']})],
        'objectives': [dict(id='b', name='b', description='text', goals=[dict(target='a', value='b', count=1, operator='==')],
                            limits=dict(max_steps=1, max_minutes=1))],
        'planners': [dict(id='b', name='b', description='text', module='module', params=dict(a='b'), stopping_conditions=[],
                          ignore_enforcement_modules=['module'], allow_repeatable_abilities=False, supports_steps=True, plugin='test')],
        'sources': [dict(
            id='b', name='b', plugin='test', facts=[dict(trait='a', value='b', score=1, technique_id='T1', limit_count=1, collected_by=['a'])],
            rules=[dict(action='DENY', trait='a', match='.*')], adjustments=dict(b=dict(trait=[dict(value='b', offset=1)])),
            relationships=[dict(source=dict(trait='a', value='b'), edge='b', target=dict(trait='a', value='b'), score=1, origin='text')])],
        'payloads': [dict(standard_payloads=dict(b=dict(id=PAYLOAD_ID, description='text', obfuscation_name=['text'])),
                          special_payloads=dict(b=dict(service='data_svc', function='locate')), extensions={'.b': 'module.part.function'})],
    }
    UNREADABLE = {'.yml': (b'[', b'text', b'\xff'), '.py': (b'(', b'raise OSError', b'')}
    # The first two get a part of an ability file, the last one reads the settings.
    SEARCH_NO_FILES = {'_load_ability_requirements', '_load_executor_parsers', '_load_extensions'}

    @classmethod
    def _get_words(cls, value):
        """Get every text that a value holds, at any depth."""
        if isinstance(value, str):
            return {value}
        if isinstance(value, dict):
            value = [*value.keys(), *value.values()]
        elif isinstance(value, BaseObject):
            value = vars(value).values()
        elif not isinstance(value, (list, tuple, set)):
            return set()
        return set().union(*(cls._get_words(part) for part in value))

    @staticmethod
    def _import_from_working_folder(name):
        """The same file name holds something else each time, so nothing may stay in the list of imported modules."""
        spec = importlib.util.spec_from_file_location(name, name.replace('.', '/') + '.py')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    @staticmethod
    async def _use(data_svc):
        """Show everything that is loaded, and plan an operation with all abilities, without buckets and by bucket. Returns those that
        give the agent a command both ways."""
        for thing in [thing for things in data_svc.ram.values() for thing in things]:
            json.dumps(thing.display)
        await data_svc.store(Obfuscator(name='plain-text', description='', module='app.obfuscators.plain_text'))  # server.py stores it
        agent = await data_svc.store(Agent(paw='one', platform='linux', executors=['sh']))
        profile = Adversary(atomic_ordering=[ability.ability_id for ability in data_svc.ram['abilities']])
        operation = Operation(name='test', agents=[agent], adversary=profile, planner=Planner(), source=Source(id='test', name='test'))
        operation.all_facts = mock.AsyncMock(return_value=[])
        planned = [await PlanningService().get_links(operation, buckets) for buckets in (None, ['test'])]  # None: like the default planner
        return set.intersection(*({link.ability.ability_id for link in links} for links in planned))

    async def _load(self, service_class, monkeypatch, then=None):
        """Load everything, like a start does. Returns every text that is stored then, and the loaders of each folder searched.
        `then` gets the service while the settings are still those of the start; what it returns is added."""
        loaders = {name for name in dir(service_class) if name.startswith('_load_')}
        searched, iglob = {}, glob.iglob

        def recording_iglob(pattern, **kwargs):
            callers = loaders & {frame.f_code.co_name for frame, _ in traceback.walk_stack(sys._getframe())}
            if callers:
                searched[pattern.split('/*')[0], pathlib.PurePath(pattern).suffix] = callers
            return sorted(iglob(pattern, **kwargs))

        with monkeypatch.context() as patch_start:
            patch_start.setattr(BaseService, '_services', {})
            patch_start.setattr(BaseWorld, '_app_configuration', dict(
                main={}, payloads=dict(standard_payloads={}, special_payloads={}, extensions={})))
            patch_start.setattr(FileSvc, '_get_encryptor', mock.Mock())  # Slow, and nothing is encrypted here.
            patch_start.setattr(glob, 'iglob', recording_iglob)
            patch_start.setattr('app.service.data_svc.import_module', self._import_from_working_folder)
            data_svc, file_svc = service_class(), FileSvc()
            await data_svc._load([Plugin(name='test', data_dir='plugins/test/data')])
            stored = self._get_words([data_svc.ram, vars(file_svc), BaseWorld._app_configuration])
            result = (await then(data_svc),) if then else ()
        assert loaders - set().union(*searched.values()) == self.SEARCH_NO_FILES
        return stored, searched, *result

    async def _find_failures(self, service_class, folder, monkeypatch, caplog):
        """Returns the folders where an unreadable file keeps another file from loading, and those where the log does not name it."""
        monkeypatch.chdir(folder)
        _, searched = await self._load(service_class, monkeypatch)
        good_names = set()
        for data_folder, suffix in searched:
            pathlib.Path(data_folder).mkdir(parents=True, exist_ok=True)
            for position in ('a', 'z'):
                name = '%s_%s' % (data_folder.replace('/', '_'), position)
                content = self.GOOD_FILES.get(pathlib.PurePath(data_folder).name, self.GOOD_FILE)
                pathlib.Path(data_folder, name + suffix).write_text(content.format(name))
                good_names.add(name)
        stored, _ = await self._load(service_class, monkeypatch)
        assert good_names <= stored, 'These need a valid example in GOOD_FILES.'
        lost, unnamed = set(), set()
        for data_folder, suffix in searched:
            unreadable_file = pathlib.Path(data_folder, 'b' + suffix)
            for content in self.UNREADABLE[suffix]:
                unreadable_file.write_bytes(content)
                caplog.clear()
                stored, _ = await self._load(service_class, monkeypatch)
                if not good_names <= stored:
                    lost.add(data_folder)
                if not any(record.levelno > logging.DEBUG and str(unreadable_file) in record.getMessage() for record in caplog.records):
                    unnamed.add(data_folder)
            unreadable_file.unlink()
        assert len(searched) >= self.MIN_FOLDERS
        return lost, unnamed

    async def test_every_other_file_is_loaded(self, tmp_path, monkeypatch, caplog):
        assert await self._find_failures(DataService, tmp_path, monkeypatch, caplog) == (set(), set())

    async def test_new_kind_of_data_file_is_checked_too(self, tmp_path, monkeypatch, caplog):
        class ServiceWithNewKind(DataService):
            async def _load_adversaries(self, plugin):
                await self._load_notes(plugin)
                await super()._load_adversaries(plugin)

            async def _load_notes(self, plugin):
                for filename in glob.iglob('%s/notes/*.yml' % plugin.data_dir):
                    await self.load_yaml_file(Source, filename, plugin.access)

        new_folders = {'data/notes', 'plugins/test/data/notes'}
        assert await self._find_failures(ServiceWithNewKind, tmp_path, monkeypatch, caplog) == (new_folders, new_folders)

    @classmethod
    def _replace_each(cls, value):
        """The value with each other kind of value in each of its places, one after the other."""
        for key in value if isinstance(value, dict) else range(len(value)) if isinstance(value, list) else ():
            for other in (*cls.WRONG_VALUES, *cls._replace_each(value[key])):
                changed = copy.copy(value)
                changed[key] = other
                yield changed

    @staticmethod
    def _give_other_id(content, kind):
        """The same file for another object, or none if its id is what is wrong. A planner is known by its name."""
        content = copy.deepcopy(content)
        for thing in content if isinstance(content, list) else [content]:
            for name in ('name',) if kind == 'planners' else ('id', 'adversary_id'):
                if isinstance(thing, dict) and thing.get(name) == 'b':
                    thing[name] = 'twin'
                    return content

    @staticmethod
    def _get_names_asked_for():
        """The names that the loaders look up in a file, and the fields of the objects that they make of it."""
        loaders = [value for name, value in vars(DataService).items() if re.match('_?(load|convert|get_file)_', name)]
        names = {name for loader in loaders for name in re.findall(r"""(?:get|pop)\('(\w+)'""", inspect.getsource(getattr(loader, '__func__', loader)))}
        for schema in (AbilitySchema, ExecutorSchema, AdversarySchema, StepSchema, StepMetadataSchema, SourceSchema, PlannerLoadSchema, ObjectiveSchema, LimitsSchema):
            names |= {field.data_key or name for name, field in schema().fields.items() if not field.dump_only}
        return names

    @pytest.mark.parametrize('kind', FULL_FILES)
    async def test_a_file_with_a_wrong_value_does_not_stop_the_rest(self, tmp_path, monkeypatch, caplog, kind):
        """A number instead of a name, or nothing at all, in one file or in two: the other files are loaded, and so is the default
        objective. What is loaded can be shown, and the other abilities give an agent their commands. A file that is not loaded is
        named in the log. An error that comes later names the ability that needs something of the file."""
        monkeypatch.chdir(tmp_path)
        good_names = {f'{folder}_{position}' for folder in self.FULL_FILES for position in ('a', 'z')}
        for name in good_names:
            folder = pathlib.Path('data', name[:-2])
            folder.mkdir(parents=True, exist_ok=True)
            (folder / f'{name}.yml').write_text(self.GOOD_FILES.get(folder.name, self.GOOD_FILE).format(name))
        pathlib.Path('data/abilities/needs_payload.yml').write_text(self.NEEDS_PAYLOAD)
        file, twin, tried, failed = pathlib.Path('data', kind, 'm.yml'), pathlib.Path('data', kind, 'n.yml'), 0, {}
        full_files = self.FULL_FILES[kind]
        for content in [*full_files, *(changed for full_file in full_files for changed in self._replace_each(full_file))]:
            files = {file: ('b', content), twin: ('twin', self._give_other_id(content, kind))}
            twin.unlink(missing_ok=True)
            for path in [path for path, (_, text) in files.items() if path == file or text]:
                path.write_text(yaml.safe_dump(files[path][1]))
            caplog.clear()
            tried += 1
            try:
                stored, searched, with_command = await self._load(DataService, monkeypatch, then=self._use)
            except Exception as e:
                assert tried > len(full_files), 'The full file or the operation of the test is wrong: %r' % e
                failed[str(content)] = 'The start or the operation ends: %r' % e
                continue
            assert self.FULL_FILES.keys() == {pathlib.PurePath(folder).name for folder, suffix in searched if suffix == '.yml'}
            messages = [record.getMessage() for record in caplog.records if record.levelno >= logging.WARNING]
            errors = [record.getMessage() for record in caplog.records if record.levelno >= logging.ERROR]
            assert tried > len(full_files) or 'b' in stored and not errors, 'The full file is wrong.'
            assert tried > len(full_files) or 'needs_payload' in with_command, 'The operation of the test is wrong.'
            lost = (good_names | {DEFAULT_OBJECTIVE_ID}) - stored | {'abilities_a', 'abilities_z'} - with_command
            unnamed = [error for error in errors if not re.search('abilities_|needs_payload|the ability (b|twin)\\b|%s|%s' % tuple(files), error)]
            silent = [str(path) for path, (name, text) in files.items() if name not in stored and text not in (None, self.WITHOUT_A_NAME) and
                      not any(str(path) in message for message in messages)]
            if lost or unnamed or silent:
                failed[str(content)] = lost, unnamed, silent
        assert failed == {}
        assert tried >= 145

    def test_the_full_files_have_all_names(self):
        assert self._get_names_asked_for() - self._get_words(self.FULL_FILES) == set()
