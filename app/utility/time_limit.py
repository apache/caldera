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
import asyncio


class TimeLimitExceeded(TimeoutError):
    """The function did not end in time. `task` is still running when it also ignored being cancelled."""

    def __init__(self, message, task):
        """Take the message for the log and the user, and the asyncio task that ran the function."""
        super().__init__(message)
        self.task = task


async def run_with_limit(function, limit: float, grace: float):
    """Run the coroutine function in a task of its own and return its result.

    asyncio.timeout() waits for ever for code that ignores being cancelled; this does not. An exit() or a
    cancellation inside the function becomes a normal error, so it can neither end the server nor the caller.
    """
    async def guarded():
        """Run the function and return its result. An exit() in it becomes a RuntimeError."""
        try:
            return await function()
        except SystemExit as e:
            raise RuntimeError('it called exit(%s)' % e.code)

    task = asyncio.create_task(guarded())
    await asyncio.wait({task}, timeout=limit)
    if not task.done():
        task.cancel()
        await asyncio.wait({task}, timeout=grace)
        raise TimeLimitExceeded('it did not end within %s seconds' % limit, task)
    if task.cancelled():
        raise RuntimeError('it was cancelled')
    return task.result()
