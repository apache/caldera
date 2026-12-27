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

"""Values with many levels of lists and objects, for the tests of what a request, an agent or a file can bring."""

import json
from typing import Any, Iterator

from app.utility.base_object import BaseObject
from app.utility.depth_limit import MAX_DEPTH

HERE = 'the place for the value'
DEPTHS = (2 * MAX_DEPTH, 400, 2000, 200000)  # the last ones cannot be read by Python's own reader of JSON


def nested(depth: int, kind: str = 'list', inside: str = '1') -> str:
    """The JSON text of this many lists or objects, one inside the other."""
    start, end = ('[', ']') if kind == 'list' else ('{"a":', '}')
    return start * depth + inside + end * depth


def text_with(body: Any, depth: int, kind: str = 'list', inside: str = '1') -> str:
    return json.dumps(body).replace(json.dumps(HERE), nested(depth, kind, inside))


def walk(value: Any) -> Iterator[tuple[int, Any]]:
    """Every value inside of lists, dictionaries and Caldera objects, with its level. What holds others comes once, where it is found first."""
    seen, level, number = set(), [value], 0
    while level:
        number += 1
        found = []
        for holder in level:
            for part in vars(holder).values() if isinstance(holder, BaseObject) else holder.values() if isinstance(holder, dict) else holder:
                yield number, part
                if isinstance(part, (BaseObject, dict, list, tuple, set)) and id(part) not in seen:
                    seen.add(id(part))
                    found.append(part)
        level = found


def count_levels(value: Any) -> int:
    return max(number for number, _ in walk(value))
