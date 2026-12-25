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

"""A set of texts has another order in each process. What the server saves, or compares with what it has saved, does not follow it.

An operation runs in one process here and goes on in others, as after a stop and a start: no agent gets a command again that it has
done. The second test reads the code of core and finds where the order of a set gets into a list, a text or a loop, in the forms that
`test_a_place_is_found` shows. It does not know a set that comes from a library, one that is in a list or a tuple, an attribute that is a
set in one class and something else in another, what `update` adds to a dictionary, or what a function of a library does with a set,
apart from those in IN_ORDER.
"""

import ast
import asyncio
import importlib
import itertools
import json
import os
import pkgutil
import subprocess
import sys
from collections import defaultdict
from pathlib import Path
from unittest import mock

import marshmallow as ma
import pytest

import app.objects
from app.objects.c_ability import Ability
from app.objects.c_adversary import Adversary
from app.objects.c_agent import Agent
from app.objects.c_obfuscator import Obfuscator
from app.objects.c_operation import Operation
from app.objects.c_planner import Planner
from app.objects.c_source import Source
from app.objects.secondclass.c_executor import Executor
from app.objects.secondclass.c_fact import Fact
from app.objects.secondclass.c_link import Link
from app.service.data_svc import DataService
from app.service.file_svc import FileSvc
from app.service.knowledge_svc import KnowledgeService
from app.service.planning_svc import PlanningService
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld

ROOT = Path(__file__).parents[2]
OTHER_ORDERS = 5  # so many processes go on with the operation, each with another order
TRAITS = ['host.name', 'file.path', 'user.name', 'user.password']
OBFUSCATORS = sorted(path.stem for path in (ROOT / 'app/obfuscators').glob('*.py') if path.stem != '__init__')


async def _start():
    """The services that plan, with what is saved in the current folder."""
    BaseService._services.clear()
    for name, file in dict(main='default.yml', agents='agents.yml', payloads='payloads.yml').items():
        BaseWorld.apply_config(name, BaseWorld.strip_yml(ROOT / 'conf' / file)[0])
    data_svc, knowledge_svc, file_svc = DataService(), KnowledgeService(), FileSvc()
    file_svc.data_svc = data_svc
    data_svc.add_service('event_svc', mock.AsyncMock())
    if Path('data/object_store').exists():
        await knowledge_svc.restore_state()
        await data_svc.restore_state()
    for name in OBFUSCATORS:
        await data_svc.store(Obfuscator(name=name, description='', module='app.obfuscators.' + name))
    return data_svc, PlanningService()


async def _make_operations(data_svc):
    """One for each obfuscator and for each kind of step, with abilities that use one value, two, and so on. Each trait has two."""
    abilities = [Ability(ability_id='uses-%d' % number, name='uses %d' % number, executors=[
        Executor('sh', 'linux', command='echo %s' % ' '.join('#{%s}' % trait for trait in TRAITS[:number]))]) for number in range(1, len(TRAITS) + 1)]
    facts = [Fact(trait=trait, value=value, source='given') for trait in TRAITS for value in ('one', 'two')]
    source = Source(id='given', name='given', facts=facts)
    for obj in (*abilities, source):
        await data_svc.store(obj)
    ids = [ability.ability_id for ability in abilities]
    agent = await data_svc.store(Agent(paw='paw', platform='linux', executors=['sh']))
    for obfuscator, steps in itertools.product(OBFUSCATORS, (ids, [dict(ability_id=ability_id) for ability_id in ids])):
        await data_svc.store(Operation(
            name=obfuscator, agents=[agent], obfuscator=obfuscator, planner=Planner(),
            adversary=Adversary(atomic_ordering=steps), source=source))


async def _plan(data_svc, planning_svc, done=lambda number: True):
    """The commands that each operation gives now. An agent does those that `done` says."""
    found = []
    for operation in await data_svc.locate('operations'):
        links = await planning_svc.get_links(operation)
        for number, link in enumerate(links):
            if done(number):
                link.set_result(0, None)
                link.finish = BaseWorld.get_current_timestamp()
                operation.add_link(link)
        found.append([BaseWorld.decode_bytes(link.command) for link in links])
    return found


