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

"""Every planner of core and of the plugins runs the steps of a profile, within the limits of the objective.

The planners are found by their class in the code, their settings by the planner files that name the module. A new planner is
tested without a change here.
"""

import importlib
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import pytest
import yaml

from app.objects.c_ability import Ability
from app.objects.c_adversary import Adversary
from app.objects.c_agent import Agent
from app.objects.c_obfuscator import Obfuscator
from app.objects.c_objective import LimitsSchema, Objective
from app.objects.c_operation import Operation
from app.objects.c_planner import Planner
from app.objects.c_source import Source
from app.objects.secondclass.c_executor import Executor
from app.objects.secondclass.c_fact import Fact
from app.objects.secondclass.c_goal import Goal
from app.objects.secondclass.c_parser import Parser
from app.objects.secondclass.c_parserconfig import ParserConfig

ROOT = Path(__file__).parents[2]
PLUGINS = sorted(path.name for path in ROOT.glob('plugins/*') if (path / 'hook.py').is_file())


def planner_modules() -> list[str]:
    """Every module of core and of the plugins that has a planner."""
    paths = [path for folder in (ROOT / 'app', *(ROOT / 'plugins' / name / 'app' for name in PLUGINS)) for path in folder.rglob('*.py')]
    return sorted('.'.join(path.relative_to(ROOT).with_suffix('').parts) for path in paths if re.search(r'^class LogicalPlanner\b', path.read_text(), re.M))


def planner_settings() -> dict[str, dict]:
    """The planner files of core and of the plugins, by the module that they name. The folder of core also holds what the user of
    this computer has saved, such as the planner of a plugin that is gone, so a file there counts only for a planner of core."""
    paths = {path: module for pattern, module in (('data/planners/*.yml', 'app.'), ('plugins/*/data/planners/*.yml', '')) for path in ROOT.glob(pattern)}
    return {settings['module']: settings for path, module in paths.items() for settings in yaml.safe_load_all(path.read_text())
            if settings and settings['module'].startswith(module)}


MODULES, SETTINGS = planner_modules(), planner_settings()


def step(ability_id, step_id, **values):
    """A step object with a value of file.name for each of the given platforms."""
    facts = {platform: [dict(trait='file.name', value=value)] for platform, value in values.items()}
    return dict(ability_id=ability_id, metadata=dict(step_id=step_id, executor_facts=facts))


@pytest.fixture
def make_operation(data_svc, knowledge_svc, planning_svc, fire_event_mock, init_base_world, monkeypatch):
    """Returns a function that makes an operation with a planner. Its agents answer each command that they may have at once."""
    def add_link(operation, link):
        operation.chain.append(link)
        if operation.allows_link(link):
            link.collect = datetime.now(timezone.utc)
            link.set_result(link.states['SUCCESS'], '0')
            link.finish = operation.get_current_timestamp()

    monkeypatch.setattr(Operation, 'add_link', add_link)
    monkeypatch.setattr(Operation, 'write_event_logs_to_disk', mock.AsyncMock())

    async def make(module, steps, limits=None):
        try:
            importlib.import_module(module)
        except ModuleNotFoundError as error:
            if error.name.startswith(('app.', 'plugins.')):
                raise
            pytest.skip('%s needs the package %s, which only its plugin asks for' % (module, error.name))
        for collection in data_svc.ram.values():
            collection.clear()
        # Some planners only choose commands that find something, so each ability has a parser.
        parser = Parser('app.learning.p_path', [ParserConfig(source='file.found')])
        for ability_id, command in (('touch', 'touch #{file.name}'), ('read', 'cat #{file.name}'), ('who', 'whoami')):
            await data_svc.store(Ability(
                ability_id=ability_id, name=ability_id, tactic='discovery', buckets=['discovery'], executors=[
                    Executor('sh', platform, command=command, cleanup=['undo ' + command], parsers=[parser]) for platform in ('linux', 'darwin')]))
        await data_svc.store(Obfuscator(name='plain-text', description='', module='app.obfuscators.plain_text'))
        objective = Objective(id='objective', name='objective', goals=[Goal()], limits=limits)
        objective.access = Objective.Access.RED  # one that is shared by all teams has no limits
        await data_svc.store(objective)
        settings = SETTINGS.get(module, dict(name=module))
        planner = Planner(name=settings['name'], module=module, params=settings.get('params'),
                          supports_steps=settings.get('supports_steps', module not in SETTINGS))
        agents = [await data_svc.store(Agent(paw=platform, platform=platform, executors=['sh'])) for platform in ('linux', 'darwin')]
        operation = Operation(
            name='test', agents=agents,
            adversary=Adversary(name='profile', atomic_ordering=steps, objective='objective'), planner=planner,
            source=await data_svc.store(Source(id='source', name='source', facts=[Fact('file.name', 'known')])))
        operation.set_start_details()
        await data_svc.store(operation)
        return operation
    return make


