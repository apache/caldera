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

"""No obfuscator lets a command go out that anybody can read, except the one that is meant to.

The obfuscators and the shells are found: in the code and the abilities of core and of each plugin that is here. Each obfuscator
gets a command for each shell on each platform, first as it is, then with each of its methods failing.
"""
import ast
import importlib
import itertools
import json
import socket
import sys
from pathlib import Path
from types import ModuleType

import pytest
import yaml
from aiohttp import web

from app.objects.c_ability import Ability
from app.objects.c_adversary import STEP_PLATFORMS, Adversary
from app.objects.c_agent import Agent
from app.objects.c_obfuscator import Obfuscator
from app.objects.c_operation import Operation
from app.objects.c_planner import Planner
from app.objects.c_source import Source
from app.objects.secondclass.c_executor import Executor
from app.objects.secondclass.c_fact import escape_ref
from app.objects.secondclass.c_link import Link
from app.service.rest_svc import RestService
from app.utility.base_obfuscator import BaseObfuscator, CannotObfuscateError
from app.utility.base_world import BaseWorld

ROOT = Path(__file__).parents[2]
COMMAND = 'echo harmless words'
UNKNOWN = 'nobody-named-this'
NO_NETWORK = 'no network in this test'
LIST = 'the list of possible steps'
PLAIN = 'app.obfuscators.plain_text'  # the one that is meant to change nothing


def find_in_code(text):
    """The Python files of core and of the plugins that have this text."""
    paths = [path for pattern in ('app/**/*.py', 'plugins/*/app/**/*.py') for path in ROOT.glob(pattern)]
    return sorted(path for path in paths if text in path.read_text())


def find_shells():
    """The shells that core or an ability names."""
    shells = {UNKNOWN, *escape_ref}
    for path in itertools.chain(ROOT.glob('data/abilities/**/*.yml'), ROOT.glob('plugins/*/data/abilities/**/*.yml')):
        for ability in itertools.chain.from_iterable(entry or [] for entry in yaml.safe_load_all(path.read_text())):
            shells |= {executor['name'] for executor in ability.get('executors') or []}
            shells |= {name.strip() for names in (ability.get('platforms') or {}).values() for name in ','.join(names).split(',')}
    return sorted(shells)


MODULES = ['.'.join(path.relative_to(ROOT).with_suffix('').parts) for path in find_in_code('class Obfuscation(')]
SHELLS, PLATFORMS = find_shells(), (*STEP_PLATFORMS, UNKNOWN)


def load(module):
    try:
        return importlib.import_module(module).Obfuscation
    except ModuleNotFoundError as error:
        if error.name.startswith(('app.', 'plugins.')):
            raise
        pytest.skip('%s needs the package %s, which only its plugin asks for' % (module, error.name))


def shells_of(obfuscation):
    """The shells for each platform that it says it knows."""
    return getattr(obfuscation(Agent(paw='any')), 'supported_platforms', None)


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def _refuse(*_, **__):
        raise OSError(NO_NETWORK)
    monkeypatch.setattr(socket, 'getaddrinfo', _refuse)


@pytest.fixture
async def ask(init_base_world, data_svc, knowledge_svc, planning_svc, file_svc, event_svc, monkeypatch, tmp_path):
    """Returns a function that asks for the command of an ability in each way there is, and gives back what each way led to: the
    commands for the agent and the reasons for none."""
    rest = RestService()

    async def _ask(module, platform, shell):
        for collection in data_svc.ram.values():
            collection.clear()
        name = module.rpartition('.')[2]
        await data_svc.store(Obfuscator(name=name, description='', module=module))
        ability = Ability(ability_id='one', name='one', tactic='discovery', executors=[Executor(name=shell, platform=platform, command=COMMAND)])
        ability.access = BaseWorld.Access.RED
        await data_svc.store(ability)
        agent = await data_svc.store(Agent(paw='one', platform=platform, executors=[shell]))
        operation = Operation(name='test', agents=[agent], adversary=Adversary(name='profile', atomic_ordering=['one']), jitter='0/0',
                              planner=Planner(name='test'), source=Source(id='source', name='source'), obfuscator=name, access=BaseWorld.Access.RED)
        operation.set_start_details()
        await data_svc.store(operation)

        planned = await planning_svc.get_links(operation)
        yield 'a planner', planned, [note['text'] for paws in (operation.step_notes or {}).values() for note in paws.values()]
        reasons = []
        yield 'an agent', await agent.task([ability], name, notes=reasons), [reason[-1] for reason in reasons]
        operation.adversary = Adversary(name='empty', atomic_ordering=[])
        listed = await rest.build_potential_links(operation, [agent], await rest.build_potential_abilities(operation))
        yield LIST, listed, []  # the server log has the reason
        try:
            yield 'one ability by hand', await rest.task_agent_with_ability('one', 'one', name), []
        except web.HTTPBadRequest as refusal:
            assert refusal.content_type == 'application/json'
            yield 'one ability by hand', [], [json.loads(refusal.text)['error']]
    monkeypatch.chdir(tmp_path)
    return _ask