async def _go_on():
    """What another process does: it goes on with the saved operations, or makes them if there are none. An agent does every second command."""
    data_svc, planning_svc = await _start()
    if not data_svc.ram['operations']:
        await _make_operations(data_svc)
    commands = await _plan(data_svc, planning_svc, done=lambda number: number % 2)
    await data_svc.save_state()
    await data_svc.get_service('knowledge_svc').save_state()
    return commands


def _in_another_process(order):
    """What _go_on() finds in a process with this order of sets."""
    answer = subprocess.run([sys.executable, __file__], env=dict(os.environ, PYTHONHASHSEED=str(order), PYTHONPATH=str(ROOT)),
                            capture_output=True, text=True, timeout=300)
    assert answer.returncode == 0, answer.stderr
    return json.loads(answer.stdout.splitlines()[-1])


@pytest.fixture
def folder(tmp_path, monkeypatch, init_base_world):
    """A new one with nothing saved. The services and settings that were there before come back."""
    (tmp_path / 'data').mkdir()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(BaseService, '_services', {})
    monkeypatch.setattr(BaseWorld, '_app_configuration', {})


ALL_COMMANDS = sum(2 ** number for number in range(1, len(TRAITS) + 1))  # each trait has two values


@pytest.mark.usefixtures('folder')
class TestCommandsAfterAStart:

    def test_no_agent_gets_a_command_again(self):
        """After each start it gets those that it has not done, and only those."""
        expected, wrong = None, {}
        for order in range(1, OTHER_ORDERS + 1):
            found = _in_another_process(order)
            assert len(found) == 2 * len(OBFUSCATORS) >= 4
            if expected is None:
                assert [len(set(commands)) for commands in found] == [ALL_COMMANDS] * len(found)
            elif found != expected:
                wrong[order] = found, expected
                break
            expected = [commands[::2] for commands in found]
        assert wrong == {}

    async def test_a_command_of_an_older_version_is_known(self):
        """Older versions saved the facts of a command in any order."""
        data_svc, planning_svc = await _start()
        await _make_operations(data_svc)
        await _plan(data_svc, planning_svc)
        links = [link for operation in data_svc.ram['operations'] for link in operation.chain]
        assert len(links) == len(data_svc.ram['operations']) * ALL_COMMANDS
        for link in links:
            link.plaintext_command = None  # else a command of a step with an id is known by its text
        for order in itertools.permutations(range(len(TRAITS))):
            for link in links:
                link.used = [link.used[place] for place in order if place < len(link.used)]
            assert await _plan(data_svc, planning_svc) == [[]] * len(data_svc.ram['operations']), order

    @pytest.mark.parametrize('first, second, is_same', [
        ([('a', 1), ('b', 2)], [('b', 2), ('a', 1)], True), ([('a', 1), ('b', 2)], [('a', 2), ('b', 1)], False),
        ([('a', 1), ('a', 2)], [('a', 2), ('a', 1)], False),  # a command has the first value of a trait in each place
        ([('a', 1), ('b', 2), ('a', 2)], [('a', 1), ('a', 2), ('b', 2)], True), ([('a', 1)], [('a', 1), ('a', 1)], False),
    ])
    def test_the_facts_of_a_command(self, first, second, is_same):
        links = [Link(command='', paw='paw', ability=Ability(ability_id='one'), used=[Fact(trait=trait, value=value) for trait, value in facts])
                 for facts in (first, second)]
        assert (links[0] == links[1]) == links[0].used_the_same(links[1]) == is_same


FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
GIVE_A_SET = {'union', 'intersection', 'difference', 'symmetric_difference'}
IN_ANY_ORDER = {'set', 'frozenset', 'sorted', 'len', 'any', 'all', 'sum', 'min', 'max', 'update', *GIVE_A_SET}  # what they give is the same for each order
IN_ORDER = {'list', 'tuple', 'iter', 'enumerate', 'zip', 'zip_longest', 'map', 'starmap', 'filter', 'reduce', 'accumulate', 'islice', 'str', 'repr', 'format', 'join',
            'extend', 'fromkeys', 'deque', 'Counter', 'chain', 'from_iterable', 'product', 'combinations', 'permutations', 'dumps', 'json_response', 'print', 'debug',
            'info', 'warning', 'error'}
NO_TIES = {'sorted', 'str', 'repr'}  # sorted(), min() and max() with another key keep the order of those with the same key
KINDS = ('set', 'sets', 'keys')  # 'sets' is a dictionary of sets, 'keys' the keys or items of a dictionary: what is left of these after `- other` is a set
# Why nothing that is saved or compared has the order of the set there -> the places, as (file, function)
HARMLESS = {
    'A page or an answer shows it, and nothing keeps it.': {
        ('app/api/v2/handlers/payload_api.py', 'get_payloads')},
    'A message shows it.': {
        ('app/api/v2/managers/config_api_manager.py', '_select_abilities'), ('app/objects/c_adversary.py', 'start_error'),
        ('app/service/data_svc.py', '_check_payload_overlaps'), ('app/service/rest_svc.py', '_select_abilities')},
    'A stored object has to match one of them.': {('app/service/app_svc.py', 'run_scheduler')},
    'The same is done with each of them, and none has to do with another.': {
        ('app/api/v2/managers/base_api_manager.py', 'filter_fields'), ('app/api/v2/managers/fact_api_manager.py', '__init__'),
        ('app/contacts/contact_tcp.py', 'stop'), ('app/objects/secondclass/c_fact.py', ''), ('app/service/planning_svc.py', '_record_notes'),
        ('app/service/plugin_svc.py', '_tasks_of'), ('app/utility/plugin_routes.py', '_end'), ('app/utility/rule_set.py', 'is_fact_allowed')},
    'It has only one.': {('app/api/v2/managers/fact_api_manager.py', 'access_to_record'), ('app/service/contact_svc.py', 'get_reports_by_team')},
    'The largest one is taken, and those that are equal are the same.': {('app/service/file_svc.py', 'find_uploading_agent')},
    'It is a list or a tuple there, no set.': {('app/utility/base_object.py', '_is_same')},
    'It becomes the end of str.endswith().': {('app/service/plugin_svc.py', '_payloads_of')},
}


def _name(node):
    return getattr(node, 'attr', getattr(node, 'id', None))


