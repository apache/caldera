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
"""Runtime compatibility checks for the standalone installation doctor."""
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.utility import doctor


class TestRuntimeVersions(unittest.TestCase):
    def test_node_vite_boundaries(self):
        for version, expected in [('20.18.9', False), ('20.19.0', True), ('20.20.0', True),
                                  ('21.0.0', False), ('22.11.9', False), ('22.12.0', True), ('24.0.0', True)]:
            with self.subTest(version=version):
                self.assertIs(doctor.version_satisfies(version, '^20.19.0 || >=22.12.0'), expected)

    def test_comparators_and_caret_zero_major(self):
        for version, constraint, expected in [('1.24.0', '>=1.24', True), ('1.23.9', '>=1.24.0', False),
                                              ('22.12.0', '>=22.0.0 <23.0.0', True), ('23.0.0', '>=22.0.0 <23.0.0', False),
                                              ('0.3.0', '^0.2.0', False), ('0.2.9', '^0.2.0', True),
                                              ('0.0.2', '^0.0.1', False), ('1.2.0', '=1.2.0', True)]:
            with self.subTest(version=version, constraint=constraint):
                self.assertIs(doctor.version_satisfies(version, constraint), expected)

    def test_unknown_syntax_never_silently_passes(self):
        for constraint in ['', '*', '>=20', '20.x', '^0.0', '~20.1.0', '>=20.0.0 || *', '>=20.0.0 ||',
                           '>20.19', '<=20.19', '=20.19', '20.19']:
            with self.subTest(constraint=constraint):
                self.assertIsNone(doctor.version_satisfies('24.0.0', constraint))

    def test_constraints_follow_checkout_metadata(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.assertEqual(doctor.node_constraints(root), [None, None])
            self.assertEqual(doctor.go_constraints(root), [None])
            magma = root / 'plugins/magma'
            magma.mkdir(parents=True)
            (magma / 'package.json').write_text(json.dumps({'engines': {'node': '>=24.0.0'}}))
            lock = {'packages': {'node_modules/vite': {'engines': {'node': '^20.19.0 || >=22.12.0'}}}}
            (magma / 'package-lock.json').write_text(json.dumps(lock))
            self.assertEqual(doctor.node_constraints(root), ['^20.19.0 || >=22.12.0', '>=24.0.0'])
            gocat = root / 'plugins/sandcat/gocat'
            gocat.mkdir(parents=True)
            (gocat / 'go.mod').write_text('module example\n\ngo 1.25.0\ntoolchain go1.25.4\n')
            self.assertEqual(doctor.go_constraints(root), ['>=1.25.0'])
            (magma / 'package-lock.json').write_text('[]')
            self.assertEqual(doctor.node_constraints(root), [None, '>=24.0.0'])
            (magma / 'package.json').write_text('{}')
            self.assertEqual(doctor.node_constraints(root), [None])

    def probe(self, name, output, constraints=()):
        result = subprocess.CompletedProcess([], 0, output, '')
        command = ['go', 'version'] if name == 'Go' else ['node', '--version']
        with patch.object(doctor.shutil, 'which', return_value='/usr/bin/tool'), patch.object(doctor.subprocess, 'run', return_value=result) as run:
            check = doctor.check_tool(name, command, 'Install compatible runtime.', constraints)
        return check, run.call_args.kwargs

    def test_unsuitable_version_is_a_warning_because_the_server_starts_without_it(self):
        for name, output, constraint in [('Node.js', 'v22.11.0\n', '^20.19.0 || >=22.12.0'),
                                         ('Go', 'go version go1.23.9 linux/amd64\n', '>=1.24.0')]:
            with self.subTest(name=name):
                check, _ = self.probe(name, output, [constraint])
                self.assertEqual(check.status, 'WARN')
                self.assertIn(f'does not satisfy {constraint}.', check.message)

    def test_suitable_versions_pass(self):
        for name, output, constraint in [('Node.js', 'v24.0.0\n', '>=22.12.0'),
                                         ('Go', 'go version go1.24.0 linux/amd64\n', '>=1.24.0')]:
            with self.subTest(name=name):
                self.assertEqual(self.probe(name, output, [constraint])[0].status, 'PASS')

    def test_unmet_range_is_named_even_when_another_cannot_be_checked(self):
        for unknown in ('20.x', None):
            for constraints in ([unknown, '>=24.0.0'], ['>=24.0.0', unknown]):
                with self.subTest(constraints=constraints):
                    check, _ = self.probe('Node.js', 'v22.12.0\n', constraints)
                    self.assertEqual(check.status, 'WARN')
                    self.assertIn('does not satisfy >=24.0.0.', check.message)

    def test_unchecked_range_or_prerelease_never_passes(self):
        for output, constraints in [('v24.0.0\n', [None]), ('v24.0.0\n', ['>=22.12.0', None]), ('v24.0.0\n', ['>=22.12.0', '20.x']),
                                    ('v24.0.0-rc.1\n', ['>=22.12.0'])]:
            with self.subTest(output=output, constraints=constraints):
                check, _ = self.probe('Node.js', output, constraints)
                self.assertEqual(check.status, 'WARN')
                self.assertNotIn('does not satisfy', check.message)

    def test_go_probe_uses_the_local_toolchain(self):
        _, kwargs = self.probe('Go', 'go version go1.24.0 linux/amd64\n')
        self.assertEqual(kwargs['env']['GOTOOLCHAIN'], 'local')
