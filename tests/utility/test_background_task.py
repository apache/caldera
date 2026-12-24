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

The event loop itself refers to its tasks only weakly. So whoever starts one waits for it, or starts it with
run_in_background. The places are found in the code of core.

The code is read, not run, so this is not seen: a wait that comes before the start; a wait or a cancel() that is skipped
because of an error or a condition; a wait that ends because its own function is cancelled, for example by a time limit where
that is called; a name that gets a second task while the first one runs; an error that the waiting function catches and drops,
or does not ask for after asyncio.wait, which raises none; a function that starts tasks and is looked up by its name as a text;
a coroutine that nobody starts; threads; and the tasks that a library starts for us. What is not understood counts as dropped.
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
COLLECTIONS = (ast.List, ast.Set, ast.Tuple, ast.Dict, ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp, ast.Starred)
FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)
TYPE_CHECKS = {'isinstance', 'issubclass', 'cast'}
LOOPS = (ast.For, ast.AsyncFor, ast.While)
AT_THE_END = 'the server ends then, and run_tasks in server.py stops every task that is left'
HANDED_ON = {  # tasks that somebody else holds: where they are started -> how many, and who that is
    'app/utility/background_task.py run_in_background': (1, 'nobody; this is the function that holds them'),
    'app/service/data_svc.py _load_abilities': (1, '_finish_tasks, which gets the list of the tasks and logs an error in one'),
    'app/service/app_svc.py _destroy_plugins': (1, AT_THE_END),
    'app/service/contact_svc.py deregister_contacts': (1, AT_THE_END),
    'app/contacts/contact_tcp.py handle_sessions': (1, '_handle_session, which logs its own errors; it is cancelled with the round it belongs to'),
    'app/contacts/contact_tcp.py stop': (1, 'run_in_background, which started them and logs an error in one'),
    'server.py run_tasks': (1, 'nobody; they are cancelled already, and the process ends'),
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
        if self._is_in_group(start):
            return True
        end, calls = self._follow(start)
        uses, is_kept = self._uses(end)
        ways = [(end, calls), *((end, calls + more) for end, more in map(self._follow, uses))]
        losses = [self._losses(end, calls) for end, calls in ways if self._is_wait(end)]
        cancels = [node for node in uses if isinstance(self.parents[node], ast.Attribute) and self.parents[node].attr == 'cancel']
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
            elif not isinstance(node, COLLECTIONS):
                return node, calls

    @staticmethod
    def _is_wait(node):
        return isinstance(node, ast.Await) or isinstance(node, ast.Call) and _name(node.func) in RUNNERS

    def _uses(self, node):
        """Where the names are read that get a value here: in the same function, and in the same loop if it is in one
        -> these places, and whether the value goes somewhere else too"""
        targets = node.targets if isinstance(node, ast.Assign) else [node.target] if isinstance(node, (ast.AnnAssign, ast.NamedExpr)) else []
        names = {target.id for target in targets if isinstance(target, ast.Name)}
        function, loop = self._around(node), self._around(node, *LOOPS)
        return [use for use in ast.walk(loop if isinstance(loop, LOOPS) else function) if isinstance(use, ast.Name) and
                isinstance(use.ctx, ast.Load) and use.id in names and self._around(use) is function], len(names) < len(targets)

    def _is_used(self, node):
        """Whether anybody can look at the value of this node"""
        user = self.parents.get(node)
        uses, is_kept = self._uses(user)
        return bool(uses) or is_kept or not isinstance(user, (ast.Expr, ast.Assign, ast.AnnAssign))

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
            'Nobody waits for one of these tasks until it ends, or nobody sees its error: start it with run_in_background'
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
