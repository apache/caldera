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
import logging

from functools import partial
from typing import Coroutine

_running = set()  # the event loop itself refers to its tasks only weakly


def run_in_background(work: Coroutine, what: str) -> asyncio.Task:
    """Start the coroutine as a task of the current event loop. Use it for every task that nobody waits for.

    Python may remove a task that is still waiting if nothing refers to it. This one is held until it ends. An error in
    it is logged with `what`, the words that name the work at the start of the line, for example 'The tcp contact'.
    """
    task = asyncio.get_event_loop().create_task(work)
    _running.add(task)
    task.add_done_callback(partial(_end, what))
    return task


def _end(what, task):
    """Forget a background task that has ended, and log its error if it had one. what names the work at the start of the line."""
    _running.discard(task)
    error = None if task.cancelled() else task.exception()
    if error is not None and not isinstance(error, KeyboardInterrupt):  # that one stops the server, as it should
        logging.error('%s failed: %s: %s', what, type(error).__name__, error, exc_info=error)
