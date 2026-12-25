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

"""An object knows when it has changed last, whichever way it has changed.

Setting an attribute is noted by itself. What changes a list or dictionary of an object in place has to call mark_changed().
The classes, their lists and the code that changes them are found, EXEMPT says why some need no note.
"""

import ast
import pickle
from pathlib import Path
from unittest import mock

import marshmallow as ma
import pytest

from app.objects.c_ability import Ability
from app.objects.c_adversary import Adversary
from app.objects.c_agent import Agent
from app.objects.c_objective import Objective
from app.objects.c_operation import Operation
from app.objects.c_source import Source
from app.objects.secondclass.c_executor import Executor
from app.objects.secondclass.c_fact import Fact
from app.objects.secondclass.c_goal import Goal
from app.objects.secondclass.c_link import Link
from app.objects.secondclass.c_visibility import Visibility
from app.utility.base_object import BaseObject, ChangeClock

ROOT = Path(__file__).resolve().parents[2]
WATCHED = (Operation, Agent, Link, Visibility, Adversary, Source, Objective, Goal)  # what a page shows while it changes
IN_PLACE = {'add', 'append', 'clear', 'discard', 'extend', 'insert', 'pop', 'popitem', 'remove', 'reverse', 'setdefault', 'sort', 'update'}
EXEMPT = {
    'task links': 'no answer about changes shows the own links of an agent',
    'add_test_variants used': 'the link is a new copy, which no operation has yet',
    'set_pending_executor_removal executors': 'the update of another attribute in the same step notes it',
}


def names_of_lists():
    """The attributes of the watched classes that hold a list or a dictionary, from the schemas and from their code."""
    names = set()
    for cls in WATCHED:
        for name, field in cls.schema.fields.items():
            if isinstance(field, (ma.fields.List, ma.fields.Dict, ma.fields.Function)) or getattr(field, 'many', False):
                names.add(field.attribute or name)
        for node in ast.walk(ast.parse(Path(ROOT, *cls.__module__.split('.')).with_suffix('.py').read_text())):
            if isinstance(node, ast.Assign) and any(isinstance(part, (ast.List, ast.Dict)) or 'dict()' in ast.unparse(part) for part in ast.walk(node.value)):
                names |= {target.attr for target in node.targets if isinstance(target, ast.Attribute) and ast.unparse(target.value) == 'self'}
    return names


def changes_in_place(code, names):
    """-> For each change of one of these lists in place: the names of the function and the list, and whether it is noted after that."""
    for function in ast.walk(ast.parse(code)):
        if isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for nodes, later in _steps(function.body):
                for changed in filter(None, map(_changed_list, nodes)):
                    while isinstance(changed, (ast.Subscript, ast.Call)):  # an entry of the list
                        changed = changed.value if isinstance(changed, ast.Subscript) else getattr(changed.func, 'value', None)
                    if isinstance(changed, ast.Attribute) and changed.attr in names:
                        holder = ast.unparse(changed.value)
                        yield '%s %s' % (function.name, changed.attr), any(
                            _notes(node, holder, changed.attr) for statement in later for node in ast.walk(statement))


def _steps(block, after=()):
    """-> What each statement does by itself, without the statements in it, and the statements that can come after that. Those
    of another branch cannot."""
    for number, statement in enumerate(block):
        rest = [*block[number + 1:], *after]
        body, orelse, last = (getattr(statement, name, None) or [] for name in ('body', 'orelse', 'finalbody'))
        others = [part.body for name in ('handlers', 'cases') for part in getattr(statement, name, ())]
        alone = [node for node in ast.iter_child_nodes(statement) if isinstance(node, (ast.expr, ast.withitem))] if body or others else [statement]
        yield [node for part in alone for node in ast.walk(part)], [statement, *rest]
        yield from _steps(body, [*([] if isinstance(statement, ast.If) else orelse), *last, *rest])
        for branch in (orelse, *others):
            yield from _steps(branch, [*last, *rest])
        yield from _steps(last, rest)


def _changed_list(node):
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in IN_PLACE:
        return node.func.value
    targets = node.targets if isinstance(node, (ast.Assign, ast.Delete)) else [node.target] if isinstance(node, ast.AugAssign) else []
    return next((target.value for target in targets if isinstance(target, ast.Subscript)), None)


def _notes(node, holder, name):
    if isinstance(node, ast.Call):
        return ast.unparse(node.func) == holder + '.mark_changed'
    return isinstance(node, ast.Assign) and '%s.%s' % (holder, name) in map(ast.unparse, node.targets)


