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

import pytest

from app.utility.time_limit import TimeLimitExceeded, run_with_limit


async def ignore_being_cancelled(release):
    while not release.is_set():
        try:
            await asyncio.sleep(0.01)
        except asyncio.CancelledError:
            pass


class TestRunWithLimit:
    async def test_returns_the_result(self):
        assert await run_with_limit(lambda: asyncio.sleep(0, 'result'), 1, 1) == 'result'

    @pytest.mark.parametrize('error, expected, text', [
        (ValueError('no'), ValueError, 'no'),
        (SystemExit(3), RuntimeError, 'exit'),
        (asyncio.CancelledError(), RuntimeError, 'cancelled'),
    ])
    async def test_every_way_to_end_early_is_a_normal_error(self, error, expected, text):
        async def fail():
            raise error
        with pytest.raises(expected, match=text):
            await run_with_limit(fail, 1, 1)

    async def test_function_that_hangs_is_cancelled(self):
        with pytest.raises(TimeLimitExceeded) as e:
            await run_with_limit(asyncio.Event().wait, 0.01, 1)
        assert e.value.task.done()

    async def test_function_that_ignores_the_cancel_does_not_hold_the_caller(self):
        release = asyncio.Event()
        with pytest.raises(TimeLimitExceeded) as e:
            await run_with_limit(lambda: ignore_being_cancelled(release), 0.01, 0.01)
        assert not e.value.task.done()
        release.set()
        await e.value.task
