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
STARTERS = {'create_task', 'ensure_future', 'run_coroutine_threadsafe', 'gather', 'shield'}
RUNNERS = {'run_until_complete', '_run_until_done'}  # they wait for the task without the word await
PASS_ON = STARTERS | {'wait', 'wait_for'}  # what waits for their result waits for the task too
COLLECTIONS = (ast.List, ast.Set, ast.Tuple, ast.Dict, ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp, ast.Starred)
HANDED_ON = {  # tasks that somebody else waits for: where they are started -> who waits
    'app/utility/background_task.py run_in_background': 'nobody; this is the function that holds them',
    'app/service/data_svc.py _load_abilities': '_finish_tasks, which gets the list of the tasks and logs an error in one',
}


def _name(node):
    return node.attr if isinstance(node, ast.Attribute) else node.id if isinstance(node, ast.Name) else None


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
                yield call if isinstance(call, ast.Call) and call.func is node else node
            elif isinstance(node, ast.ImportFrom) and node.module == 'asyncio':
                yield from (alias for alias in node.names if alias.name in STARTERS and alias.asname)

    def dropped(self):
        """The places that start a task and do not wait for it, with their lines."""
        places = {}
        for start in self.starts():
            if not isinstance(start, ast.Call) or not self._is_waited_for(start):
                places.setdefault('%s %s' % (self.path, getattr(self._function(start), 'name', '')), []).append(start.lineno)
        return places

    def _is_waited_for(self, start):
        end = self._follow(start)
        if isinstance(end, ast.Await):
            return True
        targets = end.targets if isinstance(end, ast.Assign) else [end.target] if isinstance(end, (ast.AnnAssign, ast.NamedExpr)) else []
        names = {target.id for target in targets if isinstance(target, ast.Name)}
        return any(isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) and node.id in names and
                   isinstance(self._follow(node), ast.Await) for node in ast.walk(self._function(start)))

    def _follow(self, node):
        """Where a value goes: out of the collections and calls that only pass it on. A call that runs it counts as await."""
        while True:
            child, node = node, self.parents.get(node)
            if isinstance(node, ast.Call) and child is not node.func and _name(node.func) in RUNNERS:
                return ast.Await(value=child)
            if not isinstance(node, COLLECTIONS) and not (isinstance(node, ast.Call) and _name(node.func) in PASS_ON):
                return node

    def _function(self, node):
        while node in self.parents and not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            node = self.parents[node]
        return node


SOURCES = [_Source(path.read_text(encoding='utf-8'), path.relative_to(ROOT).as_posix())
           for path in [ROOT / 'server.py', *sorted((ROOT / 'app').rglob('*.py'))]]


class TestEveryTask:
    def test_no_task_is_dropped(self):
        dropped = {place: lines for source in SOURCES for place, lines in source.dropped().items()}
        assert {place: lines for place, lines in dropped.items() if place not in HANDED_ON} == {}, \
            'Nobody waits for these tasks: start them with run_in_background'
        assert HANDED_ON.keys() - dropped.keys() == set(), 'This is no exception any more'

    def test_the_tasks_are_found(self):
        assert sum(len(list(source.starts())) for source in SOURCES) >= 14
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
        (True, 'await asyncio.create_task(work())'),
        (True, 'await asyncio.wait({asyncio.ensure_future(work())}, timeout=5)'),
        (True, 'task = asyncio.create_task(work()); await asyncio.wait([task])'),
        (True, 'self.task = task = asyncio.create_task(work()); return await asyncio.shield(task)'),
        (True, 'tasks = {asyncio.create_task(work(x)): x for x in all}; await asyncio.wait(tasks)'),
        (True, 'loop.run_until_complete(asyncio.gather(work()))'),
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
