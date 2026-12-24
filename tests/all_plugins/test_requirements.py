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

"""The lists of packages of core and of the plugins fit the code, each other, and the steps that install them.

- Core lists what core imports. What only a plugin imports stands in the requirements.txt of the plugin.
- A package that is named in several places has one version that fits all of them.
- Who follows the README, builds the Docker image or runs tox has all that the plugins which are on by default need.
"""

import ast
import configparser
import importlib.metadata
import re
import sys
from collections import defaultdict
from functools import cache

import pytest
import yaml
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
from packaging.version import Version

from tests.all_plugins.plugin_files import PLUGINS, ROOT, in_caldera, plugin_files

CORE_LISTS = ('requirements.txt', 'requirements-ldap.txt')
ENABLED = [name for name in yaml.safe_load((ROOT / 'conf/default.yml').read_text())['plugins']
           if (ROOT / 'plugins' / name / 'requirements.txt').is_file()]

# What core lists although core does not import it, and why.
NOT_IMPORTED = {
    'sphinx': 'the fieldmanual plugin builds the documentation with it and has no requirements.txt',
    'sphinx-rtd-theme': 'the fieldmanual plugin builds the documentation with it and has no requirements.txt',
    'myst-parser': 'the fieldmanual plugin builds the documentation with it and has no requirements.txt',
    'pyasn1': 'ldap3 needs it, and only newer versions than ldap3 asks for are free of known faults',
    'dnspython': 'the tests of the DNS contact ask with it',
    'dirhash': 'nothing uses it',
    'setuptools': 'nothing imports it',
}
# What core imports although core does not list it, and the listed package that always brings it along.
BROUGHT_ALONG = {
    'multidict': 'aiohttp',
}
# What a plugin lists but the steps leave out, and why.
LEFT_OUT = {
    ('debrief', 'svglib'): 'optional, and licensed under the LGPL 3.0',
    ('stockpile', 'donut-shellcode'): 'only for .donut payloads, and it cannot be installed on ARM',
    ('stockpile', 'matplotlib'): 'no code of the plugin uses it',
    ('stockpile', 'networkx'): 'no code of the plugin uses it',
    ('stockpile', 'numpy'): 'no code of the plugin uses it',
}
# The lists that the steps install and `tox -e safety` does not check, and why.
NOT_CHECKED = {
    'plugins/emu/requirements.txt': 'its one package has no newer version',
}


def listed(file: str) -> dict[str, Requirement]:
    lines = [line.split('#')[0].strip() for line in (ROOT / file).read_text().splitlines()]
    return {canonicalize_name(entry.name): entry for entry in map(Requirement, filter(None, lines))}


@cache
def imported_by_core() -> set[str]:
    """The packages that the server needs, by the name under which pip installs them."""
    names, packages = set(), importlib.metadata.packages_distributions()
    for path in (ROOT / 'server.py', *(ROOT / 'app').rglob('*.py')):
        for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
            if isinstance(node, ast.Import):
                names |= {alias.name.split('.')[0] for alias in node.names}
            elif isinstance(node, ast.ImportFrom) and not node.level:
                names.add(node.module.split('.')[0])
    return {canonicalize_name(package) for name in names if name not in sys.stdlib_module_names and not in_caldera(name)
            for package in packages.get(name, [name])}


def plugin_lists() -> dict[str, dict[str, Requirement]]:
    plugin_files()  # skips when the plugins are not checked out
    return {name: listed('plugins/%s/requirements.txt' % name) for name in PLUGINS if (ROOT / 'plugins' / name / 'requirements.txt').is_file()}


def named_by(text: str) -> tuple[set[str], list[Requirement]]:
    """What the `pip3 install` lines of a text name: the lists, and the single packages."""
    lists, packages = set(), []
    for folder, line in re.findall(r'(?:cd /usr/src/app/([^;\s]+);[\s\\]*)?pip3 install (.+)', text):
        words = line.split('#')[0].split()
        for before, word in zip([''] + words, words):
            if before == '-r':
                lists.add('%s/%s' % (folder, word) if folder else word)
            elif re.match('[A-Za-z]', word):
                packages.append(Requirement(word))
    return lists, packages