@pytest.fixture
def services(data_svc, planning_svc):
    return dict(data_svc=data_svc, planning_svc=planning_svc, event_svc=mock.AsyncMock(), rest_svc=mock.AsyncMock(), file_svc=mock.Mock())


def commands_of(operation, paw):
    """The step and the command of everything that an agent ran before the clean-up."""
    return sorted((link.step_id or '', operation.decode_bytes(link.command)) for link in operation.chain
                  if link.paw == paw and link.finish and not link.cleanup)


class TestEveryPlanner:

    def test_the_planners_are_found(self):
        assert 'app.planners.atomic' in MODULES
        assert set(SETTINGS) <= set(MODULES), 'A planner file names a module that has no planner.'
        missing = set(re.findall(r'path = plugins/(\S+)', (ROOT / '.gitmodules').read_text())) - set(PLUGINS)
        if missing:
            pytest.skip('Only the planners that are here are tested. Not checked out: %s' % ', '.join(sorted(missing)))
        assert len(MODULES) >= 7 and len(SETTINGS) >= 6

    @pytest.mark.parametrize('module', MODULES)
    async def test_each_step_runs_once_with_its_own_value(self, make_operation, services, module):
        """A planner that does not support such steps says so before the operation starts."""
        steps = [step('touch', 'a', linux='one', darwin='mac'), step('touch', 'b', linux='two'), 'who', step('touch', 'c', linux='one', darwin='mac')]
        operation = await make_operation(module, steps)
        if not operation.planner.supports_steps:
            assert operation.adversary.start_error(operation.planner)
            return
        await operation.run(services)
        assert operation.state == 'finished'
        assert commands_of(operation, 'linux') == [('', 'whoami'), ('a', 'touch one'), ('b', 'touch two'), ('c', 'touch one')]
        assert commands_of(operation, 'darwin') == [('', 'whoami'), ('a', 'touch mac'), ('c', 'touch mac')]

    @pytest.mark.parametrize('limit', LimitsSchema().fields)
    @pytest.mark.parametrize('module', MODULES)
    async def test_a_limit_ends_the_operation_before_the_last_step(self, make_operation, services, module, limit):
        operation = await make_operation(module, ['touch', 'read'], limits={limit: 1})
        operation.start -= timedelta(hours=1)
        await operation.run(services)
        assert operation.state == 'finished' and operation.stopped_because
        assert operation.steps_used <= 1
        assert len(commands_of(operation, 'linux') + commands_of(operation, 'darwin')) == operation.steps_used

    @pytest.mark.parametrize('module', MODULES)
    async def test_without_a_limit_every_step_runs(self, make_operation, services, module):
        """Else the test of the limits would pass for a planner that does nothing."""
        operation = await make_operation(module, ['touch', 'read'])
        await operation.run(services)
        assert operation.state == 'finished' and operation.stopped_because == ''
        for agent in operation.agents:
            assert set(command for _, command in commands_of(operation, agent.paw)) == {'touch known', 'cat known'}
