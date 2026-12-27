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

"""An update that was done only in part is named, with the command that completes it, and nothing else is.

The parts are the plugins, the web pages that were built from them, and the Python packages. The plugins and their updates are
real Git repositories here, and the commands are those that the doctor and README.md name. The packages come from requirements.txt.
"""

import itertools
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from app.utility import doctor

ROOT = Path(doctor.__file__).resolve().parents[2]
KINDS = ('clone', 'package')  # a Git clone has the plugins as submodules, a source package lists them
PLUGINS = ('magma', 'one', 'two')
# What can have happened to a plugin -> whether it is old. Each one starts at the commit that the last version needed.
STATES = {
    'as it was': (lambda plugin: None, True),
    'own change': (lambda plugin: plugin.commit('own.txt'), True),
    'never fetched the needed commit': (lambda plugin: (shutil.rmtree(plugin.folder / '.git'), plugin.git('init', '-q'), plugin.commit('own.txt')), True),
    'updated': (lambda plugin: plugin.git('checkout', '-q', plugin.needed), False),
    'newer': (lambda plugin: plugin.git('checkout', '-q', 'main'), False),
    'updated, own change': (lambda plugin: (plugin.git('checkout', '-q', plugin.needed), plugin.commit('own.txt')), False),
    'without Git': (lambda plugin: shutil.rmtree(plugin.folder / '.git'), False),
    'not installed': (lambda plugin: (shutil.rmtree(plugin.folder), plugin.folder.mkdir()), False),
    'gone': (lambda plugin: shutil.rmtree(plugin.folder), False),
}


def _takes_too_long(command):
    raise subprocess.TimeoutExpired(command, 5)


def _does_not_start(command):
    raise OSError('Too many open files')


NO_ANSWERS = {
    'takes too long': _takes_too_long,
    'does not start': _does_not_start,
    'is stopped': lambda command: subprocess.CompletedProcess(command, -9, '', ''),
    'cannot be found by a script': lambda command: subprocess.CompletedProcess(command, 127, '', ''),
}


class Repository:
    def __init__(self, folder):
        self.folder, self.needed = folder, None

    def git(self, *command):
        return subprocess.run(['git', '-C', str(self.folder), *command], check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, *names):
        for name in names:
            path = self.folder / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text((path.read_text() if path.exists() else '') + 'line\n')
        self.git('add', '-A')
        self.git('commit', '-q', '-m', 'change')
        return self.git('rev-parse', 'HEAD')


class Installation:
    """Core at its new version, and the plugins as the last version had them."""

    def __init__(self, folder, kind):
        self.root, self.kind, self.plugins = folder / 'caldera', kind, {}
        core, pins = Repository(self.root), {}
        (self.root / 'plugins').mkdir(parents=True)
        if kind == 'clone':
            core.git('init', '-q')
        for name in PLUGINS:
            source = Repository(folder / 'source' / name)
            source.folder.mkdir(parents=True)
            source.git('init', '-q', '-b', 'main')
            old = source.commit('hook.py', 'gui/page.vue', 'src/page.vue', 'src/tests/page.test.js', 'index.html')
            needed = source.commit('src/page.vue', 'gui/page.vue')
            source.commit('later.txt')
            plugin = self.plugins[name] = Repository(self.root / 'plugins' / name)
            subprocess.run(['git', 'clone', '-q', str(source.folder), str(plugin.folder)], check=True)
            plugin.git('checkout', '-q', old)
            plugin.needed = pins[name] = needed
            if kind == 'clone':
                core.git('update-index', '--add', '--cacheinfo', '160000,%s,plugins/%s' % (needed, name))
                core.git('config', '-f', '.gitmodules', 'submodule.plugins/%s.path' % name, 'plugins/%s' % name)
                core.git('config', '-f', '.gitmodules', 'submodule.plugins/%s.url' % name, str(source.folder))
        if kind == 'package':
            lines = ['plugins/%s %s %s\n' % (name, pins[name], folder / 'source' / name) for name in PLUGINS]
            (self.root / doctor.PLUGIN_REVISIONS).write_text('# folder commit repository\n' + ''.join(lines))

    def old_plugins(self):
        """Those that the server names at its start."""
        named = [check for check in doctor.find_old_parts(self.root) if check.name == 'plugin-versions']
        return [name for name in PLUGINS if any(re.search(r'\b%s\b' % name, check.message) for check in named)]

    def follow(self, remedy):
        """Runs the command that the remedy has for this kind of installation."""
        if self.kind == 'clone':
            command, = re.findall(r'Git clone, run: (git .+?)\. ', remedy)
        else:
            [heading], readme = re.findall(r'see "(.+)" in README\.md', remedy), (ROOT / 'README.md').read_text()
            section = re.search(r'^### %s\n(.*?)^### ' % re.escape(heading), readme, re.MULTILINE | re.DOTALL)[1]
            command, = [block for block in re.findall(r'```Bash\n(.*?)```', section, re.DOTALL) if doctor.PLUGIN_REVISIONS in block]
        subprocess.run(['bash', '-c', command], cwd=self.root, check=True, capture_output=True)


