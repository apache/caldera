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

"""The log says that a plugin is enabled only if it is, and names each plugin that fails. The others start all the same.

What core takes from the hook file of a plugin is found in the code of c_plugin.py, and each part is left out or fails once.
"""

import ast
import asyncio
import gc
import logging
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest
from aiohttp import web

from app.objects import c_plugin
from app.service.app_svc import AppService
from app.service.data_svc import DataService
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld


def _hook_names():
    """The names that core reads from a hook file: x.name where x is a loaded hook, getattr(hook, 'name') or
    get_hook('name')."""
    names = set()
    for function in ast.walk(ast.parse(Path(c_plugin.__file__).read_text(encoding='utf-8'))):
        if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        loaded = {target.id for node in ast.walk(function) if isinstance(node, ast.Assign) and _loads_hook(node.value) for target in node.targets}
        for node in ast.walk(function):
            if isinstance(node, ast.Attribute) and (_loads_hook(node.value) or getattr(node.value, 'id', None) in loaded):
                names.add(node.attr)
            if isinstance(node, ast.Call):
                read = node.args[1:2] if getattr(node.func, 'id', None) == 'getattr' and (
                    _loads_hook(node.args[0]) or getattr(node.args[0], 'id', None) in loaded) else []
                read += node.args[:1] if getattr(node.func, 'attr', None) == 'get_hook' else []
                names.update(name.value for name in read if isinstance(name, ast.Constant))
    return sorted(names)


def _loads_hook(node):
    return isinstance(node, ast.Call) and getattr(node.func, 'attr', None) == '_load_module'


async def _fails(services):
    raise ValueError('mock error')


def _hook(**changes):
    """A hook file with all that core reads from one."""
    return SimpleNamespace(**{'name': 'test', 'description': 'test', 'address': None, 'access': BaseWorld.Access.APP, 'live': (),
                              **{name: mock.AsyncMock() for name in FUNCTIONS}, **changes})


NAMES = _hook_names()
FUNCTIONS = ('enable', 'expansion', 'destroy')
PLUGINS = {'cannot_be_loaded': None, 'good': _hook(), **{'%s_fails' % name: _hook(**{name: _fails}) for name in FUNCTIONS}}
for left_out in NAMES:
    PLUGINS['without_' + left_out] = _hook()
    delattr(PLUGINS['without_' + left_out], left_out)


@pytest.fixture
def start(monkeypatch, tmp_path, caplog):
    """Starts all plugins of the test -> the plugins that ran their enable function to its end."""
    enabled, enable = [], c_plugin.Plugin.enable

    async def watched(plugin, services):
        await enable(plugin, services)
        if plugin.enabled:
            enabled.append(plugin.name)

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(BaseService, '_services', {})
    monkeypatch.setattr(BaseWorld, '_app_configuration', dict(main=dict(plugins=list(PLUGINS))))
    monkeypatch.setattr(c_plugin.Plugin, 'enable', watched)
    for name, hook in PLUGINS.items():
        (tmp_path / 'plugins' / name).mkdir(parents=True)
        (tmp_path / 'plugins' / name / 'hook.py').touch()
        monkeypatch.setitem(sys.modules, 'plugins.%s.hook' % name, hook)
    DataService()
    caplog.set_level(logging.INFO)

    async def run():
        before = asyncio.all_tasks()
        await AppService(web.Application()).load_plugins(list(PLUGINS))
        await asyncio.gather(*asyncio.all_tasks() - before)
        return enabled
    return run


class TestPluginStart:
    def test_what_core_reads_from_a_hook_is_found(self):
        assert set(NAMES) >= {'access', 'address', 'description', 'enable', 'expansion', 'destroy', 'live'}
        assert set(NAMES) <= set(vars(_hook()))

    async def test_only_a_plugin_that_is_enabled_is_logged_as_enabled(self, start, caplog):
        started = await start()
        logged = [record.getMessage().split(': ')[1] for record in caplog.records if record.getMessage().startswith('Enabled plugin: ')]
        assert sorted(logged) == sorted(started)
        assert {'good', 'expansion_fails', 'destroy_fails'} <= set(started)
        assert not {'cannot_be_loaded', 'enable_fails', 'without_enable'} & set(started)

    async def test_each_plugin_that_fails_is_named_in_an_error(self, start, caplog):
        started = await start()
        errors = ' '.join(record.getMessage() for record in caplog.records if record.levelno == logging.ERROR)
        assert [name for name in PLUGINS if name not in started and 'plugin=%s,' % name not in errors] == []

    @pytest.mark.usefixtures('start')
    async def test_a_start_that_waits_is_not_lost(self, monkeypatch):
        async def enable(services):
            asked.set()
            try:
                await asyncio.get_running_loop().create_future()  # like an answer that only this task waits for
            except GeneratorExit:
                lost.append(True)
                raise

        asked, lost, before = asyncio.Event(), [], asyncio.all_tasks()
        monkeypatch.setitem(sys.modules, 'plugins.good.hook', _hook(enable=enable))
        await AppService(web.Application()).load_plugins(['good'])
        await asyncio.wait_for(asked.wait(), 5)
        gc.collect()
        assert not lost
        for task in asyncio.all_tasks() - before:
            task.cancel()
