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

"""The code of the plugins on disk, which of them can start here, and how much of each kind these tests found in them."""

import ast
import importlib
import importlib.util
import re
from collections import Counter
from collections.abc import Iterable
from functools import cache
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[2]
API = '/api/v2/plugins/'  # below it, each plugin has a place with its name
PLUGINS = sorted(re.findall(r'path = plugins/(\S+)', (ROOT / '.gitmodules').read_text()))

# What the tests found in each plugin on 28 Dec 2026. Lower a number only with a reason in the commit.
TODAY = {
    'imports': dict(
        access=4, atomic=13, builder=8, compass=3, debrief=38, emu=12, fieldmanual=1, gameboard=16, human=13, magma=4, manx=8, response=64, sandcat=18, stockpile=111,
        training=141),
    'services': dict(
        access=3, builder=6, compass=5, debrief=9, emu=3, fieldmanual=1, gameboard=12, human=7, magma=4, manx=9, response=21, sandcat=5, stockpile=10, training=73),
    'calls': dict(
        access=13, atomic=87, builder=118, compass=27, debrief=176, emu=63, fieldmanual=1, gameboard=92, human=34, magma=2, manx=27, response=208, sandcat=48, ssl=2,
        stockpile=320, training=200),
    'fields': dict(
        access=3, builder=72, compass=2, debrief=197, emu=20, gameboard=77, manx=2, response=180, sandcat=1, stockpile=184, training=116),
    'settings': dict(
        builder=5, debrief=3, emu=2, gameboard=4, response=10, sandcat=3, stockpile=1, training=4),
    'settings_files': dict(
        builder=1, debrief=1, emu=1, gameboard=1, response=1, stockpile=1),
    'pages': dict(
        access=2, builder=1, compass=2, debrief=9, emu=1, fieldmanual=1, gameboard=5, human=3, manx=4, response=4, training=9),
    'pages_to_look_at': dict(
        builder=1, debrief=3, fieldmanual=1, gameboard=1, human=2, manx=1, response=3, training=1),
    'web_files': dict(
        access=1, atomic=1, builder=1, compass=1, debrief=4, emu=1, gameboard=1, human=1, manx=4, response=1, sandcat=1, ssl=1, stockpile=2, training=4),
    'requests': dict(
        access=5, builder=1, compass=2, debrief=11, gameboard=5, human=3, manx=5, response=3, training=8),
    'named_files': dict(
        access=2, atomic=2, compass=2, debrief=32, emu=2, gameboard=2, manx=4, stockpile=4, training=5),
    'profiles': dict(
        gameboard=1, manx=1, response=4, stockpile=32, training=6),
    'abilities': dict(
        access=2, gameboard=2, manx=1, response=37, sandcat=1, stockpile=219, training=6),
    'payloads': dict(
        access=4, stockpile=59, training=1),
    'Parser': dict(
        response=8, stockpile=22),
    'Requirement': dict(
        response=4, stockpile=6),
    'LogicalPlanner': dict(
        stockpile=5),
    'Obfuscation': dict(
        stockpile=4),
}


def in_caldera(name: str) -> bool:
    return (name or '').split('.')[0] in ('app', 'plugins')


def plugin_of(module: str) -> str:
    return module.split('.')[1]


@cache
def plugin_files() -> dict[str, ast.Module]:
    """The server code of every plugin, by module: the hook, the files beside it and the app folder."""
    missing = [name for name in PLUGINS if not (ROOT / 'plugins' / name / 'hook.py').is_file()]
    if missing:
        pytest.skip('Check out the plugins first (git submodule update --init). Missing: %s' % ', '.join(missing))
    paths = [path for name in PLUGINS for folder in [ROOT / 'plugins' / name]
             for path in (*sorted(folder.glob('*.py')), *sorted(folder.glob('app/**/*.py'))) if path.name != 'conftest.py']
    return {'.'.join(path.relative_to(ROOT).with_suffix('').parts): ast.parse(path.read_text(encoding='utf-8')) for path in paths}


@cache
def plugin_modules() -> dict:
    """The same files, imported. A file that needs a package which is not installed here is left out."""
    found = {}
    for name in plugin_files():
        try:
            found[name] = importlib.import_module(name)
        except ModuleNotFoundError as e:
            if in_caldera(e.name):
                raise
    return found


@cache
def packages_of(module: str) -> set[str]:
    """The packages that a file of a plugin asks for when it is loaded, itself or through other files of the plugins."""
    todo, seen, found = [module], set(), set()
    while todo:
        name = todo.pop()
        if name in seen or name not in plugin_files():
            continue
        seen.add(name)
        for node in ast.walk(plugin_files()[name]):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and not node.level:
                names = [node.module, *('%s.%s' % (node.module, alias.name) for alias in node.names)]
            else:
                continue
            todo += names
            found |= {each.split('.')[0] for each in names if not in_caldera(each)}
    return found


def packages_missing(plugin: str) -> list[str]:
    """The packages that a plugin asks for when it starts and that are not installed here. Core does not install them."""
    return sorted(name for name in packages_of('plugins.%s.hook' % plugin) if importlib.util.find_spec(name) is None)


def plugins_to_try() -> list[str]:
    """The plugins that can start here. `test_every_plugin_can_be_tried` names the others."""
    return [name for name in PLUGINS if not packages_missing(name)]


def check_enough(kind: str, plugins: Iterable[str]) -> None:
    """A test that finds nothing to look at would pass. `plugins` has the plugin of everything that it has looked at."""
    found, tried = Counter(plugins), plugins_to_try()
    least = sum(TODAY[kind].get(name, 0) for name in tried)
    assert tried and least and sum(found[name] for name in tried) >= least, '%s: %s' % (kind, {name: found[name] for name in PLUGINS})


def web_files(folder: Path, plugins: list[str]) -> dict[str, str]:
    """The text of every page and script of these plugins, by its path in the folder."""
    return {path.relative_to(folder).as_posix(): path.read_text(encoding='utf-8') for name in plugins
            for pattern in ('gui/**/*.vue', 'templates/*.html', 'static/js/*.js') for path in sorted((folder / 'plugins' / name).glob(pattern))}
