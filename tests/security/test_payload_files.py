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

"""A request changes only the payload that it names. All others stay as they are.

The routes that write or delete payloads are found by calling each route with the name of a payload, as a part of its path
and as an uploaded file. Whatever other name such a call uses on its way, a payload with that name is put there, and the
call is made again.
"""

import builtins
import itertools
import os
import re
from contextlib import contextmanager
from pathlib import Path
from unittest import mock
from urllib.parse import quote

import pytest
from aiohttp import FormData

NAMES = ('tool', 'my tool (1).exe', 'Übung.ps1')  # an older version could store each of them
HEADERS = {'KEY': 'ADMIN123', 'Directory': 'payloads'}


@pytest.fixture
def payloads(api_v2_client, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    folder = tmp_path / 'data' / 'payloads'
    folder.mkdir(parents=True)
    return folder


def _put(folder, names):
    """Only these payloads are in the folder."""
    for path in folder.iterdir():
        path.unlink()
    for name in names:
        (folder / name).write_text('content of ' + name)


@contextmanager
def _names_used(folder):
    """The names in the folder that are written, moved or deleted meanwhile."""
    def watched(call):
        def watching(*args, **kwargs):
            if call is not builtins_open or set('wax+') & set(str((*args, 'r')[1])):
                used.update(Path(path).name for path in args[:2] if isinstance(path, (str, Path)) and Path(path).parent.resolve() == folder)
            return call(*args, **kwargs)
        return watching

    used, builtins_open = set(), builtins.open
    with mock.patch('builtins.open', watched(builtins_open)), mock.patch.multiple(
            os, **{name: watched(getattr(os, name)) for name in ('rename', 'replace', 'remove', 'unlink', 'link')}):
        yield used


async def _call(client, method, path, name):
    data = FormData()
    data.add_field('file', b'new content', filename=name)
    return await client.request(method, re.sub(r'{[^}]*}', quote(name, safe=''), path), data=data, headers=HEADERS, allow_redirects=False)


async def test_other_payloads_stay_as_they_are(api_v2_client, payloads):
    routes = {(route.method, route.resource.canonical) for app in (api_v2_client.app, *api_v2_client.app._subapps)
              for route in app.router.routes() if route.resource and route.method not in ('GET', 'HEAD', 'OPTIONS')}
    assert len(routes) >= 45
    found, problems = set(), []
    for method, path in sorted(routes):
        for name, is_there in itertools.product(NAMES, (True, False)):
            others = set()
            for _ in range(3):
                _put(payloads, others | {name} if is_there else others)
                with _names_used(payloads) as used:
                    response = await _call(api_v2_client, 'POST' if method == '*' else method, path, name)
                changed = [other for other in others
                           if not (payloads / other).is_file() or (payloads / other).read_text() != 'content of ' + other]
                if changed:
                    problems.append((method, path, response.status, name, changed))
                if not used:
                    break
                found.add((method, path))
                others |= used - {name}
            if (method, path) not in found:
                break
    assert problems == []
    assert len(found) >= 3, found
