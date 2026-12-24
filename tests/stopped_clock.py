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

"""Shows stored objects in a way that can be compared before and after something, however long that takes."""

import contextlib
from unittest import mock

from app.objects.c_operation import Operation


@contextlib.contextmanager
def stopped_clock():
    """What an operation shows in here is changed only by a change of the operation. The full minutes that it has used go up by
    themselves. In their place it shows a number that is another one after each change of the two times that they are counted from,
    and that is below every limit."""
    with mock.patch.object(Operation, 'minutes_used', property(lambda operation: -abs(hash((operation.start, operation.finish))))):
        yield
