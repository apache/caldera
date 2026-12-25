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

import asyncio
import logging
import shutil
import subprocess
import sys
from concurrent.futures import Future
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from app.objects.secondclass.c_executor import Executor
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld
from tests.all_plugins.plugin_files import ROOT, packages_missing, plugins_to_try

LARGE = 1_000_000  # bytes; the tests need no file of this size, such as a compiled agent


class NoProcess:
    """Takes the place of a pool of processes. Every job is done at once and has done nothing."""

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return None

    def submit(self, *_):
        done = Future()
        done.set_result(('build succeeded', ''))
        return done


def _not_needed(folder: str, names: list[str]) -> list[str]:
    paths = [Path(folder) / name for name in names]
    return [path.name for path in paths if path.name in ('node_modules', 'tests') or path.is_file() and path.stat().st_size > LARGE]


def _own_data(folder: str, names: list[str]) -> list[str]:
    """What the user of this computer has saved: it is not judged here. The planners stay, because core has one there too."""
    return [name for name in names if name != '.gitkeep' and (Path(folder) / name).is_file() and Path(folder).name != 'planners']


@pytest.fixture(scope='session')
def plugin_names():
    """The plugins that can start here. `test_every_plugin_can_be_tried` shows a skip for each of the others."""
    return plugins_to_try()


@pytest.fixture
def copy_of_caldera(plugin_names, tmp_path):
    """The plugins write into their folders when they start and when their pages are used, so each test gets folders of its own."""
    for name, left_out in dict(conf=None, data=_own_data, plugins=_not_needed).items():
        shutil.copytree(ROOT / name, tmp_path / name, ignore=left_out)
    (tmp_path / 'app').symlink_to(ROOT / 'app')
    yield tmp_path
    shutil.rmtree(tmp_path / 'plugins')


@pytest.fixture
def quiet():
    """Many of the requests are wrong on purpose. The server writes the reason of each refusal to its log."""
    logging.disable(logging.CRITICAL)
    yield
    logging.disable(logging.NOTSET)


@pytest.fixture
def own_modules():
    """A plugin can keep the folder in which it was first loaded, so each server loads the code of its plugins again."""
    def forget():
        return {name: sys.modules.pop(name) for name in list(sys.modules) if name.startswith('plugins.')}
    before = forget()
    yield
    forget()
    sys.modules.update(before)


@pytest.fixture
def own_services(monkeypatch):
    """The plugins add services and settings of their own. No other test may find them."""
    monkeypatch.setattr(BaseService, '_services', {})
    monkeypatch.setattr(BaseWorld, '_app_configuration', dict(BaseWorld._app_configuration))
    monkeypatch.setattr(Executor, 'HOOKS', {})


@pytest.fixture
def change_settings():
    """Returns the settings of the server as they are when its plugins start. A test class can have a fixture of its own."""
    return lambda settings: settings


@pytest.fixture
async def server(own_modules, own_services, api_v2_client, plugin_names, copy_of_caldera, change_settings, monkeypatch):
    """Caldera with every plugin turned on, as server.py starts them. A program that a plugin runs does nothing and succeeds."""
    start_program = subprocess.Popen.__init__

    def start_nothing(self, args, *others, **kwargs):
        if args[:2] == ['git', 'clone']:
            Path(args[-1]).mkdir(parents=True, exist_ok=True)  # The plugins go on with the folder that it makes.
        start_program(self, ['true'], *others, **{key: value for key, value in kwargs.items() if key not in ('shell', 'cwd', 'executable')})
    monkeypatch.setattr(subprocess.Popen, '__init__', start_nothing)
    monkeypatch.setattr('concurrent.futures.ProcessPoolExecutor', NoProcess)
    if not packages_missing('builder'):
        monkeypatch.setattr('docker.from_env', MagicMock())
    monkeypatch.setattr('plugins.ssl.hook.get_server_certificate', MagicMock())  # it asks a fixed port of this computer
    monkeypatch.chdir(copy_of_caldera)
    app_svc, data_svc, tasks = BaseService.get_service('app_svc'), BaseService.get_service('data_svc'), asyncio.all_tasks()
    await asyncio.sleep(0.01)  # core's contacts start
    app_svc.application.router.freeze()  # as in the running server
    monkeypatch.setitem(BaseWorld._app_configuration, 'main', change_settings(dict(BaseWorld.get_config(), plugins=plugin_names)))
    await app_svc.load_plugins(plugin_names)
    starting = [task for task in asyncio.all_tasks() - tasks if task.get_coro().__qualname__.endswith('.load')]
    assert len(starting) == len(plugin_names)
    await asyncio.wait(starting, timeout=60)
    enabled = await data_svc.locate('plugins', dict(enabled=True))
    await data_svc.reload_data(enabled)
    await app_svc.load_plugin_expansions(enabled)
    yield api_v2_client
    for task in asyncio.all_tasks() - tasks - {asyncio.current_task()}:
        if task.get_coro().__qualname__.startswith('_'):  # what a plugin has started; the contacts end with the client
            task.cancel()
