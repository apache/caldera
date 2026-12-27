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
gets commands for each of these shells on each platform, and for each shell and platform that only it names, first as it is, then with
each of its methods failing. The code of a plugin is looked for beside its hook.py and in its folder app.
"""
import ast
import importlib
import inspect
import itertools
import json
import re
import socket
import sys
from pathlib import Path
from subprocess import CalledProcessError
from types import ModuleType

import pytest
import yaml
from aiohttp import web

from app.api.v2.managers.operation_api_manager import OperationApiManager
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
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld

ROOT = Path(__file__).parents[2]
WORDS = ('harmless', 'words')  # in each command, so a text with one of them is readable
COMMANDS = ['echo %s %s' % WORDS, 'echo "it\'s %s"\t\'%s\' \\ gr\u00fcn\ndone' % WORDS]
UNKNOWN = 'nobody-named-this'
NO_NETWORK = 'no network in this test'
SEE_LOG = '%s, see the server log'
NUMBERS = itertools.count()  # each fact gets a name of its own, because the tests of a class share the store of facts
LIST, BY_HAND, ADDED_STEP = 'the list of possible steps', 'one ability by hand', 'a step that is added to an operation'
WAYS = {'a planner', 'an agent', LIST, BY_HAND, ADDED_STEP}
SAID = len(WAYS - {LIST})  # the ways that say why there is no command, the list leaves it out
CLASS = 'Obfuscation'  # the name that core looks up in the module of an obfuscator
PLAIN = 'app.obfuscators.plain_text'  # the one that is meant to change nothing
RUNNERS = ('obfuscate_commands', '_obfuscate_links')  # the functions of core that run an obfuscator for others
# The functions of core that make a command, and why no agent gets it as it is made there, or why it is not hidden.
MAKERS = {
    ('app/objects/c_agent.py', 'task'): 'hides it',
    ('app/service/planning_svc.py', '_generate_new_links'): 'trim_links() hides it',
    ('app/service/planning_svc.py', '_generate_cleanup_links'): 'a clean-up command is not hidden',
    ('app/service/rest_svc.py', 'add_manual_command'): 'a user has typed it',
    ('app/api/v2/managers/operation_api_manager.py', 'create_potential_link'): '_hide_command() hides it, unless a user has typed it',
    ('app/api/v2/managers/agent_api_manager.py', '_explain_refusal'): 'only to see whether there is one, no agent gets it',
    ('app/api/rest_api.py', 'rest_core'): 'comes from the list of possible steps, which are hidden',
}
PLUGINS = re.findall(r'path = (plugins/\S+)', (ROOT / '.gitmodules').read_text())
FOUND_TODAY = dict(core=(2, 2, 9), plugins=(6, 6, 15))  # classes, modules that are added, shells: without and with all plugins of Caldera


def find_code():
    """The Python files of core and of the plugins that have to do with obfuscators: path -> code."""
    patterns = ('*.py', 'app/**/*.py', 'plugins/*/*.py', 'plugins/*/app/**/*.py')
    texts = {path.relative_to(ROOT): path.read_text() for pattern in patterns for path in sorted(ROOT.glob(pattern))}
    return {path: ast.parse(text) for path, text in texts.items() if 'obfuscat' in text.lower()}


def makes_one(tree):
    """True if the code has the class of an obfuscator, with or without a base class, or gives another one its name."""
    return any(isinstance(node, ast.ClassDef) and node.name == CLASS or isinstance(node, ast.Assign) and CLASS in get_words(*node.targets)
               for node in ast.walk(tree))


def find_made(code):
    """The modules that make an obfuscator."""
    return {'.'.join(path.with_suffix('').parts) for path, tree in code.items() if makes_one(tree)}


def find_added(code):
    """The modules that core or a plugin names when it adds an obfuscator, and the places where the module cannot be read."""
    modules, unread = set(), []
    for path, tree in code.items():
        if any(isinstance(node, ast.ClassDef) and node.name == Obfuscator.__name__ for node in ast.walk(tree)):
            continue  # there the module is whatever the caller gives
        names = {Obfuscator.__name__, *(alias.asname for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) for alias in node.names
                                        if alias.name == Obfuscator.__name__)}
        for call in [node for node in ast.walk(tree) if isinstance(node, ast.Call)]:
            words = ast.unparse(call.func).split('.')
            if words[-1] in names or words[-1] == 'load' and names.intersection(words):
                found = read_module(call, get_given(ast.walk(tree)))
                modules |= found
                unread += [] if found else ['%s:%s' % (path.as_posix(), call.lineno)]
    return modules, unread


def read_module(call, given):
    """The module in this call: the text itself, or the texts that a name got in the same file, also as a table. Empty if it is put together
    or comes from somewhere else. A parameter of a function counts as somewhere else, unless the file gives a value to the same name.
    Not noticed: a row of a table whose module a function makes, if another row has a text."""
    place = list(inspect.signature(Obfuscator).parameters).index('module')
    in_order = [] if any(isinstance(arg, ast.Starred) for arg in call.args[:place + 1]) else call.args[place:place + 1]
    todo, done, texts = [word.value for word in call.keywords if word.arg == 'module'] or in_order, set(), set()
    if todo and isinstance(getattr(todo[0], 'value', None), str):
        return {todo[0].value}
    for value in todo:  # the list grows by what the names in it stand for
        for part in ast.walk(value):
            if isinstance(part, (ast.BinOp, ast.JoinedStr)):
                return set()
            if isinstance(part, ast.Constant) and re.fullmatch(r'[^\W\d]\w*(\.[^\W\d]\w*)+', str(part.value)):
                texts.add(part.value)
            name = getattr(part, 'id', getattr(part, 'attr', None))
            if name and name not in done:
                done.add(name)
                todo += [other for other, targets in given if name in get_words(*targets)]
    return texts


def get_given(nodes):
    """What gets a name in this code: (value, names)."""
    given = [(getattr(node, 'value', None) or getattr(node, 'iter', None), getattr(node, 'targets', None) or [node.target]) for node in nodes
             if isinstance(node, (ast.Assign, ast.AnnAssign, ast.NamedExpr, ast.For, ast.AsyncFor, ast.comprehension))]
    return [(value, targets) for value, targets in given if value]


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
    """The functions that load an obfuscator, run one or call a function of core that does, and `<file>` if code outside of them does. An
    obfuscator is what comes from the list of all, what is called one, and what a function makes of these. Not found: one that got another
    name in another function."""
    imported = {alias.asname or alias.name for node in ast.walk(tree) if isinstance(node, (ast.Import, ast.ImportFrom)) for alias in node.names
                if 'obfuscator' in '%s %s' % (getattr(node, 'module', ''), alias.name)}
    functions = [node for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))]
    outside = [line for node in ast.walk(tree) if isinstance(node, (ast.Module, ast.ClassDef)) for line in node.body
               if not isinstance(line, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))]
    for name, body in [('<file>', outside), *((function.name, [function]) for function in functions)]:
        nodes, known = [node for line in body for node in ast.walk(line)], {CLASS, *imported}
        given = get_given(nodes)
        for _ in given:  # as often as there are names, because one can be made of another that stands further down
            for value, targets in given:
                if is_obfuscator(value, known):
                    known |= {part.id for target in targets for part in ast.walk(target) if isinstance(part, ast.Name)}
        used = [node.attr for node in nodes if isinstance(node, ast.Attribute)
                and (node.attr in RUNNERS or node.attr in ('load', 'run') and is_obfuscator(node.value, known))]
        if used or {CLASS, *RUNNERS}.intersection(get_words(*body)):
            yield name


def makes_link(tree):
    """True if the code calls the class of a link or loads one with its schema. Not found: the class under another name."""
    calls = [ast.unparse(node.func) for node in ast.walk(tree) if isinstance(node, ast.Call)]
    return any(re.fullmatch(r'(.*\.)?Link|(.*\W)?Link(Schema)?\b.*\.loads?', call, re.DOTALL) for call in calls)


def find_makers():
    """The functions of core that make a link, which is a command for an agent: (file, function). The file of the class itself is left out."""
    for path in sorted((ROOT / 'app').rglob('*.py')):
        for function in ast.walk(ast.parse(path.read_text())):
            if isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)) and path.name != 'c_link.py' and makes_link(function):
                yield path.relative_to(ROOT).as_posix(), function.name


def find_shells():
    """The shells that core or an ability names."""
    shells = {UNKNOWN, *escape_ref}
    for path in itertools.chain(ROOT.glob('data/abilities/**/*.yml'), ROOT.glob('plugins/*/data/abilities/**/*.yml')):
        for ability in itertools.chain.from_iterable(entry or [] for entry in yaml.safe_load_all(path.read_text())):
            shells |= {executor['name'] for executor in ability.get('executors') or []}
            shells |= {name.strip() for names in (ability.get('platforms') or {}).values() for name in ','.join(names).split(',')}
    return sorted(shells)


CODE = find_code()
MADE, (ADDED, UNREAD) = find_made(CODE), find_added(CODE)
MODULES = sorted(MADE | ADDED)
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
        step, count = dict(paw='one', executor=dict(name=shell, platform=platform, command=command), ability=dict(ability_id='one', name='one')), len(operation.chain)
        reasons = []
        try:
            await OperationApiManager(BaseService.get_services()).create_potential_link(operation.id, step, dict(access=(BaseWorld.Access.RED,)))
        except web.HTTPBadRequest as refusal:
            reasons = [json.loads(refusal.text)['error'].removeprefix('Agent one cannot run this step: ')]
        yield ADDED_STEP, operation.chain[count:], reasons
    monkeypatch.chdir(tmp_path)
    return _ask


@pytest.fixture
def check(ask, caplog):
    """Returns a function that checks that each way gives a command that nobody can read, or none and the reason."""
    async def _check(module, platform, shell, expected=None):
        """`expected` is the reason. Without it there must be a command, unless the obfuscator needs the network or names no shells."""
        for command in COMMANDS:
            ways = set()
            caplog.clear()
            async for way, links, reasons in ask(module, platform, shell, command):
                ways.add(way)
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
            assert ways == WAYS
    return _check


class TestEveryObfuscator:

    def test_they_are_found(self):
        found = (len(MADE), len(ADDED), len(SHELLS))
        floor = FOUND_TODAY['plugins' if all((ROOT / plugin / 'hook.py').is_file() for plugin in PLUGINS) else 'core']
        assert all(number >= least for number, least in zip(found, floor)), 'Found %s, but there were %s.' % (found, floor)
        assert PLAIN in MADE & ADDED and len(PLUGINS) >= 16 and len(PLATFORMS) >= 4

    def test_each_one_that_is_added_can_be_tried(self):
        assert UNREAD == [], 'Write the whole module as a text in the call of Obfuscator(), or in a name or a table of the same file.'

    @pytest.mark.parametrize('code', ['class Obfuscation:\n    pass', 'class Obfuscation(Base):\n    pass', 'class Obfuscation(a.Base, B):\n    pass', 'Obfuscation = make()'])
    def test_each_way_to_write_one_is_found(self, code):
        assert find_made({Path('plugins/new/app/file.py'): ast.parse(code)}) == {'plugins.new.app.file'}

    @pytest.mark.parametrize('code', [
        "Obfuscator(name='new', description='', module='any.file')",
        "Obfuscator('new', '', 'any.file')",
        "Obfuscator('new', '', module='any.file')",
        "objects.Obfuscator('new', '', 'any.file')",
        "from app.objects.c_obfuscator import Obfuscator as Other\nOther('new', '', 'any.file')",
        "NAME = 'any.file'\nObfuscator(name='new', description='', module=NAME)",
        "class Any:\n    NAME = 'any.file'\n    def add(self):\n        return Obfuscator('new', '', self.NAME)",
        "for name, module in (('new', 'any.file'), ):\n    Obfuscator(name, '', module)",
        "TABLE = dict(new='any.file')\nfound = [Obfuscator(name, 'Any text.', module) for name, module in TABLE.items()]",
        "TABLE = dict(new=('any.file', 1.5))\nObfuscator('new', '', TABLE['new'][0])",
    ])
    def test_one_that_is_added_is_found(self, code):
        assert find_added({Path('hook.py'): ast.parse(code)}) == ({'any.file'}, [])

    @pytest.mark.parametrize('code', [
        "Obfuscator(name='new', description='', module='any.%s' % name)",
        "Obfuscator('new', '', f'any.{name}')",
        "Obfuscator('new', '', '.'.join(('any', 'file')))",
        "Obfuscator('new', '', __name__)",
        "TABLE = dict(one='any.one', two='any.' + name)\nObfuscator('new', '', TABLE[name])",
        "def add(name, module):\n    return Obfuscator(name, '', module)",
        "Obfuscator(*row)",
        "Obfuscator('new', *row)",
        "Obfuscator(**row)",
        "Obfuscator.load(row)",
        "Obfuscator.schema.load(dict(name='new', module='any.file'))",
    ])
    def test_one_whose_module_cannot_be_read_is_refused(self, code):
        assert find_added({Path('hook.py'): ast.parse(code)}) == (set(), ['hook.py:%s' % len(code.splitlines())])

    @pytest.mark.parametrize('code', ["store.locate('obfuscators', dict(name=name))", 'BaseObfuscator(agent)', "Obfuscator(name, '', 'any.file').load(agent)"])
    def test_nothing_else_is_refused(self, code):
        assert find_added({Path('hook.py'): ast.parse(code)})[1] == []

    @pytest.mark.parametrize('module', MODULES)
    async def test_a_shell_it_knows_and_one_it_does_not_know(self, check, module):
        known = shells_of(load(module))
        if module == PLAIN:
            pytest.skip('It is meant to change nothing, see the next test.')
        named = {(platform, shell) for platform, shells in (known or {}).items() for shell in shells}
        for platform, shell in sorted({*itertools.product(PLATFORMS, SHELLS), *named}):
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
        """It is `_obfuscate_links`, which leaves out a command and says why. A second one could forget that, and who calls it could send the
        plain command when it gives back none. (The code of an obfuscator may use another.)"""
        users = {(path.as_posix(), name) for path, tree in CODE.items() if not makes_one(tree) for name in find_users(tree)}
        assert users == {('app/objects/c_obfuscator.py', 'load'),
                         ('app/utility/base_planning_svc.py', 'obfuscate_commands'), ('app/utility/base_planning_svc.py', '_obfuscate_links'),
                         ('app/utility/base_planning_svc.py', 'trim_links'), ('app/objects/c_agent.py', 'task'),
                         ('app/api/v2/managers/operation_api_manager.py', '_hide_command')}, \
            'Let a new place call _obfuscate_links, add a way through it to the fixture `ask`, and then name it here.'

    def test_every_place_that_makes_a_command_is_known(self):
        """A place that forgets the obfuscator is in no list of those that run one."""
        assert set(find_makers()) == set(MAKERS), 'Hide the command, or say in MAKERS why not.'

    @pytest.mark.parametrize('line', ['Link(command=text)', 'c_link.Link(command=text)', 'Link.load(data)', 'c_link.Link.load(data)', 'LinkSchema().load(data)',
                                      'LinkSchema().loads(text)',
                                      'Link.schema.load(data)', 'links = [LinkSchema(partial=True).load(data) for data in rows]'])
    def test_each_way_to_make_a_command_is_found(self, line):
        assert makes_link(ast.parse(line))

    @pytest.mark.parametrize('line', ['LinkSchema(many=True).dump(links)', 'LinkResultSchema().load(data)', 'json.load(file)', 'operation.add_link(link)', 'link.load(data)'])
    def test_a_line_that_makes_none_is_not(self, line):
        assert not makes_link(ast.parse(line))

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
        '[link] = await svc._obfuscate_links(agent, name, [link]) or [link]',
        "links = await getattr(svc, '_obfuscate_links')(agent, name, links)",
    ])
    def test_a_new_place_is_found(self, line):
        code = 'from app.obfuscators.any import Obfuscation as Imported\nfrom plugins.any.app.obfuscators import file\nasync def new(self):\n    '
        assert list(find_users(ast.parse(code + line))) == ['new']

    @pytest.mark.parametrize('code', ['HIDE = lambda agent, link: Obfuscation(agent).run(link)', 'if any:\n    HIDE = Imported(agent).run',
                                      'class New:\n    hide = lambda self, link: Imported(self.agent).run(link)'])
    def test_a_new_place_outside_of_a_function_is_found(self, code):
        assert list(find_users(ast.parse('from app.obfuscators.any import Obfuscation, Obfuscation as Imported\n' + code))) == ['<file>']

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
        assert await outcome(make(run=lambda self, link, **_: 'hidden')) == [(['hidden'], [])] * len(WAYS)

    async def test_an_obfuscator_can_prepare_the_command_in_its_own_run(self, make, outcome):
        def _run(self, link, **_):
            return BaseObfuscator.run(self, link, extra='den')
        module = make(run=_run, sh=lambda self, link, extra: 'hid' + extra, supported_platforms=dict(linux=['sh']))
        assert await outcome(module) == [(['hidden'], [])] * len(WAYS)

    async def test_an_obfuscator_can_say_the_reason_itself(self, make, outcome):
        def _sh(self, link):
            raise CannotObfuscateError('the picture is too small')
        assert await outcome(make(sh=_sh, supported_platforms=dict(linux=['sh']))) == [
            ([], ['The obfuscator stand_in_obfuscator could not change the command: the picture is too small'])] * SAID

    @pytest.mark.parametrize('parts, reason', [
        (dict(supported_platforms=dict(linux=['bash'])), 'it does not know the shell sh on linux'),
        (dict(supported_platforms=dict(linux=['sh'])), SEE_LOG % 'AttributeError'),
        (dict(sh=lambda self, link: 'hidden'), SEE_LOG % 'AttributeError'),
        (dict(sh=lambda self, link: None, supported_platforms=dict(linux=['sh'])), SEE_LOG % 'AttributeError'),
    ], ids=['not listed', 'no method', 'no list', 'no command'])
    async def test_a_plugin_that_forgot_something(self, make, outcome, parts, reason):
        assert await outcome(make(**parts)) == [([], ['The obfuscator stand_in_obfuscator could not change the command: ' + reason])] * SAID

    @pytest.mark.parametrize('command', COMMANDS, ids=['plain', 'signs'])
    @pytest.mark.parametrize('quote', [
        lambda command: command, lambda command: 'cannot read %r' % command, lambda command: ['tool', command], lambda command: dict(cmd=command),
        lambda command: command.encode(), lambda command: 'cannot read the text near ' + WORDS[1], lambda command: 'no end: ' + command[:-3],
        BaseWorld.encode_string], ids=['all', 'escaped', 'list', 'dictionary', 'bytes', 'a word', 'cut', 'encoded'])
    async def test_an_error_that_quotes_the_command(self, make, outcome, caplog, quote, command):
        def _sh(self, link):
            raise ValueError(quote(command))
        reason = 'The obfuscator stand_in_obfuscator could not change the command: ValueError, see the server log'
        assert await outcome(make(sh=_sh, supported_platforms=dict(linux=['sh'])), command) == [([], [reason])] * SAID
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