async def check_each_way(ask, module, platform, shell, expected=None):
    """Each way gives a command that nobody can read, or none and the reason."""
    ways = 0
    async for way, links, reasons in ask(module, platform, shell):
        ways += 1
        case = (way, module, platform, shell)
        sent = [BaseWorld.decode_bytes(link.command) for link in links]
        assert not [text for text in sent if 'harmless' in text], case
        assert len(sent) + len(reasons) == (0 if way == LIST and not sent else 1), case
        assert all(reason.startswith('The obfuscator %s could not ' % module.rpartition('.')[2]) and 'harmless' not in reason for reason in reasons), case
        if way != LIST or sent:
            assert (expected or NO_NETWORK) in reasons[0] if reasons else not expected, (case, reasons)
    assert ways == 4


class TestEveryObfuscator:

    def test_they_are_found(self):
        assert PLAIN in MODULES and len(MODULES) >= 2 and len(SHELLS) >= 4 and len(PLATFORMS) >= 4
        assert [module for module in MODULES if module != PLAIN and not shells_of(load(module))] == []

    @pytest.mark.parametrize('module', MODULES)
    async def test_a_shell_it_knows_and_one_it_does_not_know(self, ask, module):
        known = shells_of(load(module))
        if module == PLAIN:
            pytest.skip('It is meant to change nothing, see the next test.')
        for platform, shell in itertools.product(PLATFORMS, SHELLS):
            unknown = 'it does not know the shell %s on %s' % (shell, platform)
            await check_each_way(ask, module, platform, shell, None if shell in known.get(platform, ()) else unknown)

    async def test_the_plain_one_works_for_every_shell(self, ask):
        for platform, shell in itertools.product(PLATFORMS, SHELLS):
            async for way, links, reasons in ask(PLAIN, platform, shell):
                assert ([BaseWorld.decode_bytes(link.command) for link in links], reasons) == ([COMMAND], []), (way, platform, shell)

    @pytest.mark.parametrize('module', [module for module in MODULES if module != PLAIN])
    async def test_a_method_that_fails(self, ask, module, monkeypatch):
        """The error quotes the command, as errors about a letter do: the reason must not."""
        obfuscation = load(module)

        def _fail(*args, **_):
            raise UnicodeEncodeError('ascii', COMMAND, 5, 6, 'broken')
        for platform, shells in shells_of(obfuscation).items():
            for shell in shells:
                with monkeypatch.context() as patch:
                    patch.setattr(obfuscation, shell, _fail)
                    await check_each_way(ask, module, platform, shell, 'UnicodeEncodeError, see the server log')

    def test_one_place_in_the_code_calls_them(self):
        """It is the one that leaves out a command and says why. A second one could forget that."""
        callers = {(path.name, function.name) for path in find_in_code('obfuscate_commands')
                   for function in ast.walk(ast.parse(path.read_text())) if isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef))
                   for call in ast.walk(function) if isinstance(call, ast.Call) and getattr(call.func, 'attr', '') == 'obfuscate_commands'}
        assert callers == {('base_planning_svc.py', '_obfuscate_links')}