class SetsInSources:
    """What is a set in these source files, {file: text}, and where something is made that has the order of one.

    A set is followed through variables, attributes, what a function returns and what it is given, by their names. What it cannot follow
    is in the text at the top of this file."""

    def __init__(self, files):
        self.trees = {file: ast.parse(text) for file, text in files.items()}
        self.nodes = [node for tree in self.trees.values() for node in ast.walk(tree)]
        self.parents = {child: node for node in self.nodes for child in ast.iter_child_nodes(node)}
        self.functions = defaultdict(list)
        for node in self.nodes:
            if isinstance(node, FUNCTIONS):
                self.functions[node.name].append(node)
        self.known, self.others, before = set(), set(), None  # known: (where, name, kind). others: attributes that hold something else too
        while before != (len(self.known), len(self.others)):
            before = len(self.known), len(self.others)
            self.others = set()  # what a name holds may have become known since the last time
            for node in self.nodes:
                self._learn(node)

    def _around(self, node, kinds):
        while node and not isinstance(node, kinds):
            node = self.parents.get(node)
        return node

    def _learn(self, node):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                several = isinstance(target, ast.Tuple) and isinstance(node.value, ast.Tuple)
                for one, value in zip(target.elts, node.value.elts) if several else [(target, node.value)]:
                    self._learn_name(one, value)
        elif isinstance(node, (ast.AnnAssign, ast.NamedExpr)) and node.value:
            self._learn_name(node.target, node.value)
        elif isinstance(node, ast.Return) and node.value:
            function = self._around(node, FUNCTIONS)
            if any((_name(decorator) or '').endswith('property') for decorator in function.decorator_list):
                self._learn_attribute(function.name, self._around(function, ast.ClassDef), node.value)
            elif self.kind(node.value):
                self.known.add((None, function.name + '()', self.kind(node.value)))
        elif isinstance(node, (ast.For, ast.AsyncFor, ast.comprehension)):
            view, target = getattr(node.iter, 'func', None), node.target
            if _name(view) in ('values', 'items') and self.kind(getattr(view, 'value', None)) == 'sets':
                target = target.elts[-1] if isinstance(target, ast.Tuple) else target if _name(view) == 'values' else None
                if isinstance(target, ast.Name):
                    self.known.add((self._around(node, FUNCTIONS), target.id, 'set'))
        elif isinstance(node, ast.Call):
            for function in self.functions[_name(node.func)]:
                names = [arg.arg for arg in function.args.posonlyargs + function.args.args]
                given = [*zip(names[names[:1] in (['self'], ['cls']):], node.args), *((keyword.arg, keyword.value) for keyword in node.keywords)]
                self.known |= {(function, name, self.kind(value)) for name, value in given if self.kind(value)}

    def _learn_name(self, target, value):
        if isinstance(target, ast.Attribute):
            self._learn_attribute(target.attr, self._around(target, ast.ClassDef) if _name(target.value) == 'self' else None, value)
        elif isinstance(target, ast.Name) and self.kind(value):
            self.known.add((self._around(target, FUNCTIONS), target.id, self.kind(value)))

    def _learn_attribute(self, name, owner, value):
        kind = self.kind(value)
        if kind:
            self.known |= {(owner, name, kind), (None, name, kind)}
        elif not (isinstance(value, ast.Constant) and value.value is None):
            self.others.add(name)

    def _find(self, name, places):
        return next((kind for place in places for kind in KINDS if (place, name, kind) in self.known), None)

    def kind(self, node):
        """One of KINDS, None for anything else."""
        if isinstance(node, (ast.Set, ast.SetComp)):
            return 'set'
        if isinstance(node, ast.Await):
            return self.kind(node.value)
        if isinstance(node, ast.IfExp):
            return self._first_kind(node.body, node.orelse)
        if isinstance(node, ast.BoolOp):
            return self._first_kind(*node.values)
        if isinstance(node, ast.BinOp):
            kind = self._first_kind(node.left, node.right) if isinstance(node.op, (ast.BitOr, ast.BitAnd, ast.BitXor, ast.Sub)) else None
            return 'set' if kind == 'keys' else kind
        if isinstance(node, (ast.Dict, ast.DictComp)):
            return 'sets' if any(value and self.kind(value) for value in getattr(node, 'values', None) or [getattr(node, 'value', None)]) else None
        if isinstance(node, ast.Subscript):
            return 'set' if self.kind(node.value) == 'sets' else None
        if isinstance(node, ast.Call):
            return self._kind_of_call(node)
        if isinstance(node, ast.Attribute):
            own = [self._around(node, ast.ClassDef)] if _name(node.value) == 'self' else []
            return self._find(node.attr, own + [None] * (node.attr not in self.others))
        if isinstance(node, ast.Name):
            places = [self._around(node, FUNCTIONS)]
            while places[-1]:
                places.append(self._around(self.parents[places[-1]], FUNCTIONS))
            return self._find(node.id, places)

    def _first_kind(self, *nodes):
        kinds = set(map(self.kind, nodes))
        return next((kind for kind in KINDS if kind in kinds), None)

    def _kind_of_call(self, node):
        name, owner = _name(node.func), getattr(node.func, 'value', None)
        if name in GIVE_A_SET or name in ('set', 'frozenset') and not owner:
            return 'set'
        if name == 'defaultdict':
            return 'sets' if node.args and _name(node.args[0]) == 'set' else None
        if name == 'dict':
            return 'sets' if 'set' in map(self.kind, [keyword.value for keyword in node.keywords]) else self._first_kind(*node.args)
        if name in ('keys', 'items') and owner:
            return 'keys'
        if name == 'copy' and owner:
            return self.kind(owner)
        if name in ('get', 'pop', 'setdefault') and owner:
            return 'set' if self.kind(owner) == 'sets' else None
        return self._find('%s()' % name, [None])

    @staticmethod
    def _is_in_any_order(node):
        keys = [_name(keyword.value) for keyword in getattr(node, 'keywords', ()) if keyword.arg == 'key']
        return _name(getattr(node, 'func', None)) in IN_ANY_ORDER and NO_TIES.issuperset(keys)

    def _gives_its_order(self, node):
        around = self.parents[node]
        if isinstance(around, ast.comprehension):
            made = self.parents[around]
            return not isinstance(made, ast.SetComp) and not self._is_in_any_order(self.parents[made])
        if isinstance(around, ast.Call):
            name = _name(around.func)
            return node in around.args and (name in IN_ORDER or name in IN_ANY_ORDER and not self._is_in_any_order(around))
        if isinstance(around, ast.Assign):  # a, b = {1, 2}, or a[:] = {1, 2}
            return any(isinstance(target, (ast.Tuple, ast.List)) or isinstance(getattr(target, 'slice', None), ast.Slice) for target in around.targets)
        if isinstance(around, ast.AugAssign):
            return isinstance(around.op, ast.Add)
        if isinstance(around, ast.Attribute):
            return around.attr == 'pop'
        if isinstance(around, ast.Starred):
            return not isinstance(self.parents[around], ast.Set)
        if isinstance(around, ast.Tuple):  # the values for the text before it
            around = self.parents[around]
        return isinstance(around, (ast.For, ast.AsyncFor, ast.FormattedValue, ast.YieldFrom)) or isinstance(around, ast.BinOp) and isinstance(around.op, ast.Mod)

    def places(self):
        """-> (how often a set is used, where its order gets into something as {(file, function): lines})"""
        used, places = 0, defaultdict(list)
        for file, tree in self.trees.items():
            for node in ast.walk(tree):
                if isinstance(node, ast.expr) and not isinstance(getattr(node, 'ctx', None), (ast.Store, ast.Del)) and self.kind(node) == 'set':
                    used += 1
                    if self._gives_its_order(node):
                        places[file, getattr(self._around(node, FUNCTIONS), 'name', '')].append(node.lineno)
        return used, dict(places)


