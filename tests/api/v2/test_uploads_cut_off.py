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

"""The server can end at any moment of an upload. A fresh start (--fresh) removes whatever the upload has left in data/ by then.

The routes that keep a file are found by sending one to each route."""

import builtins
import json
import os
import re
from pathlib import Path
from unittest import mock

from aiohttp import FormData

from app.service.data_svc import DATA_BACKUP_DIR, DataService

FILE = json.dumps([dict(id=name, name=name, tactic='discovery', executors=[dict(name='sh', platform='linux', command='id')]) for name in ('one', 'two')])


async def test_a_fresh_start_removes_what_is_left(api_v2_client, tmp_path, monkeypatch):
    def in_data():
        return {str(path): path.is_dir() for path in Path('data').rglob('*')}

    def watched(call):
        def watching(*args, **kwargs):
            result = call(*args, **kwargs)
            left.update(in_data())
            return result
        return watching

    routes = {(route.method, route.resource.canonical) for app in (api_v2_client.app, *api_v2_client.app._subapps)
              for route in app.router.routes() if route.resource and route.method in ('POST', 'PUT')}
    assert len(routes) >= 25
    monkeypatch.chdir(tmp_path)
    for folder in ('abilities', 'payloads'):
        (tmp_path / 'data' / folder).mkdir(parents=True)
    shipped, found, problems = in_data(), {}, []
    for method, path in sorted(routes):
        form, left = FormData(), {}
        form.add_field('file', FILE, filename='sent.yml')
        with mock.patch('builtins.open', watched(builtins.open)), mock.patch.multiple(os, replace=watched(os.replace), rename=watched(os.rename)):
            await api_v2_client.request(method, re.sub(r'{[^}]*}', 'sent', path), data=form, headers={'KEY': 'ADMIN123', 'Directory': 'payloads'})
        left = {name: is_dir for name, is_dir in left.items() if name not in shipped and not name.startswith(DATA_BACKUP_DIR)}
        for name, is_dir in sorted(left.items()):  # the server ends, and all of it is still there
            if is_dir:
                Path(name).mkdir(parents=True, exist_ok=True)
            else:
                Path(name).parent.mkdir(parents=True, exist_ok=True)
                Path(name).touch()
        await DataService.destroy()
        kept = [name for name in in_data() if name not in shipped and not name.startswith(DATA_BACKUP_DIR)]
        if kept:
            problems.append((method, path, kept))
        if left:
            found[method, path] = left
    assert problems == []
    assert len(found) >= 3 and len([left for left in found.values() if any('/.' in name for name in left)]) >= 2, found
