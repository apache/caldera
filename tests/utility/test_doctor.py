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
"""Installation diagnostics, including execution without site-packages.

These tests also run with ``python -m unittest discover -s tests/utility
-p test_doctor.py``, independently of the server-dependent pytest conftest.
"""

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

from app.utility import config_validator, doctor


class TestDoctor(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        for directory in ('conf', 'data/results', 'data/payloads', 'plugins/magma/dist', 'plugins/stockpile'):
            (self.root / directory).mkdir(parents=True, exist_ok=True)
        self.write('requirements.txt', 'example==1.0\n')
        self.write('conf/default.yml', yaml.safe_dump(self.valid_config()))
        self.write('conf/local.yml', yaml.safe_dump(self.valid_config(api_key_red='SECRET_MUST_NOT_APPEAR')))
        self.write('plugins/magma/hook.py', 'raise AssertionError("doctor must not import plugins")\n')
        self.write('plugins/stockpile/hook.py', '')
        self.write('plugins/magma/dist/index.html', '<html></html>')
        self.enterContext(patch.object(doctor.platform, 'system', return_value='Linux'))
        self.enterContext(patch.object(doctor.metadata, 'version', return_value='1.0'))
        self.enterContext(patch.object(doctor, 'check_tool', side_effect=lambda name, *args: doctor.Check(name, 'PASS', 'Available.')))

    def write(self, relative, content):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding='utf-8')
        return path

    def valid_config(self, **overrides):
        """A configuration carrying every required setting, so only the overridden part is under test.

        The required names come from the validator, not a copy, so a new required setting is covered
        here as soon as it is added there.
        """
        config = {field: 'placeholder' for field in config_validator.REQUIRED_FIELDS}
        config['plugins'] = ['stockpile']  # doctor checks plugins is a list of plugin directory names
        config.update(overrides)
        return config

    def failures(self, checks):
        # No check may report a pass beside its own failure: a diagnosis that lists the same check
        # name as both PASS and FAIL contradicts itself. The names are taken from the checks at run
        # time, never a fixed list, so this holds for every check doctor emits. Enforced here, in the
        # helper almost every doctor test reads failures through, so each of them proves it rather
        # than only the one case that first found the fault.
        passed = {c.name for c in checks if c.status == 'PASS'}
        failed = {c.name for c in checks if c.status == 'FAIL'}
        conflicting = passed & failed
        self.assertEqual(conflicting, set(), f'checks both passed and failed: {sorted(conflicting)}')
        return [c for c in checks if c.status == 'FAIL']

    def run_main(self, *args):
        stream = io.StringIO()
        with patch.object(doctor, 'ROOT', self.root), contextlib.redirect_stdout(stream):
            code = doctor.main(list(args))
        return code, stream.getvalue()

    def test_healthy_installation_without_importing_plugins(self):
        self.assertEqual(self.failures(doctor.diagnose(self.root)), [])
        code, output = self.run_main()
        self.assertEqual(code, 0)
        self.assertIn('0 failed', output)
        self.assertNotIn('SECRET_MUST_NOT_APPEAR', output)

    def test_json_failure_has_actionable_remedy_and_exit_code(self):
        (self.root / 'plugins/stockpile/hook.py').unlink()
        code, output = self.run_main('--json')
        report = json.loads(output)
        failed = self.failures([doctor.Check(**c) for c in report['checks']])
        self.assertEqual(code, 1)
        self.assertEqual(report['summary']['FAIL'], 1)
        self.assertEqual(failed[0].name, 'plugin:stockpile')
        self.assertIn('git submodule update', failed[0].remedy)

    def test_default_fallback_does_not_create_files(self):
        (self.root / 'conf/local.yml').unlink()
        before = {p.relative_to(self.root): p.read_bytes() for p in self.root.rglob('*') if p.is_file()}
        checks = doctor.diagnose(self.root)
        after = {p.relative_to(self.root): p.read_bytes() for p in self.root.rglob('*') if p.is_file()}
        self.assertEqual(before, after)
        self.assertEqual(self.failures(checks), [])
        self.assertTrue(any(c.name == 'configuration' and c.status == 'WARN' for c in checks))

    def test_custom_environment_does_not_fall_back(self):
        checks = doctor.diagnose(self.root, 'missing')
        self.assertTrue(any(c.name == 'configuration' for c in self.failures(checks)))

    def test_explicit_environment_is_used(self):
        self.write('conf/exercise.yml', yaml.safe_dump(self.valid_config(plugins=['missing_plugin'])))
        checks = doctor.diagnose(self.root, 'exercise')
        self.assertEqual([c.status for c in checks if c.name == 'plugin:missing_plugin'], ['WARN'])
        self.assertEqual(self.failures(checks), [])

    def test_yaml_errors_do_not_disclose_secrets(self):
        self.write('conf/local.yml', 'api_key_red: [SECRET_MUST_NOT_APPEAR\n')
        for args in ((), ('--json',)):
            with self.subTest(args=args):
                code, output = self.run_main(*args)
                self.assertEqual(code, 1)
                self.assertNotIn('SECRET_MUST_NOT_APPEAR', output)
                self.assertIn('configuration', output)

    def test_impossible_dates_and_deep_nesting_are_reported(self):
        for value in ('review_date: 2025-02-30\n', 'custom: ' + '[' * 5000 + ']' * 5000 + '\n'):
            with self.subTest(value=value[:30]):
                self.write('conf/local.yml', 'plugins: [stockpile]\n' + value)
                self.assertEqual([c.name for c in self.failures(doctor.diagnose(self.root))], ['configuration'])

    def test_explicit_tags_which_do_not_fit_are_reported(self):
        for value in ('!!bool word', '!!int ""', '!!timestamp word'):
            with self.subTest(value=value):
                self.write('conf/local.yml', f'plugins: [stockpile]\ncustom: {value}\n')
                self.assertEqual([c.name for c in self.failures(doctor.diagnose(self.root))], ['configuration'])

    def test_invalid_plugin_lists_are_reported(self):
        for value in ('null', 'stockpile', '[null]', '[true]', '[../outside]', '{}'):
            with self.subTest(value=value):
                self.write('conf/local.yml', f'plugins: {value}\n')
                self.assertTrue(any(c.name == 'configuration' for c in self.failures(doctor.diagnose(self.root))))

    def test_non_mapping_config_is_reported(self):
        self.write('conf/local.yml', '- stockpile\n')
        self.assertTrue(any(c.name == 'configuration' for c in self.failures(doctor.diagnose(self.root))))

    def test_missing_package_is_reported(self):
        doctor.metadata.version.side_effect = doctor.metadata.PackageNotFoundError('example')
        checks = doctor.check_requirements(self.root / 'requirements.txt', self.root)
        self.assertEqual(checks[0].status, 'FAIL')
        self.assertIn('example is not installed', checks[0].message)

    def test_incompatible_package_is_reported(self):
        doctor.metadata.version.return_value = '2.0'
        checks = doctor.check_requirements(self.root / 'requirements.txt', self.root)
        self.assertEqual(checks[0].status, 'FAIL')
        self.assertIn('does not satisfy ==1.0', checks[0].message)

    def test_comments_markers_and_compatible_versions(self):
        self.write('requirements.txt', '# comment\nexample~=1.0  # inline comment\nmissing; python_version < "0"\n')
        checks = doctor.check_requirements(self.root / 'requirements.txt', self.root)
        self.assertEqual([c.status for c in checks], ['PASS'])
        doctor.metadata.version.assert_called_once_with('example')

    def test_installed_prerelease_is_checked_against_version_bounds(self):
        self.write('requirements.txt', 'example>=1.0\n')
        doctor.metadata.version.return_value = '2.0a1'
        checks = doctor.check_requirements(self.root / 'requirements.txt', self.root)
        self.assertEqual(checks[0].status, 'PASS')

    def test_unreadable_or_invalid_package_metadata_is_reported(self):
        for value in (None, 'invalid-version', OSError('metadata unreadable')):
            with self.subTest(value=value):
                doctor.metadata.version.side_effect = value if isinstance(value, Exception) else None
                doctor.metadata.version.return_value = value
                checks = doctor.check_requirements(self.root / 'requirements.txt', self.root)
                self.assertEqual(checks[0].status, 'FAIL')

    def test_warnings_do_not_change_success_exit_code(self):
        (self.root / 'conf/local.yml').unlink()
        code, output = self.run_main('--json')
        self.assertEqual(code, 0)
        self.assertGreater(json.loads(output)['summary']['WARN'], 0)

    def test_pip_options_urls_and_extras_are_not_silently_accepted(self):
        self.write('requirements.txt', '-r other.txt\nexample @ https://example.invalid/package\nexample[extra]==1.0\n')
        checks = doctor.check_requirements(self.root / 'requirements.txt', self.root)
        self.assertEqual([c.status for c in checks], ['WARN', 'WARN', 'WARN'])
        doctor.metadata.version.assert_not_called()

    def test_missing_requirements_file_is_reported(self):
        checks = doctor.check_requirements(self.root / 'missing.txt', self.root)
        self.assertEqual(checks[0].status, 'FAIL')

    def test_missing_packaging_does_not_crash(self):
        with patch.dict(sys.modules, {'packaging.requirements': None}):
            checks = doctor.check_requirements(self.root / 'requirements.txt', self.root)
        self.assertEqual(checks[0].status, 'FAIL')
        self.assertIn('packaging is not installed', checks[0].message)

    def test_missing_yaml_does_not_crash(self):
        with patch.dict(sys.modules, {'yaml': None}):
            config, checks = doctor.load_config(self.root, 'local')
        self.assertIsNone(config)
        self.assertEqual(checks[-1].status, 'FAIL')
        self.assertIn('PyYAML is not installed', checks[-1].message)

    def test_enabled_plugin_requirements_are_warnings(self):
        self.write('plugins/stockpile/requirements.txt', 'plugin_dependency==2.0\n')
        checks = doctor.diagnose(self.root)
        self.assertEqual(self.failures(checks), [])
        self.assertTrue(any(c.name.startswith('plugins/stockpile/requirements.txt') and c.status == 'WARN' for c in checks))

    def test_disabled_plugin_requirements_are_optional(self):
        self.write('plugins/custom/hook.py', '')
        self.write('plugins/custom/requirements.txt', 'plugin_dependency==2.0\n')
        checks = doctor.diagnose(self.root)
        self.assertEqual(self.failures(checks), [])
        self.assertTrue(any(c.name.startswith('plugins/custom/requirements.txt') and c.status == 'WARN' for c in checks))

    def test_uninitialized_disabled_plugin_is_still_reported(self):
        (self.root / 'plugins/disabled').mkdir()
        self.assertTrue(any(c.name == 'plugin:disabled' for c in self.failures(doctor.diagnose(self.root))))

    def test_stray_entries_which_stop_the_server_are_reported(self):
        self.write('plugins/notes.txt', '')
        (self.root / 'plugins/__pycache__').mkdir()
        self.write('plugins/.hidden', '')
        failed = self.failures(doctor.diagnose(self.root))
        self.assertEqual([c.name for c in failed], ['plugin:__pycache__', 'plugin:notes.txt'])
        for check in failed:
            self.assertIn('Move or remove', check.remedy)

    def test_broken_link_in_plugins_is_a_failure(self):
        link = self.root / 'plugins/mine'
        try:
            link.symlink_to(self.root / 'gone', target_is_directory=True)
        except OSError:
            self.skipTest('symbolic links are not available')
        failed = self.failures(doctor.diagnose(self.root))
        self.assertEqual([c.name for c in failed], ['plugin:mine'])
        self.assertIn('Move or remove', failed[0].remedy)

    @unittest.skipIf(os.name == 'nt' or getattr(os, 'geteuid', lambda: 0)() == 0, 'needs POSIX permissions and a non-root user')
    def test_directories_without_access_are_reported(self):
        self.write('plugins/stockpile/requirements.txt', 'example==1.0\n')
        # When plugins/ itself cannot be searched, its entries cannot be read; each is reported as
        # unreadable rather than absent (see test_unreadable_plugin_entry_is_not_reported_absent).
        for directory, expected in (('conf', {'configuration', 'conf'}),
                                    ('data', {'data', 'data/results', 'data/payloads'}),
                                    ('plugins', {'plugins', 'plugin:magma', 'plugin:stockpile'}),
                                    ('plugins/stockpile', {'plugin:stockpile'})):
            path = self.root / directory
            with self.subTest(directory=directory):
                path.chmod(0)
                try:
                    failed = self.failures(doctor.diagnose(self.root))
                finally:
                    path.chmod(0o700)
                self.assertEqual({c.name for c in failed}, expected)

    def test_ldap_requirements_are_checked_when_selected(self):
        self.write('conf/local.yml', yaml.safe_dump(self.valid_config(ldap={'server': 'ldap.example.invalid'})))
        self.write('requirements-ldap.txt', 'ldap3==2.0\n')
        checks = doctor.diagnose(self.root)
        self.assertEqual(self.failures(checks), [])
        self.assertTrue(any(c.name.startswith('requirements-ldap.txt') and c.status == 'WARN' for c in checks))

    def test_missing_ui_checks_build_tools_and_is_a_warning(self):
        (self.root / 'plugins/magma/dist/index.html').unlink()
        checks = doctor.diagnose(self.root)
        self.assertEqual(self.failures(checks), [])
        self.assertEqual([c.status for c in checks if c.name == 'web-ui'], ['WARN'])
        self.assertEqual(self.run_main()[0], 0)
        self.assertIn('Node.js', [c.name for c in checks])
        self.assertIn('npm', [c.name for c in checks])

    def test_prebuilt_ui_does_not_require_node_or_npm(self):
        checks = doctor.diagnose(self.root)
        self.assertNotIn('Node.js', [c.name for c in checks])
        self.assertNotIn('npm', [c.name for c in checks])

    def test_unwritable_directory_is_reported_without_write_probe(self):
        with patch.object(doctor.os, 'access', return_value=False):
            checks = doctor.diagnose(self.root)
        self.assertTrue(any(c.name == 'data/results' for c in self.failures(checks)))

    def test_unsupported_python_is_reported(self):
        with patch.object(doctor.sys, 'version_info', (3, 10)):
            names = [c.name for c in self.failures(doctor.diagnose(self.root))]
        self.assertIn('python', names)

    def test_a_system_that_is_not_fully_tested_is_a_warning(self):
        for system, status in (('Linux', 'PASS'), ('Darwin', 'PASS'), ('Windows', 'WARN'), ('', 'WARN')):
            with self.subTest(system=system), patch.object(doctor.platform, 'system', return_value=system):
                check = next(c for c in doctor.diagnose(self.root) if c.name == 'platform')
            self.assertEqual((check.status, 'not fully tested' in check.message), (status, status == 'WARN'))

    def test_environment_path_is_rejected(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as raised:
            doctor.main(['-E', '../outside'])
        self.assertEqual(raised.exception.code, 2)

    def test_standalone_execution_without_dependencies_or_server_imports(self):
        result = subprocess.run([sys.executable, '-I', '-S', '-B', str(Path(doctor.__file__)), '--json'],
                                cwd=self.root, capture_output=True, text=True, timeout=30, check=False)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(result.stderr, '')
        report = json.loads(result.stdout)
        self.assertGreater(report['summary']['FAIL'], 0)
        self.assertTrue(any('packaging is not installed' in c['message'] for c in report['checks']))

    # Repair (1): a configuration missing required settings must FAIL, not PASS.

    def test_config_missing_required_settings_is_a_failure(self):
        # The bug's own example: a file with only host and port used to PASS.
        self.write('conf/local.yml', yaml.safe_dump({'host': '0.0.0.0', 'port': 8888}))
        config_fails = [c for c in self.failures(doctor.diagnose(self.root)) if c.name == 'configuration']
        self.assertTrue(config_fails)
        self.assertIn('Required settings are missing', config_fails[0].message)

    def test_every_required_setting_is_checked(self):
        # Type test for repair (1): the subjects are the required settings the validator defines, read
        # at run time, not a copy here. Omitting any one must fail the configuration check, and no check
        # may report a pass beside its own failure.
        required = config_validator.REQUIRED_FIELDS
        self.assertGreaterEqual(len(required), 8)  # floor; lower only with a written reason
        self.write('conf/local.yml', yaml.safe_dump(self.valid_config()))
        self.assertFalse([c for c in self.failures(doctor.diagnose(self.root)) if c.name == 'configuration'])
        for field in required:
            with self.subTest(field=field):
                reduced = self.valid_config()
                reduced.pop(field)
                self.write('conf/local.yml', yaml.safe_dump(reduced))
                config_fails = [c for c in self.failures(doctor.diagnose(self.root)) if c.name == 'configuration']
                self.assertTrue(config_fails, f'omitting {field} must fail the configuration check')
                self.assertIn(field, config_fails[0].message)

    @unittest.skipIf(os.name == 'nt' or getattr(os, 'geteuid', lambda: 0)() == 0, 'needs POSIX permissions and a non-root user')
    def test_unreadable_configuration_does_not_also_pass(self):
        # The pass-beside-fail guard in failures() has to hold for failing paths other than a missing
        # setting. A configuration file that cannot be read must fail the configuration check without
        # any check also passing under that name; passing the result through failures() proves it.
        config_path = self.root / 'conf/local.yml'
        config_path.chmod(0)
        try:
            if os.access(config_path, os.R_OK):
                self.skipTest('this filesystem does not enforce file read permission')
            checks = doctor.diagnose(self.root)
        finally:
            config_path.chmod(0o600)
        config_fails = [c for c in self.failures(checks) if c.name == 'configuration']
        self.assertTrue(config_fails, 'an unreadable configuration must fail the configuration check')
        self.assertIn('Cannot read', config_fails[0].message)

    # Repair (2): a plugin that cannot be read is not the same as a plugin that is absent.

    @unittest.skipIf(os.name == 'nt' or getattr(os, 'geteuid', lambda: 0)() == 0, 'needs POSIX permissions and a non-root user')
    def test_unreadable_plugin_entry_is_not_reported_absent(self):
        plugins = self.root / 'plugins'
        target = plugins / 'stockpile'
        plugins.chmod(0o400)  # listable but not searchable: an entry exists but cannot be stat'd
        try:
            if self._entry_is_statable(target):
                self.skipTest('this filesystem does not enforce directory search permission')
            unreadable = doctor.check_plugin(target, enabled=True)
        finally:
            plugins.chmod(0o700)
        self.assertEqual(unreadable.status, 'FAIL')
        self.assertNotIn('absent', unreadable.message)  # the bug called this absent
        self.assertIn('permission', unreadable.message.lower())
        absent = doctor.check_plugin(plugins / 'not_installed', enabled=True)
        self.assertEqual(absent.status, 'WARN')
        self.assertIn('absent', absent.message)

    @unittest.skipIf(os.name == 'nt' or getattr(os, 'geteuid', lambda: 0)() == 0, 'needs POSIX permissions and a non-root user')
    def test_unreadable_entries_are_never_reported_absent(self):
        # Type test for repair (2): the subjects are every entry found in plugins/ at run time. None of
        # them, when unreadable, may be reported as absent.
        plugins = self.root / 'plugins'
        for name in ('access', 'compass', 'manx', 'response', 'training'):
            self.write(f'plugins/{name}/hook.py', '')
        discovered = sorted(p.name for p in plugins.iterdir() if not p.name.startswith('.'))
        self.assertGreaterEqual(len(discovered), 5)  # floor: the entries found on disk
        plugins.chmod(0o400)
        try:
            if self._entry_is_statable(plugins / discovered[0]):
                self.skipTest('this filesystem does not enforce directory search permission')
            results = {name: doctor.check_plugin(plugins / name, enabled=True) for name in discovered}
        finally:
            plugins.chmod(0o700)
        for name, check in results.items():
            with self.subTest(plugin=name):
                self.assertEqual(check.status, 'FAIL')
                self.assertNotIn('absent', check.message)
                self.assertIn('permission', check.message.lower())
        missing = doctor.check_plugin(plugins / 'not_installed', enabled=True)
        self.assertEqual(missing.status, 'WARN')
        self.assertIn('absent', missing.message)

    @staticmethod
    def _entry_is_statable(path):
        try:
            os.lstat(path)
            return True
        except OSError:
            return False


class TestToolProbe(unittest.TestCase):
    def test_missing_tool(self):
        with patch.object(doctor.shutil, 'which', return_value=None):
            check = doctor.check_tool('Go', ['go', 'version'], 'Install Go.')
        self.assertEqual(check.status, 'WARN')

    def test_timeout_os_error_and_invalid_output(self):
        failures = (subprocess.TimeoutExpired('go', 5), OSError('unavailable'),
                    subprocess.CompletedProcess([], 1, 'go1.24.0', ''),
                    subprocess.CompletedProcess([], 0, 'unexpected output', ''))
        for failure in failures:
            with self.subTest(failure=failure), patch.object(doctor.shutil, 'which', return_value='/usr/bin/go'):
                kwargs = {'side_effect': failure} if isinstance(failure, Exception) else {'return_value': failure}
                with patch.object(doctor.subprocess, 'run', **kwargs):
                    check = doctor.check_tool('Go', ['go', 'version'], 'Install Go.')
                self.assertEqual(check.status, 'WARN')

    def test_version_probe_has_timeout_and_does_not_print_raw_output(self):
        result = subprocess.CompletedProcess([], 0, 'go version go1.24.0 linux/amd64\nSECRET_MUST_NOT_APPEAR', '')
        with patch.object(doctor.shutil, 'which', return_value='/usr/bin/go'), patch.object(doctor.subprocess, 'run', return_value=result) as run:
            check = doctor.check_tool('Go', ['go', 'version'], 'Install Go.')
        self.assertEqual(check.status, 'PASS')
        self.assertIn('1.24.0', check.message)
        self.assertNotIn('SECRET_MUST_NOT_APPEAR', check.message)
        self.assertEqual(run.call_args.args[0], ['/usr/bin/go', 'version'])
        self.assertEqual(run.call_args.kwargs['timeout'], 5)
        self.assertNotIn('shell', run.call_args.kwargs)
