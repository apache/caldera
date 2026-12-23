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

"""Nothing that a running server does ends it, because its state is saved only when it is stopped.

One test asks every route for files that this server cannot decrypt. The routes, the actions of /api/rest and the files that
each of them reads are found while it runs. The other test finds each place in the app that ends the process.
"""

import ast
import inspect
import itertools
import re
from base64 import b64encode
from pathlib import Path
from unittest import mock

import pytest
from cryptography.fernet import Fernet

from app.api.rest_api import RestApi
from app.objects.c_ability import Ability
from app.objects.c_adversary import Adversary
from app.objects.c_agent import Agent
from app.objects.c_objective import Objective
from app.objects.c_operation import Operation
from app.objects.c_planner import Planner
from app.objects.c_source import Source
from app.objects.secondclass.c_executor import Executor
from app.objects.secondclass.c_link import Link
from app.service.file_svc import FileSvc
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld

KEY = {'KEY': 'ADMIN123'}
NAME = 'marker'
ENDS = {'exit', 'quit', 'sys.exit', 'os._exit', 'os.abort', 'SystemExit'}  # what ends a Python process
ENDS_AT_START = {('app_svc.py', 'load_plugins'): 'only the start of the server loads the plugins'}


@pytest.fixture
async def unreadable_files(api_v2_client, tmp_path, monkeypatch):
    """A server with an operation that has a result, a payload and a file from an agent, all with another encryption key."""
    data_svc, file_svc = BaseService.get_service('data_svc'), BaseService.get_service('file_svc')
    monkeypatch.chdir(tmp_path)
    monkeypatch.setitem(BaseWorld._app_configuration['main'], 'exfil_dir', str(tmp_path / 'exfil'))
    agent = Agent(paw=NAME, group='red', platform='linux')
    operation = Operation(id=NAME, name=NAME, agents=[agent], adversary=Adversary(adversary_id=NAME, name=NAME),
                          planner=Planner(planner_id=NAME, name=NAME), source=Source(id=NAME, name=NAME), access=BaseWorld.Access.RED)
    operation.objective = Objective(id=NAME, name=NAME)
    operation.set_start_details()
    link = Link(id=NAME, command='', paw=NAME, ability=Ability(ability_id=NAME, name=NAME), executor=Executor('sh', 'linux'))
    link.output, link.finish, link.status = True, '2026-01-01T00:00:00Z', 0
    operation.chain.append(link)
    for obj in (agent, operation):
        await data_svc.store(obj)
    monkeypatch.setattr(file_svc, 'encryptor', Fernet(Fernet.generate_key()))
    files = [tmp_path / folder / NAME for folder in ('data/payloads', 'data/results', 'exfil')]
    for path in files:
        path.parent.mkdir(parents=True)
        file_svc._save(str(path), b'content')
    monkeypatch.setattr(file_svc, 'encryptor', Fernet(Fernet.generate_key()))
    return str(files[-1])


def _requests(client, exfiltrated):
    """Each route with its methods, asked for the operation, its link, the payload and the file from the agent."""
    legacy_bodies = [dict(index=action, op_id=NAME, link_id=NAME, agent_output=True, format=kind)
                     for action in re.findall(r'(\w+)=lambda d:', inspect.getsource(RestApi)) for kind in ('full-report', 'event-logs')]
    queries = dict(), dict(file=b64encode(exfiltrated.encode()).decode())
    routes = [route for app in (client.app, *client.app._subapps) for route in app.router.routes()]
    for route in routes:
        info = route.resource.get_info() if route.resource else {}
        path = re.sub(r'{[^}]*}', NAME, info.get('formatter') or info.get('path') or '')
        if path:
            for method in ('GET', 'POST') if route.method == '*' else [route.method]:
                for body, query in itertools.product(legacy_bodies if path == '/api/rest' else [dict(enable_agent_output=True)], queries):
                    yield method, path, dict(params=query, json=body, headers=dict(KEY, file=NAME))


async def test_no_file_ends_the_server(api_v2_client, unreadable_files):
    """Each request that reads one gets an error."""
    readers, problems = set(), []
    order = ['GET', 'POST', 'PUT', 'PATCH', 'DELETE']  # what is asked for has to be there, so it is deleted last
    requests = sorted((request for request in _requests(api_v2_client, unreadable_files) if request[0] in order and request[1] != '/logout'),
                      key=lambda request: order.index(request[0]))
    read = FileSvc._read

    def watched_read(file_svc, filename):
        reads.append(filename)
        return read(file_svc, filename)

    with mock.patch.object(FileSvc, '_read', watched_read):
        for method, path, options in requests:
            reads = []
            response = await api_v2_client.request(method, path, allow_redirects=False, **options)
            if reads:
                readers.add((path, options['json'].get('index')))
                if response.status not in (404, 500):
                    problems.append((method, path, response.status))
    assert problems == []
    assert len({path for _, path, _ in requests}) >= 60
    assert len(readers) >= 7, readers


def test_only_the_start_ends_the_process():
    """Every place in the app that ends the process runs only at the start."""
    found, files = set(), list((Path(__file__).parents[2] / 'app').rglob('*.py'))
    for path in files:
        for function in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
            if isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
                used = [node.func for node in ast.walk(function) if isinstance(node, ast.Call)]
                used += [node.exc for node in ast.walk(function) if isinstance(node, ast.Raise) and node.exc]
                if ENDS & {ast.unparse(node) for node in used}:
                    found.add((path.name, function.name))
    assert len(files) >= 90
    assert found == set(ENDS_AT_START)