@pytest.fixture
def make(tmp_path, monkeypatch):
    """Settings for Git of this test only. It lets a submodule come from a folder, and nothing depends on who runs the test."""
    settings = {'user.name': 'test', 'user.email': 'test@example.invalid', 'commit.gpgsign': 'false', 'protocol.file.allow': 'always'}
    for number, (name, value) in enumerate(settings.items()):
        monkeypatch.setenv('GIT_CONFIG_KEY_%d' % number, name)
        monkeypatch.setenv('GIT_CONFIG_VALUE_%d' % number, value)
    monkeypatch.setenv('GIT_CONFIG_COUNT', str(len(settings)))
    monkeypatch.setenv('GIT_CONFIG_GLOBAL', os.devnull)
    return lambda kind: Installation(tmp_path, kind)


@pytest.mark.skipif(not shutil.which('git'), reason='git is not installed')
@pytest.mark.parametrize('kind', KINDS)
class TestPlugins:
    @pytest.mark.parametrize('state', STATES)
    def test_only_an_old_one_is_named(self, make, kind, state):
        installation, (change, is_old) = make(kind), STATES[state]
        assert installation.old_plugins() == list(PLUGINS)
        change(installation.plugins['one'])
        assert installation.old_plugins() == [name for name in PLUGINS if name != 'one' or is_old]
        for name in ('magma', 'two'):
            installation.plugins[name].git('checkout', '-q', installation.plugins[name].needed)
        assert installation.old_plugins() == ['one'] * is_old

    def test_the_named_command_updates_them(self, make, kind):
        installation = make(kind)
        remedy, = [check.remedy for check in doctor.find_old_parts(installation.root)]
        installation.follow(remedy)
        assert doctor.find_old_parts(installation.root) == []
        assert doctor.check_plugin_revisions(installation.root).status == 'PASS'

    def test_a_plugin_of_somebody_else_is_not_named(self, make, kind):
        installation = make(kind)
        other = Repository(installation.root / 'plugins' / 'other')
        other.folder.mkdir()
        other.git('init', '-q')
        other.commit('hook.py')
        check = doctor.check_plugin_revisions(installation.root)
        assert check.status == 'FAIL' and 'other' not in check.message

    def test_the_folders_can_belong_to_another_user(self, make, kind, monkeypatch):
        installation = make(kind)
        monkeypatch.setenv('GIT_TEST_ASSUME_DIFFERENT_OWNER', '1')
        with pytest.raises(subprocess.CalledProcessError):
            installation.plugins['one'].git('rev-parse', 'HEAD')
        assert installation.old_plugins() == list(PLUGINS)

    def test_git_cannot_answer(self, make, kind, monkeypatch):
        """Then nobody is told that a plugin is old, and the doctor says that it cannot compare them."""
        installation = make(kind)
        monkeypatch.setenv('PATH', '')
        assert installation.old_plugins() == []
        assert doctor.check_plugin_revisions(installation.root).status == 'WARN'

    @staticmethod
    def _fail_at(monkeypatch, number, fault):
        """Let git not answer that question. Returns the list of all that it is asked."""
        run, asked = subprocess.run, []

        def ask(command, **options):
            asked.append(command)
            return NO_ANSWERS[fault](command) if len(asked) == number else run(command, **options)
        monkeypatch.setattr(subprocess, 'run', ask)
        return asked

    @pytest.mark.parametrize('fault', NO_ANSWERS)
    def test_git_does_not_answer_one_question(self, make, kind, monkeypatch, fault):
        """Whichever question it is, no right plugin is called old. The answer of git is no, or there is none."""
        installation = make(kind)
        for state, plugin in zip(('updated', 'newer', 'updated, own change'), installation.plugins.values()):
            STATES[state][0](plugin)
        assert doctor.check_plugin_revisions(installation.root).status == 'PASS'
        for number in itertools.count(1):
            with monkeypatch.context() as patch:
                asked = self._fail_at(patch, number, fault)
                check = doctor.check_plugin_revisions(installation.root)
            if len(asked) < number:
                break
            assert (check.status, 'Old' in check.message) == ('WARN', False), asked[-1]
        assert number > len(PLUGINS) + 2


