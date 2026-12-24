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

"""A task that core starts is held until it ends, and an error in it is seen.

The event loop itself refers to its tasks only weakly. So whoever starts one waits for it, or starts it with run_in_background.
The places are found in the code of core.

The code is read, not run, so this is not seen: a wait that comes before the start; a wait or a cancel() that is skipped because
of a condition or an error, also one in the task that was awaited before; a wait that ends because its own function is cancelled,
for example by a time limit where that is called; a name that gets a second task while the first one runs; an error that the
waiting function catches and drops, or does not ask for after asyncio.wait, which raises none; an error in a list of results of
which only a part is read, or in a name that is read only before it gets its result; a function that starts tasks and is looked up
by its name as a text; a coroutine that nobody starts; threads; and the tasks that a library starts for us.

What is not understood counts as dropped, also where it does no harm. That is so for tasks of create_task that are put into a list
with append(), are unpacked into several names or are cancelled as the `pending` of asyncio.wait; for a loop over such tasks with
a condition or an early end in it; for asyncio.wait in the block of any `async with`; and for gather and as_completed with tasks
from a dictionary, an attribute, another function or a list that is used in a way this test does not know, for example one that
another function gets too, unless they were just told to cancel(). All of these but the last are accepted with run_in_background
instead of create_task.
"""

import ast
import asyncio
import gc
import logging
from pathlib import Path

import pytest

from app.utility import background_task
from app.utility.background_task import run_in_background

ROOT = Path(__file__).parents[2]
STARTERS = {'create_task', 'ensure_future', 'run_coroutine_threadsafe', 'gather', 'shield', 'as_completed', 'run_in_executor', 'Task'}
RUNNERS = {'run_until_complete', '_run_until_done'}  # they wait for the task without the word await
PASS_ON = STARTERS | {'wait', 'wait_for'}  # what waits for their result waits for the task too
COLLECTIONS = (ast.List, ast.Set, ast.Tuple, ast.Dict, ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp, ast.Starred, ast.IfExp)
FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)
TYPE_CHECKS = {'isinstance', 'issubclass', 'cast'}
LOOPS = (ast.For, ast.AsyncFor, ast.While)
CHOICES = (*LOOPS, ast.If, ast.IfExp, ast.BoolOp, ast.Match, ast.Break, ast.Continue, ast.Return, ast.Raise, ast.GeneratorExp, *FUNCTIONS)
ASSIGNMENTS = (ast.Assign, ast.AnnAssign, ast.AugAssign, ast.NamedExpr)
READERS = (ast.Starred, ast.For, ast.comprehension, ast.If, ast.UnaryOp)  # they do not change a list
AT_THE_END = 'the server ends then, and run_tasks in server.py stops every task that is left'
HANDED_ON = {  # tasks that somebody else holds: where they are started -> how many, and who that is
    'app/utility/background_task.py run_in_background': (1, 'nobody; this is the function that holds them'),
    'app/service/data_svc.py _load_abilities': (1, '_finish_tasks, which gets the list of the tasks and logs an error in one'),
    'app/service/app_svc.py _destroy_plugins': (1, AT_THE_END),
    'app/service/contact_svc.py deregister_contacts': (1, AT_THE_END),
    'app/contacts/contact_tcp.py handle_sessions': (1, '_handle_session, which logs its own errors; it is cancelled with the round it belongs to'),
}


def _name(node):
    return node.attr if isinstance(node, ast.Attribute) else node.id if isinstance(node, ast.Name) else None


def _ends_by_itself(wait):
    """Whether this call of asyncio.wait can end before its tasks do because of its own options"""
    options = {keyword.arg: ast.unparse(keyword.value) for keyword in wait.keywords}  # those of **options have the name None
    return None in options or options.get('timeout', 'None') != 'None' or not options.get('return_when', 'ALL_COMPLETED').endswith('ALL_COMPLETED')


