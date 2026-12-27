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

from typing import Any

import marshmallow as ma

MAX_DEPTH = 20  # levels; the data that core and its plugins bring needs eight at most


def is_deeper_than(value: Any, limit: int) -> bool:
    """Goes down level by level, so that the depth of the value does not matter."""
    level = [value] if isinstance(value, (dict, list)) else []
    for _ in range(limit):
        level = [part for holder in level for part in (holder.values() if isinstance(holder, dict) else holder) if isinstance(part, (dict, list))]
    return bool(level)


def check_depth(value: Any) -> None:
    """The check of a dictionary or list that nothing else describes and that the server keeps. The state is saved in one piece, and
    Python can save only so many levels of lists and objects."""
    if is_deeper_than(value, MAX_DEPTH):
        raise ma.ValidationError('A value can have %d levels of lists and objects, this one has more.' % MAX_DEPTH)