def test_plugins_inside_another_repository(make, tmp_path):
    """Git would answer for the repository around a plugin that is none."""
    installation = make('package')
    for plugin in installation.plugins.values():
        shutil.rmtree(plugin.folder / '.git')
    around = Repository(tmp_path)
    around.git('init', '-q')
    around.commit('file')
    check = doctor.check_plugin_revisions(installation.root)
    assert check.status == 'WARN' and all(name in check.message for name in PLUGINS)


class Pages:
    """An installation with web pages, which the server has built."""

    def __init__(self, root):
        self.root = root
        for path in ('magma/index.html', 'magma/package.json', 'magma/src/App.vue', 'magma/src/views/View.vue', 'magma/src/tests/View.test.js',
                     'one/gui/views/one.vue', 'two/hook.py'):
            self.write(path)
        self.build()

    def write(self, path, text='text', seconds=0):
        """The time of the file is that many seconds after a first moment."""
        path = self.root / 'plugins' / path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        os.utime(path, (10 ** 9 + seconds,) * 2)

    def build(self, seconds=5, by_the_server=True):
        sources = doctor.read_page_sources(self.root)
        self.write('magma/src/plugins/one/views/one.vue', seconds=seconds - 1)
        self.write('magma/dist/index.html', seconds=seconds)
        note = self.root / doctor.PAGES_BUILT_FROM
        note.unlink(missing_ok=True)
        if by_the_server:
            note.write_text(json.dumps(sources))

    def copy_without_times(self):
        for number, path in enumerate(sorted(self.root.rglob('*'))):
            os.utime(path, (10 ** 9 + 100 + number,) * 2)

    def old(self):
        named = [check for check in doctor.find_old_parts(self.root) if check.name == 'web-ui']
        assert all('--build' in check.remedy for check in named)
        return sorted(name for name in ('magma', 'one', 'two', 'three') if any(re.search(r'\b%s\b' % name, check.message.lower()) for check in named))