class _Source:
    """The code of one file: which tasks it starts, and whether the function that starts one waits for it."""

    def __init__(self, text, path='the text'):
        self.path, self.tree = path, ast.parse(text)
        self.parents = {child: node for node in ast.walk(self.tree) for child in ast.iter_child_nodes(node)}

    def starts(self):
        """Yields each node that starts a task or names a function that does, for example to hand it on."""
        for node in ast.walk(self.tree):
            if isinstance(node, (ast.Attribute, ast.Name)) and _name(node) in STARTERS:
                call = self.parents[node]
                if not isinstance(call, ast.Call) or call.func is not node:
                    if _name(node) != 'Task' or isinstance(call, (ast.Assign, ast.Call)) and _name(getattr(call, 'func', None)) not in TYPE_CHECKS:
                        yield node  # but not where Task is a type hint
                elif _name(node) != 'shield' or not self._is_task(call.args[0]):
                    yield call
            elif isinstance(node, ast.ImportFrom) and node.module == 'asyncio':
                yield from (alias for alias in node.names if alias.name in STARTERS and alias.asname)

    def dropped(self):
        """The places that start a task and do not wait for it, with their lines."""
        places = {}
        for start in self.starts():
            if not isinstance(start, ast.Call) or not self._is_waited_for(start):
                places.setdefault('%s %s' % (self.path, getattr(self._around(start), 'name', '')), []).append(start.lineno)
        return places

    @staticmethod
    def _is_task(node):
        """Whether what is given to shield() is a task already: one with a name is found where it starts."""
        return isinstance(node, ast.Name) or isinstance(node, ast.Call) and _name(node.func) in STARTERS | {'run_in_background'}

    def _is_waited_for(self, start):
        if self._is_in_group(start) or self._starts_nothing(start):
            return True
        end, calls = self._follow(start)
        uses, is_kept = self._uses(end)
        uses += [one for use in uses for one in self._each(use)]
        ways = [(end, calls), *((end, calls + more) for end, more in map(self._follow, uses))]
        losses = [self._losses(end, calls) for end, calls in ways if self._is_wait(end)]
        cancels = [node for node in uses if isinstance(self.parents[node], ast.Attribute) and self.parents[node].attr == 'cancel']
        if any('gather' in lost for lost in losses):  # it takes the error away, so that asyncio does not report it either: only await shows it
            return any(self._is_wait(end) and not self._losses(end, calls) and 'wait' not in map(_name, (call.func for call in calls)) for end, calls in ways)
        if cancels and {'wait', 'shield'} & {_name(call.func) for call in calls}:
            return False  # it cancels the wait, not the task
        if any(self._is_cleanup(node) for node in cancels):
            return bool(losses)  # a wait that ends early is enough then
        # A task that is in an attribute too goes on without the wait. After a wait that ends without an error the next lines run.
        harmless = ({'shield'} if is_kept else set()) | ({'wait'} if cancels else set())
        return any(lost <= harmless for lost in losses)

    def _losses(self, end, calls):
        """What on the way of a task to the place that waits for it can leave the task running, or hides its error"""
        losses = set()
        for number, call in enumerate(calls):
            name, options = _name(call.func), {keyword.arg: ast.unparse(keyword.value) for keyword in call.keywords}
            if name == 'wait':  # it does not cancel its tasks when it is cancelled itself: by a time limit, or by a task group
                losses |= {'wait'} if _ends_by_itself(call) else set()
                losses |= {'wait_for'} & {_name(outer.func) for outer in calls[number:]}
                losses |= {'async with'} if isinstance(self._around(end, ast.AsyncWith), ast.AsyncWith) else set()
            elif name == 'shield':  # it ends when the function that waits is cancelled
                losses.add(name)
            elif name == 'gather' and (options.get('return_exceptions') != 'True' or not self._is_used(end)):
                losses.add(name)  # it ends with the first error, or else its result is the only place where an error is
        return losses

    def _starts_nothing(self, call):
        """Whether gather() or as_completed() gets only tasks: they are found where they start"""
        return _name(call.func) in {'gather', 'as_completed'} and bool(call.args) and \
            all(self._is_held(node) or self._is_cancelled(node) for node in call.args)

    def _is_held(self, node, seen=()):
        """Whether this is a task of run_in_background or a collection of only such tasks, also one with a name in this function"""
        if isinstance(node, (ast.List, ast.Set, ast.Tuple)):
            return all(self._is_held(one, seen) for one in node.elts)
        if isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.Starred)):
            return self._is_held(node.value if isinstance(node, ast.Starred) else node.elt, seen)
        if not isinstance(node, ast.Name) or node.id in seen:
            return isinstance(node, ast.Name) or self._is_started_held(node) or ast.unparse(node) in {'list()', 'set()'}
        places = [place for place in ast.walk(self._around(node)) if node.id in  # in ast.arg, or in ast.Global
                  (getattr(place, 'id', None), isinstance(place, ast.arg) and place.arg, *getattr(place, 'names', ()))]
        seen, given = (*seen, node.id), {place: self._follow(place)[0] for place in places if not isinstance(getattr(place, 'ctx', None), ast.Load)}
        if not given or not all(isinstance(user, ASSIGNMENTS) and self._is_held(user.value, seen) for user in given.values()):
            return False
        is_one_task = all(self._is_started_held(one) for user in given.values() for one in
                          (user.value.elts if isinstance(user.value, ast.Tuple) else [user.value]))
        return is_one_task or all(self._adds_only_held(place, seen) for place in places)

    @staticmethod
    def _is_started_held(node):
        return isinstance(node, ast.Call) and _name(node.func) == 'run_in_background'

    def _adds_only_held(self, place, seen):
        """Whether nothing but tasks of run_in_background can get into a list where its name stands here"""
        user = self.parents[place]
        if isinstance(user, ast.Attribute):
            call = self.parents[user]
            return isinstance(call, ast.Call) and call.func is user and all(self._is_held(one, seen) for one in call.args)
        if isinstance(user, ast.Tuple) and isinstance(place.ctx, ast.Store):  # one of several names that get a value here
            place, user = user, self.parents[user]
        return self._is_only_read(place) or isinstance(user, ASSIGNMENTS) and user.value is not place and len(getattr(user, 'targets', [0])) == 1

    def _is_only_read(self, place):
        user = self.parents[place]
        return isinstance(place.ctx, ast.Load) and (isinstance(user, READERS) or isinstance(user, ast.Call) and _name(user.func) in PASS_ON | {'len'})

    def _is_cancelled(self, node):
        """Whether the last thing before that is done with this, or with each one in it, is cancel(): only a task has that"""
        node = node.value if isinstance(node, ast.Starred) else node
        before = [other for other in ast.walk(self._around(node)) if isinstance(other, (ast.Name, ast.Attribute)) and
                  ast.unparse(other) == ast.unparse(node) and (other.lineno, other.col_offset) < (node.lineno, node.col_offset) and
                  not isinstance(self.parents[other], ast.If)]
        if not before:
            return False
        last = max(before, key=lambda other: (other.lineno, other.col_offset))
        user = self.parents[last]
        one = ast.unparse(user.target if isinstance(user, ast.For) else last)
        return any(isinstance(other, ast.Attribute) and ast.unparse(other) == one + '.cancel' for other in ast.walk(user))

    def _is_in_group(self, start):
        """Whether it is group.create_task(), in the block of `async with TaskGroup() as group`, which waits for its tasks."""
        node, group = start, _name(getattr(start.func, 'value', None))
        while node in self.parents and group:
            node = self.parents[node]
            if isinstance(node, ast.AsyncWith) and any(_name(getattr(item.context_expr, 'func', None)) == 'TaskGroup' and
                                                       _name(item.optional_vars) == group for item in node.items):
                return True
        return False

    def _follow(self, node):
        """Where a value goes: out of the collections and calls that only pass it on -> that node, and the calls on the way"""
        calls = [node] if isinstance(node, ast.Call) else []
        while True:
            child, node = node, self.parents.get(node)
            if isinstance(node, ast.Call) and child is not node.func and _name(node.func) in PASS_ON:
                calls.append(node)
            elif not isinstance(node, COLLECTIONS) or child is getattr(node, 'test', None):
                return node, calls

    @staticmethod
    def _is_wait(node):
        return isinstance(node, ast.Await) or isinstance(node, ast.Call) and _name(node.func) in RUNNERS

    def _uses(self, node):
        """Where the names are read that get a value here: in the same function, and in the same loop if it is in one
        -> these places, and whether the value goes somewhere else too"""
        targets = self._targets(node)
        names = {target.id for target in targets if isinstance(target, ast.Name)}
        return [use for use in self._reads(node) if use.id in names], len(names) < len(targets)

    @staticmethod
    def _targets(node):
        return node.targets if isinstance(node, ast.Assign) else [node.target] if isinstance(node, (ast.AnnAssign, ast.NamedExpr)) else []

    def _reads(self, node):
        """All names that are read in the same function, and in the same loop if this node is in one"""
        function, loop = self._around(node), self._around(node, *LOOPS)
        return [use for use in ast.walk(loop if isinstance(loop, LOOPS) else function) if isinstance(use, ast.Name) and
                isinstance(use.ctx, ast.Load) and self._around(use) is function]

    def _each(self, use):
        """Where the tasks of a list are read one by one, if this is a loop over all of them without a choice or an early end
        and nothing changes the list"""
        places = [place for place in ast.walk(self._around(use)) if isinstance(place, ast.Name) and place.id == use.id]
        if sum(not self._is_only_read(place) for place in places) > 1:  # the one is where the list gets its name
            return []
        user = self.parents[use]
        loop = self.parents[user] if isinstance(user, ast.comprehension) else user
        if isinstance(loop, ast.ListComp) and len(loop.generators) == 1 and not user.ifs:
            inside = list(ast.walk(loop.elt))
        elif isinstance(loop, ast.For):
            inside = [node for line in loop.body for node in ast.walk(line)]
        else:
            return []
        return [] if any(isinstance(node, CHOICES) for node in inside) else \
            [node for node in inside if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) and node.id == _name(user.target)]

    def _is_used(self, node):
        """Whether the value of this node can be seen: of several names that get it each has to be read, else the error in one is lost"""
        user = self.parents.get(node)
        read = {use.id for use in self._reads(user)}
        return not isinstance(user, (ast.Expr, ast.Assign, ast.AnnAssign)) or \
            any(all(name.id in read for name in ast.walk(target) if isinstance(name, ast.Name) and isinstance(name.ctx, ast.Store))
                for target in self._targets(user))

    def _is_cleanup(self, node):
        """Whether this runs after an error too: in a block of `finally` or `except`"""
        while node in self.parents and not isinstance(node, FUNCTIONS):
            child, node = node, self.parents[node]
            if isinstance(node, ast.ExceptHandler) or isinstance(node, ast.Try) and child in node.finalbody:
                return True
        return False

    def _around(self, node, *kinds):
        """The nearest node of these kinds around this one, or else its function"""
        while node in self.parents and not isinstance(node, (*kinds, *FUNCTIONS)):
            node = self.parents[node]
        return node


