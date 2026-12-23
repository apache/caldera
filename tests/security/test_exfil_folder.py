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

"""A file that the server lists for download can be downloaded, however the setting writes its folder, and no other file can.

The routes that hand out such a file are found by asking each of them. The files to ask for are all that the test has put
on the disk, each folder joined with each name, so also names that are not there.
"""

import os
from base64 import b64encode
from pathlib import Path

import pytest

from app.utility.base_world import BaseWorld

FILES = ('exfil/agent/both.txt', 'exfil/agent/operation/both.txt', 'exfil/agent/operation/deep.txt',
         'outside.txt', 'exfil2/both.txt', 'other/exfil', 'other/deep/outside.txt')
LINKS = {'exfil/agent/inside': 'exfil/agent/operation/deep.txt', 'exfil/agent/operation/leads-out': 'outside.txt', 'exfil/folder': 'other',
         'link': 'exfil', 'links/up': 'other/deep'}
SPELLINGS = {  # of the folder exfil/, in the folder {0}
    'plain': '{0}/exfil', 'slash': '{0}/exfil/', 'slashes': '{0}//exfil//', 'dot': '{0}/./exfil/.', 'dots': '{0}/exfil2/../exfil',
    'dots at the end': '{0}/exfil/agent/..', 'link': '{0}/link', 'link with slash': '{0}/link/', 'dots after a link': '{0}/links/up/../../exfil',
    'relative': 'exfil', 'relative with slash': './exfil/', 'relative with dots': '../{1}/exfil',
}


@pytest.fixture
async def folder(api_v2_client, api_cookies, tmp_path, monkeypatch):
    for name in FILES:
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text('content of ' + name)
    for name, target in LINKS.items():
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).symlink_to(tmp_path / target)
    monkeypatch.chdir(tmp_path)
    return tmp_path


def _use(folder, spelling, monkeypatch):
    setting = spelling.format(folder, folder.name)
    assert os.path.samefile(setting, folder / 'exfil')
    monkeypatch.setitem(BaseWorld._app_configuration['main'], 'exfil_dir', setting)
    return setting


async def _download(client, route, path):
    """What the route hands out for this path, None if it refuses."""
    response = await client.get(route, params=dict(file=b64encode(path.encode()).decode()), allow_redirects=False)
    return await response.text() if response.status == 200 else None


async def _routes(client, folder):
    """The routes that hand out a file of the folder."""
    path = str(folder / 'exfil' / 'agent' / 'both.txt')
    paths = {route.resource.canonical for app in (client.app, *client.app._subapps) for route in app.router.routes()
             if route.method in ('GET', '*') and route.resource}
    assert len(paths) >= 50
    return [route for route in sorted(paths) if '{' not in route and await _download(client, route, path) == Path(path).read_text()]


@pytest.mark.parametrize('spelling', SPELLINGS.values(), ids=SPELLINGS)
async def test_listed_files_can_be_downloaded(api_v2_client, folder, spelling, monkeypatch):
    _use(folder, SPELLINGS['plain'], monkeypatch)
    routes = await _routes(api_v2_client, folder)
    assert routes
    setting = _use(folder, spelling, monkeypatch)
    response = await api_v2_client.post('/api/rest', json=dict(index='exfil_files'))
    listed = [path for agent in (await response.json()).values() for files in agent.values() for path in files.values()]
    assert {os.path.realpath(path) for path in listed} == {
        os.path.realpath(path) for path in (folder / 'exfil').rglob('*') if path.is_file()}

    root = (folder / 'exfil').resolve()
    names = {path.name for path in folder.rglob('*')}
    folders = [path for path in folder.rglob('*') if path.is_dir()] + [folder]
    to_ask_for = {*listed, *(os.path.join(setting, os.path.relpath(path / name, folder / 'exfil')) for path in folders for name in names),
                  *(str(path) for path in folder.rglob('*'))}
    assert len(to_ask_for) >= 120
    problems = {}
    for path in to_ask_for:
        real = Path(path).resolve()
        expected = real.read_text() if real.is_file() and real.is_relative_to(root) else None
        for route in routes:
            answer = await _download(api_v2_client, route, path)
            if answer != expected:
                problems[route, path] = answer
    assert problems == {}
