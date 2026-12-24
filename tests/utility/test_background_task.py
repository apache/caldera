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

"""A task that is started in the background is held until it ends, and an error in it is seen."""

import asyncio
import gc
import logging

import pytest

from app.utility import background_task
from app.utility.background_task import run_in_background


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
