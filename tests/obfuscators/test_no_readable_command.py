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
gets commands for each shell on each platform, first as it is, then with each of its methods failing.
"""
import ast
import importlib
import itertools
import json
import socket
import sys
from pathlib import Path
from subprocess import CalledProcessError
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
from app.objects.secondclass.c_fact import Fact, escape_ref
from app.objects.secondclass.c_link import Link
from app.service.rest_svc import RestService
from app.utility.base_obfuscator import BaseObfuscator, CannotObfuscateError
from app.utility.base_world import BaseWorld

ROOT = Path(__file__).parents[2]
WORDS = ('harmless', 'words')  # in each command, so a text with one of them is readable
COMMANDS = ['echo %s %s' % WORDS, 'echo "it\'s %s"\t\'%s\' \\ gr\u00fcn\ndone' % WORDS]
UNKNOWN = 'nobody-named-this'
NO_NETWORK = 'no network in this test'
SEE_LOG = '%s, see the server log'
NUMBERS = itertools.count()  # each fact gets a name of its own, because the tests of a class share the store of facts
LIST, BY_HAND = 'the list of possible steps', 'one ability by hand'
CLASS = 'Obfuscation'  # the name that core looks up in the module of an obfuscator
PLAIN = 'app.obfuscators.plain_text'  # the one that is meant to change nothing


def find_code():
    """The Python files of core and of the plugins that have to do with obfuscators: path -> code."""
    patterns = ('*.py', 'app/**/*.py', 'plugins/*/*.py', 'plugins/*/app/**/*.py')
    texts = {path.relative_to(ROOT): path.read_text() for pattern in patterns for path in sorted(ROOT.glob(pattern))}
    return {path: ast.parse(text) for path, text in texts.items() if 'obfuscat' in text.lower()}


def makes_one(tree):
    """True if the code has the class of an obfuscator, with or without a base class, or gives another one its name."""
    return any(isinstance(node, ast.ClassDef) and node.name == CLASS or isinstance(node, ast.Assign) and CLASS in get_words(*node.targets)
               for node in ast.walk(tree))


def find_modules(code):
    """The modules that make an obfuscator, and those that core or a plugin names when it adds one."""
    yield from ('.'.join(path.with_suffix('').parts) for path, tree in code.items() if makes_one(tree))
    for call in [node for tree in code.values() for node in ast.walk(tree) if isinstance(node, ast.Call)]:
        if Obfuscator.__name__ in get_words(call.func):
            yield from (word.value.value for word in call.keywords if word.arg == 'module' and isinstance(word.value, ast.Constant))


def get_words(*nodes):
    """The names and texts in these expressions, without the names that are only handed on under a keyword."""
    for node in nodes:
        if isinstance(node, ast.keyword):
            yield from (part.value for part in ast.walk(node.value) if isinstance(part, ast.Constant))
        else:
            yield getattr(node, 'id', getattr(node, 'attr', getattr(node, 'value', None)))
            yield from get_words(*ast.iter_child_nodes(node))


def is_obfuscator(node, known):
    return any(word in known or 'obfuscator' in word.lower() and word.isidentifier() for word in get_words(node) if isinstance(word, str))


def find_users(tree):
    """The functions that load an obfuscator, run one or call the function of core that does. An obfuscator is what comes from the
    list of all, what is called one, and what a function makes of these. Not found: one that got another name in another function."""
    imported = {alias.asname or alias.name for node in ast.walk(tree) if isinstance(node, (ast.Import, ast.ImportFrom)) for alias in node.names
                if 'obfuscator' in '%s %s' % (getattr(node, 'module', ''), alias.name)}
    for function in [node for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))]:
        nodes, known = list(ast.walk(function)), {CLASS, *imported}
        given = [(getattr(node, 'value', None) or getattr(node, 'iter', None), getattr(node, 'targets', None) or [node.target]) for node in nodes
                 if isinstance(node, (ast.Assign, ast.AnnAssign, ast.NamedExpr, ast.For, ast.AsyncFor, ast.comprehension))]
        for _ in given:  # as often as there are names, because one can be made of another that stands further down
            for value, targets in given:
                if value and is_obfuscator(value, known):
                    known |= {name.id for target in targets for name in ast.walk(target) if isinstance(name, ast.Name)}
        used = [node.attr for node in nodes if isinstance(node, ast.Attribute)
                and (node.attr == 'obfuscate_commands' or node.attr in ('load', 'run') and is_obfuscator(node.value, known))]
        if used or CLASS in get_words(*function.body):
            yield function.name


def find_shells():
    """The shells that core or an ability names."""
    shells = {UNKNOWN, *escape_ref}
    for path in itertools.chain(ROOT.glob('data/abilities/**/*.yml'), ROOT.glob('plugins/*/data/abilities/**/*.yml')):
        for ability in itertools.chain.from_iterable(entry or [] for entry in yaml.safe_load_all(path.read_text())):
            shells |= {executor['name'] for executor in ability.get('executors') or []}
            shells |= {name.strip() for names in (ability.get('platforms') or {}).values() for name in ','.join(names).split(',')}
    return sorted(shells)


CODE = find_code()
MODULES = sorted(set(find_modules(CODE)))
SHELLS, PLATFORMS = find_shells(), (*STEP_PLATFORMS, UNKNOWN)


def load(module):
    try:
        return getattr(importlib.import_module(module), CLASS)
    except ModuleNotFoundError as error:
        if error.name.startswith(('app.', 'plugins.')):
            raise
        pytest.skip('%s needs the package %s, which only its plugin asks for' % (module, error.name))


def shells_of(obfuscation):
    """The shells for each platform that it says it knows, or None: with a run() of its own it need not say so."""
    return getattr(obfuscation(Agent(paw='any')), 'supported_platforms', None)


def is_readable(text):
    return any(word in text for word in WORDS)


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

    async def _ask(module, platform, shell, command):
        for collection in data_svc.ram.values():
            collection.clear()
        name = module.rpartition('.')[2]
        await data_svc.store(Obfuscator(name=name, description='', module=module))
        ability = Ability(ability_id='one', name='one', tactic='discovery', executors=[Executor(name=shell, platform=platform, command=command)])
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
        before, fact = list(agent.links), Fact(trait='number.%s' % next(NUMBERS), value='any')
        try:
            links, reasons = await rest.task_agent_with_ability('one', 'one', name, facts=[fact]), []
        except web.HTTPBadRequest as refusal:
            assert refusal.content_type == 'application/json'
            links, reasons = [], [json.loads(refusal.text)['error']]
        assert (agent.links, len(await knowledge_svc.get_facts(dict(trait=fact.trait)))) == (before + links, len(links)), 'What is refused leaves nothing.'
        yield BY_HAND, links, reasons
    monkeypatch.chdir(tmp_path)
    return _ask


@pytest.fixture
def check(ask, caplog):
    """Returns a function that checks that each way gives a command that nobody can read, or none and the reason."""
    async def _check(module, platform, shell, expected=None):
        """`expected` is the reason. Without it there must be a command, unless the obfuscator needs the network or names no shells."""
        for command in COMMANDS:
            ways = 0
            caplog.clear()
            async for way, links, reasons in ask(module, platform, shell, command):
                ways += 1
                case = (way, module, platform, shell, command, reasons)
                sent = [BaseWorld.decode_bytes(link.command) for link in links]
                assert not any(is_readable(text) for text in sent + reasons), case
                assert len(sent) + len(reasons) == (0 if way == LIST and not sent else 1), case
                start = 'The obfuscator %s could not change the command: ' % module.rpartition('.')[2]
                assert all(reason.startswith(start) for reason in reasons), case
                if expected:
                    assert sent == [] and all(reason == start + expected for reason in reasons), case
                else:
                    assert sent or NO_NETWORK in caplog.text or not shells_of(load(module)), case
            assert ways == 4
    return _check


class TestEveryObfuscator:

    def test_they_are_found(self):
        assert PLAIN in MODULES and len(MODULES) >= 2 and len(SHELLS) >= 4 and len(PLATFORMS) >= 4

    @pytest.mark.parametrize('code', ['class Obfuscation:\n    pass', 'class Obfuscation(Base):\n    pass', 'class Obfuscation(a.Base, B):\n    pass', 'Obfuscation = make()'])
    def test_each_way_to_write_one_is_found(self, code):
        assert list(find_modules({Path('plugins/new/app/file.py'): ast.parse(code)})) == ['plugins.new.app.file']

    def test_one_that_is_only_added_is_found(self):
        assert list(find_modules({Path('hook.py'): ast.parse("Obfuscator(name='new', description='', module='any.file')")})) == ['any.file']

    @pytest.mark.parametrize('module', MODULES)
    async def test_a_shell_it_knows_and_one_it_does_not_know(self, check, module):
        known = shells_of(load(module))
        if module == PLAIN:
            pytest.skip('It is meant to change nothing, see the next test.')
        for platform, shell in itertools.product(PLATFORMS, SHELLS):
            unknown = known is not None and shell not in known.get(platform, ())
            await check(module, platform, shell, 'it does not know the shell %s on %s' % (shell, platform) if unknown else None)

    async def test_the_plain_one_works_for_every_shell(self, ask):
        for platform, shell, command in itertools.product(PLATFORMS, SHELLS, COMMANDS):
            expected = BaseWorld.decode_bytes(BaseWorld.encode_string(command))
            async for way, links, reasons in ask(PLAIN, platform, shell, command):
                assert ([BaseWorld.decode_bytes(link.command) for link in links], reasons) == ([expected], []), (way, platform, shell)

    @pytest.mark.parametrize('module', [module for module in MODULES if module != PLAIN])
    async def test_a_method_that_fails(self, check, module, monkeypatch):
        """The error quotes the command, as those of other programs do: the reason must not."""
        obfuscation = load(module)

        def _fail(*args, **_):
            raise CalledProcessError(1, ['tool', *COMMANDS])
        known = shells_of(obfuscation)
        methods = [(platform, shell, 'run') for platform, shell in itertools.product(PLATFORMS, SHELLS)] if known is None else \
            [(platform, shell, shell) for platform, shells in known.items() for shell in shells]
        for platform, shell, method in methods:
            with monkeypatch.context() as patch:
                patch.setattr(obfuscation, method, _fail)
                await check(module, platform, shell, SEE_LOG % 'CalledProcessError')


class TestWhoUsesThem:

    def test_one_place_in_the_code_runs_them(self):
        """It is the one that leaves out a command and says why. A second one could forget that. (The code of an obfuscator may use another.)"""
        users = {(path.as_posix(), name) for path, tree in CODE.items() if not makes_one(tree) for name in find_users(tree)}
        assert users == {('app/objects/c_obfuscator.py', 'load'),
                         ('app/utility/base_planning_svc.py', 'obfuscate_commands'), ('app/utility/base_planning_svc.py', '_obfuscate_links')}

    @pytest.mark.parametrize('line', [
        'await svc.obfuscate_commands(agent, name, links)',
        'obfuscator.load(agent).run(link)',
        "x = (await data.locate('obfuscators', match))[0]; y = x.load(agent); y.run(link)",
        "x = await data.locate(object_name='obfuscators')\n    x[0].load(agent)",
        "for x in data.ram['obfuscators']: loop.run_in_executor(None, x.load(agent).run, link)",
        "[x.load(agent) for x in data.ram['obfuscators']]",
        "x = import_module(any.module).Obfuscation(agent)",
        "x = getattr(any, 'Obfuscation')",
        'Imported(agent).run(link)',
        'file.Other(agent).run(link)',
    ])
    def test_a_new_place_is_found(self, line):
        code = 'from app.obfuscators.any import Obfuscation as Imported\nfrom plugins.any.app.obfuscators import file\nasync def new(self):\n    '
        assert list(find_users(ast.parse(code + line))) == ['new']

    @pytest.mark.parametrize('line', [
        'operation = Operation(name=name, obfuscator=obfuscator); operation.run(services)',
        "names = [x.name for x in await data.locate('obfuscators')]",
        "data['obfuscator'] = 'base64'; Link.load(data)",
        "obfuscator = data.pop('obfuscator', 'plain-text'); schema.load(data)",
        "await agent.task([ability], obfuscator='plain-text')",
        "log.error('Error importing obfuscator=%s' % name); json.load(file)",
        'await data.store(Obfuscator(name=name, description=text, module=module))',
        "app.router.add_get('/obfuscators', self.get_obfuscators); planner.run()",
    ])
    def test_a_harmless_place_is_not(self, line):
        assert list(find_users(ast.parse('async def harmless(self):\n    ' + line))) == []


class TestReason:

    @pytest.fixture
    def make(self, monkeypatch):
        """Returns a function that makes the obfuscator of a plugin with these parts."""
        def _make(**parts):
            module = ModuleType('stand_in_obfuscator')
            module.Obfuscation = type(CLASS, (BaseObfuscator,), parts)
            monkeypatch.setitem(sys.modules, module.__name__, module)
            return module.__name__
        return _make

    @pytest.fixture
    def outcome(self, ask):
        async def _outcome(module, command=COMMANDS[0]):
            return [([BaseWorld.decode_bytes(link.command) for link in links], reasons)
                    async for way, links, reasons in ask(module, 'linux', 'sh', command) if links or way != LIST]
        return _outcome

    async def test_an_obfuscator_with_its_own_run_needs_no_list_of_shells(self, make, outcome):
        assert await outcome(make(run=lambda self, link, **_: 'hidden')) == [(['hidden'], [])] * 4

    async def test_an_obfuscator_can_prepare_the_command_in_its_own_run(self, make, outcome):
        def _run(self, link, **_):
            return BaseObfuscator.run(self, link, extra='den')
        module = make(run=_run, sh=lambda self, link, extra: 'hid' + extra, supported_platforms=dict(linux=['sh']))
        assert await outcome(module) == [(['hidden'], [])] * 4

    async def test_an_obfuscator_can_say_the_reason_itself(self, make, outcome):
        def _sh(self, link):
            raise CannotObfuscateError('the picture is too small')
        assert await outcome(make(sh=_sh, supported_platforms=dict(linux=['sh']))) == [
            ([], ['The obfuscator stand_in_obfuscator could not change the command: the picture is too small'])] * 3

    @pytest.mark.parametrize('parts, reason', [
        (dict(supported_platforms=dict(linux=['bash'])), 'it does not know the shell sh on linux'),
        (dict(supported_platforms=dict(linux=['sh'])), SEE_LOG % 'AttributeError'),
        (dict(sh=lambda self, link: 'hidden'), SEE_LOG % 'AttributeError'),
        (dict(sh=lambda self, link: None, supported_platforms=dict(linux=['sh'])), SEE_LOG % 'AttributeError'),
    ], ids=['not listed', 'no method', 'no list', 'no command'])
    async def test_a_plugin_that_forgot_something(self, make, outcome, parts, reason):
        assert await outcome(make(**parts)) == [([], ['The obfuscator stand_in_obfuscator could not change the command: ' + reason])] * 3

    @pytest.mark.parametrize('command', COMMANDS, ids=['plain', 'signs'])
    @pytest.mark.parametrize('quote', [
        lambda command: command, lambda command: 'cannot read %r' % command, lambda command: ['tool', command], lambda command: dict(cmd=command),
        lambda command: command.encode(), lambda command: 'cannot read the text near ' + WORDS[1], lambda command: 'no end: ' + command[:-3],
        BaseWorld.encode_string], ids=['all', 'escaped', 'list', 'dictionary', 'bytes', 'a word', 'cut', 'encoded'])
    async def test_an_error_that_quotes_the_command(self, make, outcome, caplog, quote, command):
        def _sh(self, link):
            raise ValueError(quote(command))
        reason = 'The obfuscator stand_in_obfuscator could not change the command: ValueError, see the server log'
        assert await outcome(make(sh=_sh, supported_platforms=dict(linux=['sh'])), command) == [([], [reason])] * 3
        assert repr(ValueError(quote(command))) in caplog.text

    async def test_an_obfuscator_that_is_not_on_the_server(self, init_base_world, data_svc, planning_svc):
        data_svc.ram['obfuscators'].clear()
        ability = Ability(ability_id='one', name='one', executors=[Executor(name='sh', platform='linux', command=COMMANDS[0])])
        link, notes = Link(command=BaseWorld.encode_string(COMMANDS[0]), paw='one', ability=ability, executor=next(ability.executors)), []
        assert await planning_svc._obfuscate_links(Agent(paw='one', platform='linux', executors=['sh']), 'gone', [link], notes) == []
        assert [note[-1] for note in notes] == ['The obfuscator gone could not change the command: it is not on the server']

    def test_the_error_of_core_is_said_in_words(self):
        obfuscation = type(CLASS, (BaseObfuscator,), dict(supported_platforms={}))(Agent(paw='one', platform='linux'))
        with pytest.raises(CannotObfuscateError, match='^it does not know the shell sh on linux$'):
            obfuscation.run(Link(command='', executor=Executor(name='sh', platform='linux')))