# What can happen after the server has built the pages -> the plugins whose pages are old
AFTER_A_BUILD = {
    'nothing': (lambda pages: None, []),
    'copied without the times': (Pages.copy_without_times, []),
    'magma updated': (lambda pages: pages.write('magma/src/App.vue', 'new', 10), ['magma']),
    'magma updated with the times of its files': (lambda pages: pages.write('magma/src/App.vue', 'new', 1), ['magma']),
    'magma has one more file': (lambda pages: pages.write('magma/src/new.js', 'new'), ['magma']),
    'magma has renamed a file': (lambda pages: (pages.root / 'plugins/magma/src/App.vue').rename(pages.root / 'plugins/magma/src/Aqq.vue'), ['magma']),
    'magma has one file less': (lambda pages: (pages.root / 'plugins/magma/src/views/View.vue').unlink(), ['magma']),
    'magma needs another library': (lambda pages: pages.write('magma/package.json', 'new'), ['magma']),
    'magma needs another version of a library': (lambda pages: pages.write('magma/package-lock.json', 'new'), ['magma']),
    **{'magma is built with another %s' % name: (lambda pages, name=name: pages.write('magma/' + name, 'new'), ['magma'])
       for name in ('index.html', 'prebundle.js', 'vite.config.js')},
    'the page of a plugin updated': (lambda pages: pages.write('one/gui/views/one.vue', 'new', 10), ['one']),
    'the program of a plugin updated': (lambda pages: pages.write('one/hook.py', 'new', 10), []),
    'a plugin added': (lambda pages: pages.write('three/gui/views/three.vue', 'new', 10), []),
    'a plugin removed': (lambda pages: shutil.rmtree(pages.root / 'plugins/one'), []),
    'a test of magma updated': (lambda pages: pages.write('magma/src/tests/View.test.js', 'new', 10), []),
    'opened in Finder': (lambda pages: (pages.build(by_the_server=False), pages.write('magma/src/.DS_Store', 'new', 10),
                                        pages.write('magma/src/plugins/.DS_Store', 'new', 10)), []),
    'the packages of npm installed': (lambda pages: pages.write('magma/node_modules/one/index.js', 'new', 10), []),
    'built by hand': (lambda pages: pages.build(20, by_the_server=False), []),
    'updated and built by hand': (lambda pages: (pages.write('magma/src/App.vue', 'new', 10), pages.build(20, by_the_server=False)), []),
    'updated and built again': (lambda pages: (pages.write('magma/src/App.vue', 'new', 10), pages.build(20)), []),
    'built by hand, then updated': (lambda pages: (pages.build(20, by_the_server=False), pages.write('magma/src/App.vue', 'new', 30)), ['magma']),
    'pages of an earlier build brought back': (lambda pages: (pages.build(20, by_the_server=False), pages.write('magma/dist/index.html', 'old', 5)), ['magma']),
    'no pages': (lambda pages: shutil.rmtree(pages.root / 'plugins/magma/dist'), []),
}


class TestWebPages:
    @pytest.mark.parametrize('what', AFTER_A_BUILD)
    def test_only_old_ones_are_named(self, tmp_path, what):
        pages, (change, old) = Pages(tmp_path), AFTER_A_BUILD[what]
        change(pages)
        assert pages.old() == old
        pages.build(40)
        assert pages.old() == []

    @pytest.mark.parametrize('note', ['', '{', '[]', 'null', '"text"', '\0'])
    def test_a_note_that_says_nothing(self, tmp_path, note):
        """Then the times decide, as for the pages of an older version, which wrote none."""
        pages = Pages(tmp_path)
        (tmp_path / doctor.PAGES_BUILT_FROM).write_text(note)
        assert pages.old() == []
        pages.write('magma/src/App.vue', 'new', 10)
        assert pages.old() == ['magma']

    @pytest.mark.skipif(not (ROOT / doctor.MAGMA / 'package.json').exists(), reason='the magma plugin is not installed')
    def test_what_the_build_reads_is_known(self):
        """The programs that its command names, and the files that vite reads in the first folder."""
        folder = ROOT / doctor.MAGMA
        command = json.loads((folder / 'package.json').read_text())['scripts']['build']
        names = {*re.findall(r'[\w.-]+\.[cm]?[jt]s\b', command), 'index.html', 'package.json', 'package-lock.json'}
        names.update(path.name for pattern in ('vite.config.*', 'postcss.config.*', '.env*') for path in folder.glob(pattern))
        assert len(names) >= 5
        assert names <= {str(path.relative_to(folder)) for path in doctor.find_page_sources(ROOT)[folder.name]}

    def test_the_development_server_has_its_own_pages(self, tmp_path):
        Pages(tmp_path).write('magma/src/App.vue', 'new')
        assert len(doctor.find_old_parts(tmp_path)) == 1 and doctor.find_old_parts(tmp_path, with_pages=False) == []


