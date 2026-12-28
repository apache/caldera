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
- Who follows a guide (README, CONTRIBUTING, the manual), builds the Docker image or runs tox has all that the plugins which are on
  by default need.
"""

import ast
import configparser
import importlib.metadata
import os
import re
import sys
from collections import defaultdict
from collections.abc import Iterable, Iterator
from functools import cache
from pathlib import Path

import pytest
import yaml
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
from packaging.version import Version

from app.utility.support_bundle import PACKAGES
from tests.all_plugins.plugin_files import PLUGINS, ROOT, in_caldera, packages_of, plugin_files, plugin_of

CORE_LISTS = ('requirements.txt', 'requirements-ldap.txt')
ENABLED = [name for name in yaml.safe_load((ROOT / 'conf/default.yml').read_text())['plugins']
           if (ROOT / 'plugins' / name / 'requirements.txt').is_file()]

# What core lists although core does not import it, and why.
NOT_IMPORTED = {
    'pyasn1': 'ldap3 needs it, and only newer versions than ldap3 asks for are free of known faults',
    'dnspython': 'the tests of the DNS contact ask with it',
    'dirhash': 'nothing uses it',
    'setuptools': 'nothing imports it',
}
# What core imports although core does not list it, and the listed package that always brings it along.
BROUGHT_ALONG = {
    'multidict': 'aiohttp',
}
# The same for a plugin: the package that brings it along is in core's list or in the list of the plugin.
BROUGHT_ALONG_FOR_PLUGINS = {
    ('fieldmanual', 'pygments'): 'sphinx',
    ('human', 'requests'): 'webdriver-manager',
}
# Packages of plugins that need not be installed here and that code imports by another name.
IMPORTED_AS = {
    'bs4': 'beautifulsoup4',
    'donut': 'donut-shellcode',
}
# Folders of a plugin with code that does not run in the server: it runs on other computers, or somebody else wrote it.
NOT_THE_SERVER = {'data', 'node_modules', 'payloads', 'tests'}
# What a plugin lists but the steps leave out, and why.
LEFT_OUT = {
    ('debrief', 'svglib'): 'optional, and licensed under the LGPL 3.0',
    ('stockpile', 'donut-shellcode'): 'only for .donut payloads, and it cannot be installed on ARM',
    ('stockpile', 'requests'): 'comes with Sphinx, which the steps install for the fieldmanual plugin',
}
# The lists that the steps install and `tox -e safety` does not check, and why.
NOT_CHECKED = {}


def listed(file: str) -> dict[str, Requirement]:
    lines = [line.split('#')[0].strip() for line in (ROOT / file).read_text().splitlines()]
    return {canonicalize_name(entry.name): entry for entry in map(Requirement, filter(None, lines))}


def pip_names(names: Iterable[str]) -> set[str]:
    """The packages that have these modules, by the name under which pip installs them. Python and Caldera have the others."""
    known = importlib.metadata.packages_distributions() | {name: [package] for name, package in IMPORTED_AS.items()}
    return {canonicalize_name(package) for name in names if name not in sys.stdlib_module_names and not in_caldera(name)
            for package in known.get(name, [name])}


def imported(paths: Iterable[Path]) -> set[str]:
    """The packages that the files import."""
    names, packages = set(), {*importlib.metadata.packages_distributions(), *IMPORTED_AS}
    for path in paths:
        for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
            if isinstance(node, ast.Import):
                found = {alias.name.split('.')[0] for alias in node.names}
                # a file that can be started by itself names the file beside it without its folder
                names |= {name for name in found if name in packages or not path.with_name(name + '.py').is_file()}
            elif isinstance(node, ast.ImportFrom) and not node.level:
                names.add(node.module.split('.')[0])
    return pip_names(names)


@cache
def imported_by_core() -> set[str]:
    return imported((ROOT / 'server.py', *(ROOT / 'app').rglob('*.py')))


def files_of(plugin: str) -> Iterator[Path]:
    """The Python files of a plugin that run in the server."""
    for folder, folders, files in os.walk(ROOT / 'plugins' / plugin):
        folders[:] = set(folders) - NOT_THE_SERVER
        yield from (Path(folder) / name for name in files if name.endswith('.py') and name != 'conftest.py')


def brought_by(package: str) -> set[str]:
    return {canonicalize_name(Requirement(each).name) for each in importlib.metadata.requires(package)}


def plugin_lists() -> dict[str, dict[str, Requirement]]:
    plugin_files()  # skips when the plugins are not checked out
    return {name: listed('plugins/%s/requirements.txt' % name) for name in PLUGINS if (ROOT / 'plugins' / name / 'requirements.txt').is_file()}


def named_by(text: str) -> tuple[set[str], list[Requirement]]:
    """What the `pip3 install` and `pip3 download` lines of a text name: the lists, and the single packages."""
    lists, packages = set(), []
    for folder, line in re.findall(r'(?:cd /usr/src/app/([^;\s]+);[\s\\]*)?pip3? (?:install|download) (.+)', text):
        words = line.split('#')[0].split()
        for before, word in zip([''] + words, words):
            if before == '-r':
                lists.add('%s/%s' % (folder, word) if folder else word.removeprefix('caldera/'))
            elif re.match('[A-Za-z][^/]*$', word):
                packages.append(Requirement(word))
    return lists, packages


def guides() -> dict[str, str]:
    """The commands of every part of core's texts and of the manual that installs or downloads the packages of core."""
    found = {}
    for path in (*sorted(ROOT.glob('*.md')), *sorted((ROOT / 'plugins/fieldmanual').rglob('*.md'))):
        parts = re.split(r'^#+ (.+)\n', path.read_text(encoding='utf-8'), flags=re.M)
        for heading, text in zip(parts[1::2], parts[2::2]):
            for command in ('install', 'download'):
                lines = '\n'.join(re.findall(r'^(?:sudo )?(pip3? %s .+)' % command, text, re.M))
                if CORE_LISTS[0] in named_by(lines)[0]:
                    found['%s, %s, %s' % (path.name, heading, command)] = lines
    return found