class TestOrderOfSets:

    @pytest.fixture(scope='class')
    def sources(self):
        files = [ROOT / 'server.py', *sorted((ROOT / 'app').rglob('*.py'))]
        return SetsInSources({file.relative_to(ROOT).as_posix(): file.read_text(encoding='utf-8') for file in files})

    def test_it_gets_into_nothing_that_is_saved_or_compared(self, sources):
        """Sort the set, or keep the values in a list (`list(dict.fromkeys(values))`), if this finds a new place."""
        used, places = sources.places()
        harmless = set().union(*HARMLESS.values())
        # As many as on 25 Dec 2026. It was 500 while each name `access` was taken for a set: 287 places, and none of them is one.
        assert len(sources.trees) >= 130 and used >= 400
        assert {place: lines for place, lines in places.items() if place not in harmless} == {}
        assert harmless - set(places) == set(), 'These need no reason any more'

    @pytest.mark.parametrize('code', [
        'for x in {1, 2}: save(x)', 'a = {1, 2}; save(list(a))', 'a = set(b); save([x for x in a])', 'a = set(b) - c; save(tuple(a))',
        'a = frozenset(b); save(", ".join(a))', 'a = {x for x in b}; save(*a)', 'a = b or set(); save(a.pop())', 'a, b = 1, set(); save("%s" % b)',
        'a = set(b); save("%s %s" % (1, a))', 'a = set(b); save(f"{a}")', 'a = defaultdict(set); save(list(a[1]))', 'a = {1: {2}}; save(list(a.get(1)))',
        'class A:\n    def __init__(self): self.a = set()\n    def b(self): return list(self.a)\ndef save(a): return list(a.a)',
        'def b(): return {1, 2}\ndef c(): save(list(b()))', 'def b(a): return [x for x in a]\ndef c(): b({1, 2})',
        'def b(*, a): return list(a)\ndef c(): b(a=set(d))', 'async def b(): return set(a)\nasync def c(): save(list(await b()))',
        'a = [1]; a += {2, 3}', 'a = {1: {2, 3}}; b = []; b += a[1]', 'a = dict(b=set()); save(list(a["b"]))', 'def b(a): yield from set(a)',
        'a, b = {1, 2}', 'a, *b = set(c)', 'a = []; a[:] = {1, 2}',
        'save(sorted({1, 2}, key=len))', 'a = set(b); save(max(a, key=lambda x: x.c))', 'a = set(b); save(sorted((x for x in a), key=len))',
        'save(list(a.keys() - b))', 'b = a.items(); save([x for x in c - b])', 'a = b.keys() | set(); save(list(a))', 'save(dict.fromkeys(a.keys() & b))',
        'a = defaultdict(set)\nfor b, c in a.items(): save(list(c))', 'a = {1: {2, 3}}; save([list(b) for b in a.values()])',
        'class A:\n    @property\n    def a(self): return {1, 2}\ndef save(a): return list(a.a)',
        'class A:\n    def __init__(self): self.a = b()\ndef save(a): return list(a.a)\ndef b(): return c()\ndef c(): return {1, 2}',
    ])
    def test_a_place_is_found(self, code):
        assert SetsInSources({'file': code}).places()[1] != {}

    @pytest.mark.parametrize('code', [
        'save(sorted({1, 2}))', 'a = set(b); save(1 in a)', 'a = list(dict.fromkeys(b)); save([x for x in a])', 'a = {1, 2}; save(sorted(x for x in a))',
        'a = {1, 2}; save({x + 1 for x in a})', 'a = {1, 2}; save(any(x for x in a))', 'a = set(b); save(len(a))', 'a = {1, 2}; save({*a, 3})',
        'a = {1, 2}; a.discard(1)', 'a = {1: 2}; save(list(a))', 'def b(a): return 1 in a\ndef c(): b({1, 2})',
        'a = {1}; a |= {2, 3}', 'a, b = {1}, {2}', 'a[1] = {1, 2}', 'save(sorted({1, 2}, key=str))', 'save(list(a.keys()))', 'save([x for x in a.items()])',
        'a = {1: {2, 3}}; save([b for b in a.items()])', 'a = {1: [2, 3]}; save([list(b) for b in a.values()])',
        'a = b.keys(); save(sorted(a - c))', 'save(1 in a.keys() - b)', 'class A:\n    @property\n    def a(self): return [1, 2]\ndef save(a): return list(a.a)',
    ])
    def test_what_has_no_order_of_a_set_is_not_found(self, code):
        assert SetsInSources({'file': code}).places()[1] == {}

    def test_a_list_that_is_shown_or_saved_is_sorted(self, sources):
        """Where the schema of an object has a list and the object has a set."""
        found, values = [], ['value %d' % number for number in range(20)]
        for module in pkgutil.walk_packages(app.objects.__path__, app.objects.__name__ + '.'):
            for cls in vars(importlib.import_module(module.name)).values():
                if isinstance(cls, type) and cls.__module__ == module.name and isinstance(getattr(cls, 'schema', None), ma.Schema):
                    sets = {name for owner, name, kind in sources.known if kind == 'set' and getattr(owner, 'name', '') == cls.__name__}
                    lists = {field for field, value in cls.schema.fields.items() if isinstance(value, ma.fields.List)}
                    for name in sets & lists:
                        obj = cls.__new__(cls)
                        setattr(obj, name, set(values))
                        found.append((cls.__name__, name, cls.schema.dump(obj)[name]))
        assert len(found) >= 1
        assert [(cls, name) for cls, name, shown in found if shown != sorted(values)] == []


if __name__ == '__main__':
    print(json.dumps(asyncio.run(_go_on())))