class TestChangesInPlace:

    def test_each_is_noted(self):
        names = names_of_lists()
        assert names >= {'chain', 'facts', 'relationships', 'step_notes', 'executors', 'adjustments'}
        found = {}
        for path in sorted((ROOT / 'app').rglob('*.py')):
            for where, noted in changes_in_place(path.read_text(), names):
                found[where] = found.get(where, True) and noted
        assert len(found) >= 10
        assert {where for where, noted in found.items() if not noted} == set(EXEMPT)

    @pytest.mark.parametrize('code', [
        'self.facts.append(1)', 'link.facts += [1]; link.facts[0] = 2', 'del self.facts[0]', 'self.facts[0]["x"] = 1', 'self.facts[0].pop("x")',
        'self.facts.setdefault("x", []).append(1)', 'link.facts.clear(); other.mark_changed()', 'a = self.facts.pop()',
        'for x in y:\n  if x:\n   self.facts.insert(0, x)', 'self.facts.sort(); self.used = []',
        'if not self.facts:\n  self.facts = {}\n self.facts["x"] = 1', 'if x:\n  self.facts.pop()\n else:\n  self.mark_changed()',
        'try:\n  x()\n except E:\n  self.facts.pop()\n else:\n  self.mark_changed()', 'self.mark_changed(); self.facts.pop()'])
    def test_a_missing_note_is_found(self, code):
        assert (('f facts', False) in changes_in_place('def f():\n ' + code, {'facts'}))

    @pytest.mark.parametrize('code', [
        'self.facts.append(1); self.mark_changed()', 'link.facts = [1]', 'link.facts.append(1)\n if x:\n  link.mark_changed()', 'facts.append(1)',
        'self.facts.index(1)', 'x = self.facts[0]', 'self.other.append(1)', 'self.facts.remove(1); self.facts = self.facts', 'x = {**self.facts}',
        'if self.facts.pop():\n  self.mark_changed()', 'for x in y:\n  if x:\n   self.facts.pop()\n self.mark_changed()',
        'with x:\n  self.facts.pop()\n  self.mark_changed()', 'try:\n  self.facts.pop()\n finally:\n  self.mark_changed()'])
    def test_other_code_is_not(self, code):
        assert all(noted for _, noted in changes_in_place('def f():\n ' + code, {'facts'}))


@pytest.fixture
def link():
    executor = Executor(name='sh', platform='linux', command='id')
    link = Link(command='', paw='1', ability=Ability(ability_id='1', executors=[executor]), executor=executor)
    link.facts, link.used = [Fact('a', 'b')], [Fact('c', 'd')]
    return link


class TestLastChange:

    def test_the_moments_only_rise(self):
        moments = [ChangeClock.next_moment() for _ in range(1000)]
        with mock.patch('app.utility.base_object.time.time_ns', lambda: 0):
            moments += [ChangeClock.next_moment() for _ in range(1000)]
        assert moments == sorted(set(moments))
        with mock.patch.object(ChangeClock, '_last', 0):
            ChangeClock.go_past(moments[-1] + 10 ** 12)
            assert ChangeClock.next_moment() > moments[-1] + 10 ** 12

    def test_of_a_part(self, link):
        """Those that are shown count, but not what each result changes of a fact: many links share one."""
        for part in (link, link.ability, link.executor, link.visibility, link.facts[0], link.used[0]):
            before = link.last_change()
            part.name = 'new'
            assert link.last_change() > before, part
            for name in part.UNNOTED:
                before = link.last_change()
                setattr(part, name, getattr(part, name))
                assert link.last_change() == before, (part, name)

    def test_what_does_not_count_is_shown(self):
        """PARTS_APART and UNNOTED name attributes of the schema, else a new name of one would go unseen."""
        exceptions = [(cls, name) for cls in BaseObject.__subclasses__() for name in (*cls.PARTS_APART, *cls.UNNOTED)]
        assert len({cls for cls, _ in exceptions}) >= 3
        for cls, name in exceptions:
            assert name in {field.attribute or shown for shown, field in cls.schema.fields.items()}, cls

    def test_of_an_object_that_an_older_version_has_saved(self, link):
        """It has not changed since the start, and is as good as any other after its first change."""
        for obj in (link, link.ability, link.executor, link.visibility, *link.facts, *link.used):
            obj.__dict__.pop('_changed_at')
        link.__dict__.pop('_chained_at', None)
        restored = pickle.loads(pickle.dumps(link))
        assert restored.last_change() == restored.chained_at == 0
        restored.jitter = 1
        assert restored.last_change() > 0

    def test_of_an_object_without_a_schema(self):
        obj = BaseObject()
        before = obj.last_change()
        obj.mark_changed()
        assert obj.last_change() > before