def ways_to_install() -> dict[str, str]:
    """The Dockerfile, the short steps of the README, its full steps, the test runs, and the guides."""
    readme = (ROOT / 'README.md').read_text()
    short = next(block for block in re.findall(r'```.*?\n(.*?)```', readme, re.S) if 'git clone' not in block and 'pip3 install' in block)
    install = readme[readme.index(short) + len(short):readme.index('### Update an installation')]
    tox = configparser.ConfigParser(interpolation=None)
    tox.read(ROOT / 'tox.ini')
    test_runs = '\n'.join('pip3 install %s' % re.sub(r'^-r\s*', '-r ', line) for line in tox['testenv']['deps'].split('\n') if line)
    return {'Dockerfile': (ROOT / 'Dockerfile').read_text(), 'README, short steps': short, 'README, full steps': install, 'tox': test_runs, **guides()}


class TestRequirements:

    def test_core_lists_every_package_that_it_imports(self):
        assert len(imported_by_core()) >= 18  # as many as on 23 Dec 2026
        own = {name for file in CORE_LISTS for name in listed(file)}
        assert imported_by_core() - own == set(BROUGHT_ALONG)
        for name, package in BROUGHT_ALONG.items():
            assert package in own and name in brought_by(package)

    def test_every_package_that_a_plugin_imports_is_listed(self):
        """By core or by the plugin itself, so that a change of one list shows who loses a package."""
        own, lists = {name for file in CORE_LISTS for name in listed(file)}, plugin_lists()
        packages = {(plugin, package) for plugin in PLUGINS for package in imported(files_of(plugin))}
        assert len(packages) >= 35  # as many as on 27 Dec 2026
        installed = {canonicalize_name(each) for names in importlib.metadata.packages_distributions().values() for each in names}
        at_hand = {plugin: own | set(lists.get(plugin, ())) for plugin in PLUGINS}
        assert {(plugin, name) for plugin, name in packages if name not in at_hand[plugin]} == set(BROUGHT_ALONG_FOR_PLUGINS)
        for (plugin, name), package in BROUGHT_ALONG_FOR_PLUGINS.items():
            assert package in at_hand[plugin], '%s loses %s, which came with %s' % (plugin, name, package)
            if package in installed:  # not every plugin's list is installed where the tests run
                assert name in brought_by(package)

    def test_core_lists_no_package_that_only_a_plugin_needs(self):
        own = {name for file in CORE_LISTS for name in listed(file)}
        plugins = {name: sorted(plugin for plugin, entries in plugin_lists().items() if name in entries) for name in own - imported_by_core()}
        assert {name: found for name, found in plugins.items() if found or name not in NOT_IMPORTED} == {}
        assert set(NOT_IMPORTED) <= set(plugins), 'an exception that is no longer needed'

    def test_the_report_for_a_support_request_names_only_listed_packages(self):
        named = {canonicalize_name(name) for name in PACKAGES}
        assert len(named) >= 25 and named <= {name for entries in (*map(listed, CORE_LISTS), *plugin_lists().values()) for name in entries}

    def test_every_package_has_one_version_that_fits_all_who_name_it(self):
        named = defaultdict(dict)
        for file in (*CORE_LISTS, 'requirements-dev.txt', *('plugins/%s/requirements.txt' % plugin for plugin in plugin_lists())):
            for name, entry in listed(file).items():
                named[name][file] = entry.specifier
        for way, text in ways_to_install().items():
            for entry in named_by(text)[1]:
                named[canonicalize_name(entry.name)][way] = entry.specifier
        several = {name: places for name, places in named.items() if len(places) > 1}
        assert len(several) >= 7  # as many as on 27 Dec 2026
        wrong = {}
        for name, places in several.items():
            exact = {spec.version for specifier in places.values() for spec in specifier if spec.operator == '=='}
            if len(exact) > 1 or any(not specifier.contains(Version(version), prereleases=True) for version in exact for specifier in places.values()):
                wrong[name] = {place: str(specifier) for place, specifier in places.items()}
        assert wrong == {}

    @pytest.mark.parametrize('way', ways_to_install())
    def test_the_steps_install_what_the_plugins_that_are_on_need(self, way):
        plugins = plugin_lists()
        needed = {(plugin, name) for plugin in ENABLED for name in plugins[plugin]}
        assert len(needed) >= 7 and set(LEFT_OUT) <= needed  # as many as on 24 Dec 2026
        lists, packages = named_by(ways_to_install()[way])
        found = {canonicalize_name(entry.name) for entry in packages}.union(*map(listed, lists))
        assert {(plugin, name) for plugin, name in needed - set(LEFT_OUT) if name not in found} == set()

    def test_an_operation_needs_no_package_that_the_steps_leave_out(self):
        """The data files of the plugins name the planners, parsers, requirements and obfuscators that an operation loads."""
        plugin_files()  # skips when the plugins are not checked out
        named = {module for path in ROOT.glob('plugins/*/data/**/*.yml')
                 for module in re.findall(r'\bmodule: *[\'"]?(plugins\.[\w.]+)', path.read_text(encoding='utf-8'))}
        assert len(named) >= 9  # the planners, parsers and requirements the plugins name on 24 Dec 2026
        needed = {(plugin_of(module), package): module for module in named for package in pip_names(packages_of(module))}
        assert {each: module for each, module in needed.items() if each in LEFT_OUT} == {}

    def test_every_list_that_the_steps_install_is_checked_for_known_faults(self):
        plugin_lists()
        lists = set().union(*(named_by(text)[0] for text in ways_to_install().values()))
        assert len(lists) >= 5 and len(guides()) >= 6
        checked = re.findall(r'pip-audit -r (\S+)', (ROOT / 'tox.ini').read_text())
        assert {name for name in lists if listed(name)} - set(checked) == set(NOT_CHECKED)
