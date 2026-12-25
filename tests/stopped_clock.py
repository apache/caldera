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

"""For tests whose result must not depend on how long they take. Shows stored objects in a way that can be compared before and after
something, however long that takes."""

import contextlib
import copy
import sys
from datetime import datetime, timedelta, timezone
from unittest import mock

from app.objects import c_agent
from app.objects.c_agent import Agent
from app.objects.c_operation import Operation

TOO_LONG = 60  # seconds: the limit for something that ends at once or never. A test waits that long only when it fails.
HALF_A_DAY = timedelta(hours=12)  # longer than any test takes, and than an agent of a test may be silent


@contextlib.contextmanager
def stopped_clock():
    """What an object shows in here is changed only by a change of the object. Two values change by themselves:
    - The full minutes that an operation has used go up. In their place it shows a number that is another one after each change of the
      two times that they are counted from, and that is below every limit.
    - An agent that has not called for some time is shown as dead. In here each agent has just called."""
    agent_status = Agent.status.fget

    def _status_after_a_call(agent):
        agent = copy.copy(agent)
        agent.last_seen = c_agent.datetime.now(timezone.utc)  # the clock that the status is read from
        return agent_status(agent)

    with mock.patch.object(Operation, 'minutes_used', property(lambda operation: -abs(hash((operation.start, operation.finish))))), \
            mock.patch.object(Agent, 'status', property(_status_after_a_call)):
        yield


@contextlib.contextmanager
def half_a_day_later():
    """The time in the app is later in here. Every module of the app that has the clock gets it."""
    class LaterTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return super().now(tz) + HALF_A_DAY

    clocks = [module for name, module in sys.modules.items() if name.startswith('app.') and getattr(module, 'datetime', None) is datetime]
    assert {Operation.__module__, Agent.__module__} <= {module.__name__ for module in clocks}
    with contextlib.ExitStack() as changes:
        for module in clocks:
            changes.enter_context(mock.patch.object(module, 'datetime', LaterTime))
        yield
