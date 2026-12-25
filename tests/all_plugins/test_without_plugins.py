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

"""The tests of this folder where the plugins are not checked out, as in the source release and in a clone without submodules."""

import re
import subprocess
import sys
from pathlib import Path

from tests.all_plugins.plugin_files import PLUGINS, ROOT, plugin_files


class TestWithoutPlugins:

    def test_no_test_of_this_folder_fails(self, tmp_path):
        """What needs a plugin is skipped. The copy has everything of core and an empty folder for each plugin. This file is left out there:
        it would start itself again."""
        plugin_files()  # skips when the plugins are not checked out: then the run of this folder shows it by itself
        copy = tmp_path / 'caldera'
        for name in PLUGINS:
            (copy / 'plugins' / name).mkdir(parents=True)
        for path in ROOT.iterdir():
            if path.name != 'plugins':
                (copy / path.name).symlink_to(path)
        folder = Path(__file__).parent.relative_to(ROOT)
        run = subprocess.run([sys.executable, '-B', '-m', 'pytest', '--asyncio-mode=auto', '-p', 'no:cacheprovider', '-q', str(folder),
                              '--basetemp', str(tmp_path / 'tests'), '--ignore', str(folder / Path(__file__).name)],
                             cwd=copy, capture_output=True, text=True)
        assert run.returncode == 0, run.stdout + run.stderr
        assert int(re.search(r'(\d+) skipped', run.stdout)[1]) >= 47  # as many as on 24 Dec 2026