SOURCES = [_Source(path.read_text(encoding='utf-8'), path.relative_to(ROOT).as_posix())
           for path in [ROOT / 'server.py', *sorted((ROOT / 'app').rglob('*.py'))]]


class TestEveryTask:
    def test_no_task_is_dropped(self):
        dropped = {place: lines for source in SOURCES for place, lines in source.dropped().items()}
        handed_on = {place: count for place, (count, _) in HANDED_ON.items()}
        assert {place: lines for place, lines in dropped.items() if len(lines) > handed_on.get(place, 0)} == {}, \
            'Each of these lines starts a task that may be left before it ends because nobody waits for it, or whose error may never be ' \
            'seen. Start it with run_in_background: it is held then, its error is logged, and gather, as_completed or wait may take it, ' \
            'directly or from a list in the same function. Also accepted: to await the task; asyncio.wait without a time limit; gather with ' \
            'return_exceptions=True if every name that gets its result is read. A plain gather hides each error after the first. ' \
            'This test only reads the code, and what it does not understand counts as dropped: see the top of this file.'
        assert {place for place, count in handed_on.items() if len(dropped.get(place, ())) < count} == set(), 'This is no exception any more'

    def test_the_tasks_are_found(self):
        assert sum(len(list(source.starts())) for source in SOURCES) >= 16
        assert sum(_name(node.func) == 'run_in_background' for source in SOURCES for node in ast.walk(source.tree)
                   if isinstance(node, ast.Call)) >= 28

    @pytest.mark.parametrize('waits, text', [
        (False, 'asyncio.create_task(work())'),
        (False, 'task = asyncio.create_task(work())'),
        (False, 'self.task = asyncio.create_task(work())'),
        (False, 'task = asyncio.create_task(work()); return task'),
        (False, 'task = asyncio.create_task(work()); self.tasks.add(task)'),
        (False, 'await log(asyncio.create_task(work()))'),
        (False, 'asyncio.gather(work(), work())'),
        (False, 'loop.call_soon(loop.create_task, work())'),
        (False, 'from asyncio import create_task as start; start(work())'),
        (False, 'asyncio.Task(work())'),
        (False, 'task: asyncio.Task = asyncio.Task(work())'),
        (False, 'from asyncio import Task as Work; Work(work())'),
        (False, 'Work = asyncio.Task; Work(work())'),
        (False, 'loop.call_soon(asyncio.Task, work())'),
        (False, 'loop.run_in_executor(None, work)'),
        (False, 'await asyncio.wait({asyncio.create_task(work())}, timeout=5)'),
        (False, 'task = asyncio.create_task(work()); await asyncio.wait([task], timeout=5)'),
        (False, 'await asyncio.wait({asyncio.create_task(work(x)) for x in all}, return_when=asyncio.FIRST_COMPLETED)'),
        (False, 'task = asyncio.create_task(work()); await asyncio.wait([task], return_when=when)'),
        (False, 'task = asyncio.create_task(work()); await asyncio.wait([task], **options)'),
        (False, 'await asyncio.wait_for(asyncio.wait({asyncio.create_task(work())}), 5)'),
        (False, 'task = asyncio.create_task(work()); await asyncio.wait_for(asyncio.wait([task]), timeout=5)'),
        (False, 'waiter = asyncio.wait({asyncio.create_task(work())}); await asyncio.wait_for(waiter, 5)'),
        (False, 'return await asyncio.wait_for(asyncio.gather(asyncio.wait({asyncio.create_task(work())}), return_exceptions=True), 5)'),
        (False, 'loop.run_until_complete(asyncio.wait_for(asyncio.wait({loop.create_task(work())}), 5))'),
        (False, 'async with asyncio.timeout(5): await asyncio.wait({asyncio.create_task(work())})'),
        (False, 'task = asyncio.create_task(work())\n    async with asyncio.timeout_at(end): await asyncio.wait({task})'),
        (False, 'limit = asyncio.timeout(5)\n    async with limit: await asyncio.wait({asyncio.create_task(work())})'),
        (False, 'waiter = asyncio.wait({asyncio.create_task(work())})\n    async with asyncio.timeout(5): await waiter'),
        (False, 'async with asyncio.TaskGroup() as group: await asyncio.wait({asyncio.create_task(work())})'),
        (False, 'task = asyncio.create_task(work()); await asyncio.wait_for(asyncio.wait([task]), 5); task.cancel()'),
        (False, 'waiter = asyncio.create_task(asyncio.wait({asyncio.create_task(work())})); await waiter; waiter.cancel()'),
        (False, 'await asyncio.gather(work(), work())'),
        (False, 'await asyncio.wait_for(asyncio.gather(work(), work()), 5)'),
        (False, 'await asyncio.gather(work(), work(), return_exceptions=True)'),
        (False, 'task = asyncio.create_task(work()); _ = await asyncio.gather(task, return_exceptions=True)'),
        (False, 'errors = await asyncio.gather(work(), work(), return_exceptions=True)'),
        (False, 'task = asyncio.gather(work(), work(), return_exceptions=True); await task'),
        (False, 'loop.run_until_complete(asyncio.gather(work(), return_exceptions=True))'),
        (False, 'await asyncio.shield(work())'),
        (False, 'task = asyncio.create_task(work()); await asyncio.wait_for(asyncio.shield(task), 5)'),
        (False, 'for one in asyncio.as_completed([work(), work()], timeout=5): await one'),
        (False, 'for x in all: task = asyncio.create_task(work(x))\n    await task'),
        (False, 'task = asyncio.create_task(work())\n    async def later(): await task'),
        (False, 'group = asyncio.TaskGroup(); group.create_task(work())'),
        (False, 'async with asyncio.TaskGroup() as group: loop.create_task(work())'),
        (False, 'a, b = await asyncio.gather(work(), work(), return_exceptions=True)'),
        (False, 'a, b = await asyncio.gather(work(), work(), return_exceptions=True); log(a)'),
        (False, 'first, *others = await asyncio.gather(*works, return_exceptions=True); log(first)'),
        (False, 'self.a, b = await asyncio.gather(work(), work(), return_exceptions=True)'),
        (False, 'waiter = asyncio.gather(work(), work(), return_exceptions=True); a, b = await waiter'),
        (False, "await asyncio.gather(run_in_background(work(), 'The work'), work())"),
        (False, "await asyncio.gather(*[run_in_background(work(), 'The work')], *works)"),
        (False, "tasks = [run_in_background(work(), 'The work')]; tasks.append(work()); await asyncio.gather(*tasks)"),
        (False, "tasks = [run_in_background(work(), 'The work')]; tasks += [work()]; await asyncio.gather(*tasks)"),
        (False, "tasks = [run_in_background(work(), 'The work')]; tasks[0] = work(); await asyncio.gather(*tasks)"),
        (False, "tasks = [run_in_background(work(), 'The work')]; self.fill(tasks); await asyncio.gather(*tasks)"),
        (False, "tasks = [run_in_background(work(), 'The work')]; add = tasks.append; add(work()); await asyncio.gather(*tasks)"),
        (False, "tasks = [run_in_background(work(), 'The work')]; more = tasks; more.append(work()); await asyncio.gather(*tasks)"),
        (False, "self.tasks = tasks = [run_in_background(work(), 'The work')]; self.tasks.append(work()); await asyncio.gather(*tasks)"),
        (False, "*tasks, last = work(), run_in_background(work(), 'The work'); await asyncio.gather(*tasks)"),
        (False, "global tasks; tasks = [run_in_background(work(), 'The work')]; await other(); await asyncio.gather(*tasks)"),
        (False, 'for one in asyncio.as_completed(fs=[work(), work()]): await one'),
        (False, "a, b = run_in_background(work(), 'The work'), work(); await asyncio.gather(a, b)"),
        (False, 'tasks, done = [], []\n    for x in all: tasks.append(work(x)); done.append(x)\n    await asyncio.gather(*tasks)'),
        (False, 'tasks, done = [], []\n    for x in all: tasks.append(work(x))\n    for one in asyncio.as_completed(tasks): await one'),
        (False, "tasks, more = [run_in_background(work(), 'The work')], []; self.fill(tasks); await asyncio.gather(*tasks)"),
        (False, "tasks, more = [run_in_background(work(), 'The work')], []; tasks[:] = [work()]; await asyncio.gather(*tasks)"),
        (False, 'tasks = set()\n    for x in all: tasks.add(work(x))\n    await asyncio.gather(*tasks)'),
        (False, 'tasks = list(works); await asyncio.gather(*tasks)'),
        (False, "loop = loop or run_in_background(work(), 'The work'); await asyncio.gather(loop)"),
        (False, "if self: loop = run_in_background(work(), 'The work')\n    await asyncio.gather(loop)"),
        (False, 'await asyncio.gather(self.task, return_exceptions=True)'),
        (False, 'self.task.cancel(); await asyncio.gather(self.task, work(), return_exceptions=True)'),
        (False, 'self.task.cancel(); self.task = work(); await asyncio.gather(self.task, return_exceptions=True)'),
        (False, 'for task in tasks: log(task)\n    await asyncio.gather(*tasks, return_exceptions=True)'),
        (False, 'task = asyncio.create_task(work()); task.cancel(); await asyncio.gather(task, return_exceptions=True)'),
        (False, 'task = asyncio.create_task(work())\n    try: await other()\n    finally: task.cancel(); await asyncio.gather(task, return_exceptions=True)'),
        (False, 'task = asyncio.create_task(work()); await asyncio.wait([task]); task.cancel(); await asyncio.gather(task, return_exceptions=True)'),
        (False, 'tasks = [asyncio.create_task(work(x)) for x in all]\n    for task in tasks: log(task)'),
        (False, 'tasks = [asyncio.create_task(work(x)) for x in all]\n    for task in tasks: task.cancel()'),
        (False, 'tasks = [asyncio.create_task(work(x)) for x in all]\n    for task in tasks: await asyncio.wait([task], timeout=5)'),
        (False, 'tasks = [asyncio.create_task(work(x)) for x in all]\n    for task in tasks:\n        await task; break'),
        (False, 'tasks = [asyncio.create_task(work(x)) for x in all]\n    for task in tasks:\n        if task.done(): await task'),
        (False, 'tasks = [asyncio.create_task(work(x)) for x in all]\n    for task in tasks[1:]: await task'),
        (False, 'tasks = [asyncio.create_task(work(x)) for x in all]; return [await task for task in tasks if task.done()]'),
        (False, 'tasks = [asyncio.create_task(work(x)) for x in all]; return [await task for x in all for task in tasks]'),
        (False, 'tasks = []\n    for x in all: tasks.append(asyncio.create_task(work(x)))\n    await asyncio.wait(tasks)'),
        (False, 'tasks = [asyncio.create_task(work(x)) for x in all]; tasks = tasks[1:]\n    for task in tasks: await task'),
        (False, 'tasks = [asyncio.create_task(work(x)) for x in all]; tasks.pop()\n    for task in tasks: await task'),
        (False, 'tasks = [asyncio.create_task(work(x)) for x in all]\n    for tasks in all: log(1)\n    for task in tasks: await task'),
        (False, 'await (self if asyncio.create_task(work()) else work())'),
        (True, 'await asyncio.create_task(work())'),
        (True, 'await asyncio.Task(work())'),
        (True, 'self.task: asyncio.Task = None'),
        (True, 'return isinstance(self.task, asyncio.Task)'),
        (True, 'await loop.run_in_executor(None, work)'),
        (True, 'await asyncio.wait({asyncio.ensure_future(work())})'),
        (True, 'task = asyncio.create_task(work()); await asyncio.wait([task])'),
        (True, 'task = asyncio.create_task(work()); await asyncio.wait([task], timeout=5); task.cancel()'),
        (True, 'task = asyncio.create_task(work())\n    try: await asyncio.wait_for(asyncio.wait([task]), 5)\n    finally: task.cancel()'),
        (True, 'task = asyncio.create_task(work())\n    try: await asyncio.wait_for(asyncio.wait([task]), 5)\n    except TimeoutError: task.cancel()'),
        (True, 'await asyncio.wait([asyncio.create_task(work())], timeout=None, return_when=asyncio.ALL_COMPLETED)'),
        (True, 'waiter = asyncio.wait({asyncio.create_task(work())}); await waiter'),
        (True, 'task = asyncio.create_task(work()); await asyncio.wait_for(task, 5)'),
        (True, 'await asyncio.wait({asyncio.ensure_future(asyncio.wait_for(asyncio.create_task(work()), 5))})'),
        (True, 'async with asyncio.timeout(5): await asyncio.create_task(work())'),
        (True, 'return await asyncio.wait_for(asyncio.gather(work(), work(), return_exceptions=True), 5)'),
        (True, 'for error in await asyncio.gather(work(), work(), return_exceptions=True): log(error)'),
        (True, 'self.errors = await asyncio.gather(work(), work(), return_exceptions=True)'),
        (True, 'self.task = task = asyncio.create_task(work()); return await asyncio.shield(task)'),
        (True, "await asyncio.shield(run_in_background(work(), 'The work'))"),
        (True, 'for x in all: task = asyncio.create_task(work(x)); await task'),
        (True, 'tasks = {asyncio.create_task(work(x)): x for x in all}; await asyncio.wait(tasks)'),
        (True, 'async with asyncio.TaskGroup() as group: group.create_task(work())'),
        (True, 'errors = loop.run_until_complete(asyncio.gather(work(), return_exceptions=True)); log(errors)'),
        (True, 'loop.run_until_complete(loop.create_task(work()))'),
        (True, 'a, b = await asyncio.gather(work(), work(), return_exceptions=True); log(a, b)'),
        (True, 'self.a, self.b = await asyncio.gather(work(), work(), return_exceptions=True)'),
        (True, "await asyncio.gather(run_in_background(work(), 'The work'), run_in_background(work(), 'More work'))"),
        (True, "await asyncio.gather(*(run_in_background(work(x), 'The work') for x in all))"),
        (True, "tasks = [run_in_background(work(x), 'The work') for x in all]; log(len(tasks)); await asyncio.gather(*tasks)"),
        (True, "tasks = []\n    for x in all: tasks.append(run_in_background(work(x), 'The work'))\n    if tasks: await asyncio.gather(*tasks)"),
        (True, "tasks, done = [], []\n    for x in all: tasks.append(run_in_background(work(x), 'The work'))\n    await asyncio.gather(*tasks)"),
        (True, "tasks = set()\n    for x in all: tasks.add(run_in_background(work(x), 'The work'))\n    await asyncio.gather(*tasks)"),
        (True, "tasks = [run_in_background(work(x), 'The work') for x in all]\n    if not tasks: return []\n    return await asyncio.gather(*tasks)"),
        (True, "tasks = []\n    for x in all: tasks = [*tasks, run_in_background(work(x), 'The work')]\n    await asyncio.gather(*tasks)"),
        (True, "task = run_in_background(work(), 'The work'); log(task); await asyncio.gather(task, run_in_background(work(), 'More work'))"),
        (True, "a, b = run_in_background(work(), 'The work'), run_in_background(work(), 'More work'); log(a); await asyncio.gather(a, b)"),
        (True, "for one in asyncio.as_completed([run_in_background(work(x), 'The work') for x in all], timeout=5): await one"),
        (True, "task = run_in_background(work(), 'The work'); task.cancel(); await asyncio.gather(task, return_exceptions=True)"),
        (True, 'self.task.cancel(); await asyncio.gather(self.task, return_exceptions=True)'),
        (True, 'for task in tasks: task.cancel()\n    if tasks: await asyncio.gather(*tasks, return_exceptions=True)'),
        (True, 'task = asyncio.create_task(work())\n    try: await task\n    finally: task.cancel(); await asyncio.gather(task, return_exceptions=True)'),
        (True, 'tasks = [asyncio.create_task(work(x)) for x in all]\n    for task in tasks: await task'),
        (True, 'tasks = [asyncio.create_task(work(x)) for x in all]; return [await task for task in tasks]'),
        (True, 'tasks = [asyncio.create_task(work(x)) for x in all]; await asyncio.wait(tasks, timeout=5)\n    for task in tasks: task.cancel()'),
        (True, 'await (asyncio.create_task(work()) if self else asyncio.create_task(other()))'),
    ])
    def test_what_counts_as_waiting(self, waits, text):
        assert bool(_Source('async def function(self, loop):\n    %s\n' % text).dropped()) != waits


