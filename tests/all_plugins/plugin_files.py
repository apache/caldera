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
PLUGINS = sorted(re.findall(r'path = plugins/(\S+)', (ROOT / '.gitmodules').read_text()))

# What the tests found in each plugin on 23 Dec 2026. Lower a number only with a reason in the commit.
TODAY = {
    'imports': dict(
        access=5, atomic=11, builder=7, compass=3, debrief=34, emu=16, fieldmanual=1, gameboard=16, human=10, magma=4, manx=8, response=44, sandcat=22, ssl=4,
        stockpile=102, training=140),
    'services': dict(
        access=4, atomic=2, builder=6, compass=5, debrief=9, emu=6, fieldmanual=1, gameboard=11, human=7, magma=4, manx=10, response=19, sandcat=7, ssl=2,
        stockpile=11, training=73),
    'calls': dict(
        access=19, atomic=24, builder=67, compass=14, debrief=155, emu=58, fieldmanual=1, gameboard=95, human=28, magma=2, manx=25, response=167, sandcat=46,
        ssl=4, stockpile=245, training=200),
    'fields': dict(
        access=5, builder=47, compass=2, debrief=180, emu=20, gameboard=75, manx=2, response=124, sandcat=1, stockpile=182, training=116),
    'settings': dict(
        builder=4, debrief=3, emu=2, gameboard=4, response=10, sandcat=3, stockpile=1, training=4),
    'settings_files': dict(
        builder=1, debrief=1, emu=1, gameboard=1, response=1, stockpile=1),
    'pages': dict(
        access=4, builder=2, compass=3, debrief=10, emu=2, fieldmanual=1, gameboard=6, human=5, manx=5, response=4, sandcat=1, ssl=1, stockpile=1, training=10),
    'pages_to_look_at': dict(
        access=1, builder=2, compass=1, debrief=4, emu=1, fieldmanual=1, gameboard=2, human=3, manx=2, response=3, sandcat=1, ssl=1, stockpile=1, training=2),
    'web_files': dict(
        access=2, atomic=1, builder=2, compass=2, debrief=5, emu=2, gameboard=2, human=2, manx=5, response=2, sandcat=2, ssl=2, stockpile=2, training=5),
    'requests': dict(
        access=9, builder=1, compass=4, debrief=17, emu=2, gameboard=8, human=6, manx=6, response=6, training=8),
    'named_files': dict(
        access=1, atomic=2, compass=1, debrief=35, emu=2, gameboard=1, human=2, manx=6, response=3, stockpile=4, training=6),
    'profiles': dict(
        gameboard=1, manx=1, response=4, stockpile=27, training=6),
    'abilities': dict(
        access=2, gameboard=2, manx=1, response=37, sandcat=1, stockpile=211, training=6),
    'payloads': dict(
        access=4, stockpile=53, training=1),
    'Parser': dict(
        response=8, stockpile=19),
    'Requirement': dict(
        response=3, stockpile=6),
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