def ways_to_install() -> dict[str, str]:
    """The Dockerfile, the short steps of the README, its full steps, and the test runs."""
    readme = (ROOT / 'README.md').read_text()
    short = next(block for block in re.findall(r'```.*?\n(.*?)```', readme, re.S) if 'git clone' not in block and 'pip3 install' in block)
    install = readme[readme.index(short) + len(short):readme.index('### Update an installation')]
    tox = configparser.ConfigParser(interpolation=None)
    tox.read(ROOT / 'tox.ini')
    test_runs = '\n'.join('pip3 install %s' % re.sub(r'^-r\s*', '-r ', line) for line in tox['testenv']['deps'].split('\n') if line)
    return {'Dockerfile': (ROOT / 'Dockerfile').read_text(), 'README, short steps': short, 'README, full steps': install, 'tox': test_runs}


class TestRequirements:

    def test_core_lists_every_package_that_it_imports(self):
        assert len(imported_by_core()) >= 18  # as many as on 23 Dec 2026
        own = {name for file in CORE_LISTS for name in listed(file)}
        assert imported_by_core() - own == set(BROUGHT_ALONG)
        for name, package in BROUGHT_ALONG.items():
            assert package in own and name in {canonicalize_name(Requirement(each).name) for each in importlib.metadata.requires(package)}

    def test_core_lists_no_package_that_only_a_plugin_needs(self):
        own = {name for file in CORE_LISTS for name in listed(file)}
        plugins = {name: sorted(plugin for plugin, entries in plugin_lists().items() if name in entries) for name in own - imported_by_core()}
        assert {name: found for name, found in plugins.items() if found or name not in NOT_IMPORTED} == {}
        assert set(NOT_IMPORTED) <= set(plugins), 'an exception that is no longer needed'

    def test_every_package_has_one_version_that_fits_all_who_name_it(self):
        named = defaultdict(dict)
        for file in (*CORE_LISTS, 'requirements-dev.txt', *('plugins/%s/requirements.txt' % plugin for plugin in plugin_lists())):
            for name, entry in listed(file).items():
                named[name][file] = entry.specifier
        for way, text in ways_to_install().items():
            for entry in named_by(text)[1]:
                named[canonicalize_name(entry.name)][way] = entry.specifier
        several = {name: places for name, places in named.items() if len(places) > 1}
        assert len(several) >= 8  # as many as on 23 Dec 2026
        wrong = {}
        for name, places in several.items():
            exact = {spec.version for specifier in places.values() for spec in specifier if spec.operator == '=='}
            if len(exact) > 1 or any(not specifier.contains(Version(version), prereleases=True) for version in exact for specifier in places.values()):
                wrong[name] = {place: str(specifier) for place, specifier in places.items()}
        assert wrong == {}

    @pytest.mark.parametrize('way', ways_to_install())
    def test_the_steps_install_what_the_plugins_that_are_on_need(self, way):
        needed = {(plugin, name) for plugin in ENABLED for name in plugin_lists()[plugin]}
        assert len(needed) >= 10 and set(LEFT_OUT) <= needed
        lists, packages = named_by(ways_to_install()[way])
        found = {canonicalize_name(entry.name) for entry in packages}.union(*map(listed, lists))
        assert {(plugin, name) for plugin, name in needed - set(LEFT_OUT) if name not in found} == set()

    def test_every_list_that_the_steps_install_is_checked_for_known_faults(self):
        plugin_lists()
        lists = set().union(*(named_by(text)[0] for text in ways_to_install().values()))
        assert len(lists) >= 5
        checked = re.findall(r'pip-audit -r (\S+)', (ROOT / 'tox.ini').read_text())
        assert {name for name in lists if listed(name)} - set(checked) == set(NOT_CHECKED)