async def _wait_for_nothing(lost):
    try:
        await asyncio.get_running_loop().create_future()  # nothing but this task refers to it
    except GeneratorExit:
        lost.append(True)
        raise


async def _fail(error):
    raise error


class TestRunInBackground:
    async def test_a_task_that_waits_is_held_until_it_ends(self):
        lost, held = [], len(background_task._running)
        run_in_background(_wait_for_nothing(lost), 'The test')
        await asyncio.sleep(0)
        gc.collect()
        assert not lost
        [task] = [task for task in asyncio.all_tasks() if task.get_coro().__name__ == '_wait_for_nothing']
        task.cancel()
        await asyncio.wait({task})
        await asyncio.sleep(0)
        assert len(background_task._running) == held

    async def test_an_error_is_logged_once(self, caplog):
        error, problems = OSError('[/tmp] mock error'), []
        asyncio.get_running_loop().set_exception_handler(lambda _, context: problems.append(context))
        await asyncio.wait({run_in_background(_fail(error), 'The test')})
        await asyncio.sleep(0)
        gc.collect()
        [record] = [record for record in caplog.records if record.levelno >= logging.WARNING]
        assert record.getMessage() == 'The test failed: OSError: [/tmp] mock error'
        assert record.exc_info[1] is error
        assert problems == []

    @pytest.mark.parametrize('end, logged', [(SystemExit(1), ['The test failed: SystemExit: 1']), (KeyboardInterrupt(), [])],
                             ids=['exit', 'signal'])
    def test_what_ends_the_server_still_ends_it(self, event_loop, caplog, end, logged):
        async def start():
            await asyncio.wait({run_in_background(_fail(end), 'The test')})

        with pytest.raises(type(end)):
            event_loop.run_until_complete(start())
        event_loop.run_until_complete(asyncio.sleep(0))
        assert [record.getMessage() for record in caplog.records if record.levelno >= logging.WARNING] == logged

    async def test_a_task_that_ends_or_is_stopped_is_no_error(self, caplog):
        tasks = [run_in_background(asyncio.sleep(0), 'The test'), run_in_background(asyncio.sleep(1000), 'The test')]
        await asyncio.sleep(0)
        tasks[1].cancel()
        await asyncio.wait(tasks)
        await asyncio.sleep(0)
        assert [record for record in caplog.records if record.levelno >= logging.WARNING] == []
