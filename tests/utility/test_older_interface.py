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

"""The log names each plugin that still uses the older interface, the line and what to use instead: once for each place, not at each call.
The functions come from the table that the server uses, and core itself calls none of them. That our own plugins do not either:
tests/all_plugins/test_older_interface.py. Requests to the older API: tests/api/v2/test_older_api.py."""

import ast
import asyncio
import inspect
import logging
from pathlib import Path
from types import SimpleNamespace

import pytest
from aiohttp import web

from app.objects.c_plugin import Plugin
from app.service.app_svc import AppService
from app.service.rest_svc import RestService
from app.utility import older_interface
from app.utility.base_world import BaseWorld
from app.utility.older_interface import ADDRESS, DOWNLOAD, FUNCTIONS, find_uses
from tests.stopped_clock import TOO_LONG

ROOT = Path(__file__).parents[2]


@pytest.fixture
def in_folder(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(older_interface, '_named', set())
    return tmp_path


@pytest.fixture
def lines(caplog):
    """What the log says since it was asked last."""
    caplog.set_level(logging.DEBUG)

    def _take():
        found = [record.getMessage() for record in caplog.records if record.name == 'older_interface']
        caplog.clear()
        return found
    return _take


def module(name, text, folder=''):
    """The code of a file of a plugin, or of another place, as if it had been imported."""
    code = compile(text, str(Path(folder) / Path(*name.split('.')).with_suffix('.py')), 'exec')
    values = dict(__name__=name)
    exec(code, values)
    return values


def values_for(function):
    """One for each parameter that has to be given."""
    return ['x' for parameter in list(inspect.signature(function).parameters.values())[1:] if parameter.default is parameter.empty]


def test_every_function_is_there_and_named_once(in_folder, lines):
    assert len(FUNCTIONS) == 19 and set(FUNCTIONS) <= vars(RestService).keys()
    text = 'def call(service, values):\n    return service.%s(*values)\n\n\ndef again(service, values):\n    return service.%s(*values)\n'
    for name, instead in FUNCTIONS.items():
        plugin = module('plugins.demo.app.%s_file' % name, text % (name, name), in_folder)
        values = values_for(getattr(RestService, name))
        for call in (plugin['call'], plugin['call'], plugin['again']):
            work = call(RestService(), values)
            assert inspect.iscoroutine(work) and work.__name__ == name, 'It does what it did'
            work.close()
        assert lines() == ['The plugin demo calls rest_svc.%s() (plugins/demo/app/%s_file.py, line %d). This goes in the next release. Use instead: %s' % (
            name, name, line, instead) for line in (2, 6)]


async def test_the_place_is_found_on_any_way_to_the_call(in_folder, lines, monkeypatch):
    """Also when something else makes the call for the plugin, such as a task, or a helper of its own in another file."""
    monkeypatch.setattr(RestService, 'find_abilities', older_interface._name_callers(find_abilities, 'something'))
    service, gather = RestService(), asyncio.gather
    ways = {
        'await service.find_abilities("x")': 1, 'await gather(service.find_abilities("x"), service.find_abilities("x"))': 2,
        'await asyncio.create_task(service.find_abilities("x"))': 1, 'await functools.partial(service.find_abilities, "x")()': 1,
        'await getattr(service, "find_abilities")(paw="x")': 1, 'await helper(service)': 1}
    for number, (way, calls) in enumerate(ways.items()):
        plugin = module('plugins.demo.way%d' % number, 'import asyncio, functools\n\n\nasync def call(service, gather, helper):\n    return %s\n' % way, in_folder)
        found = await plugin['call'](service, gather, module('elsewhere', 'def helper(service):\n    return service.find_abilities("x")\n')['helper'])
        assert found == (['found x'] * calls if calls > 1 else 'found x'), way
        assert [line.split('(')[2] for line in lines()] == ['plugins/demo/way%d.py, line 5). This goes in the next release. Use instead: something' % number], way


async def find_abilities(self, paw):
    return 'found %s' % paw


def test_a_caller_that_is_no_plugin(in_folder, lines):
    call = module('tool', 'def call(service):\n    return service.find_abilities("x")\n', '/elsewhere')['call']
    for _ in range(2):
        call(RestService()).close()
    assert [line.split('. ')[0] for line in lines()] == ['Something that is no plugin calls rest_svc.find_abilities() (/elsewhere/tool.py, line 2)']


def test_a_wrong_call_is_the_error_that_it_was(in_folder):
    with pytest.raises(TypeError, match='paw'):
        RestService().find_abilities()


def test_core_calls_none_of_them():
    """Neither by the name of the service nor from one function of it to another. The first number shows that calls of the service are found."""
    of_service, wrong = 0, []
    for path in (ROOT / 'server.py', *sorted((ROOT / 'app').rglob('*.py'))):
        for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
            if not isinstance(node, ast.Attribute):
                continue
            holder = ast.unparse(node.value)
            if holder.endswith(('rest_svc', "rest_svc')", "rest_svc']")) or path.name == 'rest_svc.py' and holder in ('self', 'cls', 'RestService'):
                of_service += 1
                if node.attr in FUNCTIONS:
                    wrong.append('%s:%d %s' % (path.relative_to(ROOT), node.lineno, node.attr))
    assert of_service >= 100 and wrong == []


class TestTheFilesOfAPlugin:
    """What the line at the start names: the usual ways to use the older interface, and nothing that only looks like it."""

    @pytest.mark.parametrize('file, text, expected', [
        ('app/x.py', 'found = await self.rest_svc.find_abilities(paw)', ('rest_svc.find_abilities()', None, None)),
        ('app/x.py', "await services.get('rest_svc').update_operation(1)", ('rest_svc.update_operation()', None, None)),
        ('app/x.py', "await services['rest_svc'].update_operation(1)", ('rest_svc.update_operation()', None, None)),
        ('hook.py', 'await self._rest_svc \\\n    .persist_ability(1, 2)', ('rest_svc.persist_ability()', None, None)),
        ('hook.py', "requests.post(server + '/api/rest', json=dict(index='agents'))", (ADDRESS, None, None)),
        ('hook.py', "requests.put('http://localhost:8888/api/rest', json={'index': 'agents'})", (ADDRESS, None, 'agents')),
        ('templates/x.html', "restRequest('POST', {'index': 'agents'}, (data) => { show(data, [1, 2]); })", (ADDRESS, 'POST', 'agents')),
        ('templates/x.html', "restRequest('DELETE', {\n  \"index\": \"agents\",\n  paw: 'a, b)'}, done)", (ADDRESS, 'DELETE', 'agents')),
        ('static/x.js', 'let a = 1; window.restRequest(method, data)', (ADDRESS, None, None)),
        ('gui/views/x.vue', 'this.$api.post("/api/rest", { index: "result", link_id: id })', (ADDRESS, 'POST', 'result')),
        ('gui/views/x.vue', "apiV2('PUT', '/api/rest', body)", (ADDRESS, 'PUT', None)),
        ('gui/views/x.vue', 'fetch(`/api/rest`, options)', (ADDRESS, None, None)),
        ('stores/x.js', "function restRequest(kind, data, done, endpoint = '/api/rest') {", (ADDRESS, None, None)),
        ('src/x.mjs', 'const uri = `${origin}/file/download_exfil?file=${name}`', (DOWNLOAD, None, None)),
    ])
    def test_a_way_to_use_it(self, in_folder, file, text, expected):
        path = in_folder / 'plugins' / 'demo' / file
        path.parent.mkdir(parents=True)
        path.write_text('\n\n%s\n' % text)
        assert [tuple(use) for use in find_uses('demo')] == [('plugins/demo/' + file, 3, *expected)]

    @pytest.mark.parametrize('file, text', [
        ('app/x.py', 'await self.rest_svc.create_operation(access, data)'), ('app/x.py', 'await self.manager.delete_agent(paw)'),
        ('app/x.py', 'self.rest_svc = services.get("rest_svc")\nself.update_operation(1)'), ('app/x.py', 'from app.api.rest_api import RestApi'),
        ('app/x.py', '# before 5.4.0 this asked /api/rest'), ('app/x.py', 'await self.rest_svc.update_operations()'),
        ('templates/x.html', "restRequest('POST', {a: [1, 2]}, (data) => { show(data); }, '/plugin/x/y')"),
        ('templates/x.html', "restRequest(\n  'POST', data,\n  show, '/plugin/x/y')"), ('templates/x.html', '// restRequest(kind, data) is gone'),
        ('static/x.js', "function restRequest(kind, data, done) {}\nrestRequest('POST', data)"), ('static/x.js', "fetch('/api/restore')"),
        ('static/x.js', "fetch('/api/v2/agents')"), ('static/x.js', "restRequest('POST', data"), ('static/x.js', "fetch('/plugin/x/api/rest-of-it')"),
        ('tests/x.py', "fetch('/api/rest')"), ('node_modules/a/x.js', "fetch('/api/rest')"), ('data/x.py', "fetch('/api/rest')"),
        ('docs/x.html', "fetch('/api/rest')"), ('manual/_build/html/x.html', "fetch('/api/rest')"), ('.hidden/x.js', "fetch('/api/rest')"), ('README.md', 'POST /api/rest')])
    def test_what_only_looks_like_it(self, in_folder, file, text):
        path = in_folder / 'plugins' / 'demo' / file
        path.parent.mkdir(parents=True)
        path.write_text(text)
        assert find_uses('demo') == []

    def test_files_that_cannot_be_read(self, in_folder):
        folder = in_folder / 'plugins' / 'demo'
        folder.mkdir(parents=True)
        (folder / 'gone.js').symlink_to('nothing')
        (folder / 'bytes.js').write_bytes(b"\xff\xfe fetch('/api/rest')")
        assert [use.file for use in find_uses('demo')] == ['plugins/demo/bytes.js'] and find_uses('nobody') == []

    async def test_one_line_at_the_start_of_the_plugin(self, in_folder, lines, monkeypatch, data_svc):
        """Only for a plugin that has started, and not longer with each place."""
        folder = in_folder / 'plugins' / 'demo'
        folder.mkdir(parents=True)
        (folder / 'hook.py').touch()
        monkeypatch.setitem(BaseWorld._app_configuration, 'main', dict(plugins=['demo']))

        async def start(places, enable=lambda services: asyncio.sleep(0)):
            (folder / 'page.js').write_text("fetch('/api/rest')\n" * places)
            hook = SimpleNamespace(description='', address='', enable=enable)
            monkeypatch.setattr(Plugin, '_load_module', lambda plugin: hook)
            await AppService(web.Application()).load_plugins(['demo'])
            while tasks := asyncio.all_tasks() - {asyncio.current_task()}:  # the start, and then the search
                assert (await asyncio.wait(tasks, timeout=TOO_LONG))[0]
            [plugin] = await data_svc.locate('plugins', dict(name='demo'))
            await data_svc.remove('plugins', dict(name='demo'))
            return plugin.enabled, lines()

        async def fail(services):
            raise ValueError('of a test')
        assert await start(0) == (True, []) and await start(1, fail) == (False, [])
        end = '. What is left of it goes in the next release, and changes are refused already. /api/v2 has taken its place, and /api/docs describes it'
        assert await start(1) == (True, ['The plugin demo uses the older interface (plugins/demo/page.js, line 1: /api/rest)' + end])
        enabled, [line] = await start(50)
        assert enabled and line.count('page.js, line') == older_interface.MOST_PLACES and line.endswith('; 40 more)' + end)