class TestReason:

    @pytest.fixture
    def make(self, monkeypatch):
        """Returns a function that makes the obfuscator of a plugin with these parts."""
        def _make(**parts):
            module = ModuleType('stand_in_obfuscator')
            module.Obfuscation = type('Obfuscation', (BaseObfuscator,), parts)
            monkeypatch.setitem(sys.modules, module.__name__, module)
            return module.__name__
        return _make

    @pytest.fixture
    def outcome(self, ask):
        async def _outcome(module):
            return [([BaseWorld.decode_bytes(link.command) for link in links], reasons)
                    async for way, links, reasons in ask(module, 'linux', 'sh') if links or way != LIST]
        return _outcome

    async def test_an_obfuscator_with_its_own_run_needs_no_list_of_shells(self, make, outcome):
        assert await outcome(make(run=lambda self, link, **_: 'hidden')) == [(['hidden'], [])] * 4

    async def test_an_obfuscator_can_prepare_the_command_in_its_own_run(self, make, outcome):
        def _run(self, link, **_):
            return BaseObfuscator.run(self, link, extra='den')
        module = make(run=_run, sh=lambda self, link, extra: 'hid' + extra, supported_platforms=dict(linux=['sh']))
        assert await outcome(module) == [(['hidden'], [])] * 4

    @pytest.mark.parametrize('parts, reason', [
        (dict(supported_platforms=dict(linux=['bash'])), 'it does not know the shell sh on linux'),
        (dict(supported_platforms=dict(linux=['sh'])), "AttributeError(\"'Obfuscation' object has no attribute 'sh'"),
        (dict(sh=lambda self, link: 'hidden'), "AttributeError(\"'Obfuscation' object has no attribute 'supported_platforms'"),
        (dict(sh=lambda self, link: None, supported_platforms=dict(linux=['sh'])), 'AttributeError('),
    ], ids=['not listed', 'no method', 'no list', 'no command'])
    async def test_a_plugin_that_forgot_something(self, make, outcome, parts, reason):
        outcomes = await outcome(make(**parts))
        assert len(outcomes) == 3
        for sent, reasons in outcomes:
            assert sent == [] and len(reasons) == 1 and reasons[0].startswith('The obfuscator stand_in_obfuscator could not change the command: ' + reason)

    @pytest.mark.parametrize('quote, said', [
        (lambda command: 'cannot read ' + command, False), (lambda command: command.split()[1], False),
        (BaseWorld.encode_string, False), (lambda command: 'no answer', True)], ids=['all', 'a word', 'encoded', 'nothing'])
    async def test_an_error_that_quotes_the_command(self, make, outcome, quote, said):
        def _sh(self, link):
            raise ValueError(quote(COMMAND))
        outcomes = await outcome(make(sh=_sh, supported_platforms=dict(linux=['sh'])))
        assert len(outcomes) == 3
        for sent, reasons in outcomes:
            assert sent == [] and len(reasons) == 1
            assert reasons[0].endswith(": ValueError('no answer')" if said else ': ValueError, see the server log')

    async def test_an_obfuscator_that_is_not_on_the_server(self, init_base_world, data_svc, planning_svc):
        data_svc.ram['obfuscators'].clear()
        ability = Ability(ability_id='one', name='one', executors=[Executor(name='sh', platform='linux', command=COMMAND)])
        link, notes = Link(command=BaseWorld.encode_string(COMMAND), paw='one', ability=ability, executor=next(ability.executors)), []
        assert await planning_svc._obfuscate_links(Agent(paw='one', platform='linux', executors=['sh']), 'gone', [link], notes) == []
        assert [note[-1] for note in notes] == ['The obfuscator gone could not change the command: it is not on the server']

    def test_the_error_of_core_is_said_in_words(self):
        obfuscation = type('Obfuscation', (BaseObfuscator,), dict(supported_platforms={}))(Agent(paw='one', platform='linux'))
        with pytest.raises(CannotObfuscateError, match='^it does not know the shell sh on linux$'):
            obfuscation.run(Link(command='', executor=Executor(name='sh', platform='linux')))