def _requirements():
    """Each package that requirements.txt names, with its operator and version."""
    lines = (ROOT / 'requirements.txt').read_text().splitlines()
    return {name: (operator, version) for name, operator, version in re.findall(r'^([\w.-]+)([=~<>]=?)([\w.]+)$', '\n'.join(lines), re.MULTILINE)}


REQUIREMENTS = _requirements()


def _just_below(version):
    numbers = [int(number) for number in re.findall(r'\d+', version)[:3]]
    last = max(place for place, number in enumerate(numbers) if number)
    return '.'.join(map(str, [*numbers[:last], numbers[last] - 1, 99]))


class TestPythonPackages:
    @staticmethod
    def _named(monkeypatch, tmp_path, versions):
        """The remarks about the packages, if these have the given versions and all others the required one."""
        def version(name):
            if versions.get(name, '') is None:
                raise doctor.metadata.PackageNotFoundError(name)
            return versions.get(name, REQUIREMENTS[name][1])

        shutil.copy(ROOT / 'requirements.txt', tmp_path)
        monkeypatch.setattr(doctor.metadata, 'version', version)
        return doctor.find_old_parts(tmp_path)

    def test_the_packages_are_found(self, monkeypatch, tmp_path):
        assert len(REQUIREMENTS) >= 19 and 'asyncssh' in REQUIREMENTS
        assert self._named(monkeypatch, tmp_path, {}) == []

    @pytest.mark.parametrize('package', REQUIREMENTS)
    def test_only_an_old_or_missing_one_is_named(self, monkeypatch, tmp_path, package):
        needed = REQUIREMENTS[package][1]
        major = int(re.match(r'\d+', needed)[0])
        for version in ('0.0.1', _just_below(needed), None):
            check, = self._named(monkeypatch, tmp_path, {package: version})
            assert package in check.message and (version or 'not installed') in check.message
            assert not [other for other in REQUIREMENTS if other != package and re.search(r'(?<![\w-])%s(?![\w-])' % re.escape(other), check.message)]
            assert check.remedy.endswith('pip install -r requirements.txt')
        for version in ('%d.0' % (major + 1), needed + '.post1', needed + '+local'):
            assert self._named(monkeypatch, tmp_path, {package: version}) == []

    def test_all_are_named_together(self, monkeypatch, tmp_path):
        check, = self._named(monkeypatch, tmp_path, dict.fromkeys(REQUIREMENTS, '0.0.1'))
        assert [package for package in REQUIREMENTS if package not in check.message] == []


def test_a_new_folder_has_no_old_parts(tmp_path):
    assert doctor.find_old_parts(tmp_path) == []


@pytest.mark.skipif(not shutil.which('git'), reason='git is not installed')
def test_the_doctor_reports_old_parts_too(make):
    """With the same words, and as a failure. It has one line for each package."""
    installation = make('package')
    Pages(installation.root).write('magma/src/App.vue', 'new')
    (installation.root / 'requirements.txt').write_text('PyYAML==9999\n')
    packages, *others = doctor.find_old_parts(installation.root)
    assert [check.name for check in others] == ['plugin-versions', 'web-ui']
    checks = doctor.diagnose(installation.root)
    assert [check for check in others if check not in checks] == []
    line, = [check for check in checks if check.name == 'requirements.txt:1']
    assert line.status == 'FAIL' and line.message in packages.message
