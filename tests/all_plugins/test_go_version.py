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

"""Every place that names a version of Go fits what the go.mod files of the plugins ask for."""

import re

import yaml
from packaging.version import Version

from tests.all_plugins.plugin_files import PLUGINS, ROOT, plugin_files

# The first Go that downloads the version of a go.mod by itself (https://go.dev/doc/toolchain). An older one cannot build.
FETCHES_NEWER_GO = Version('1.21')


def asked_for(directive: str) -> dict[str, Version]:
    """By go.mod: `go` names the oldest Go that can build the program, `toolchain` the one it is built with at least."""
    assert plugin_files()  # skips the test when a plugin is not checked out
    files = [path for plugin in PLUGINS for path in sorted((ROOT / 'plugins' / plugin).rglob('go.mod'))]
    assert len(files) >= 2  # as many as on 26 Dec 2026
    found = {str(path.relative_to(ROOT)): re.search(r'^%s (?:go)?(\S+)' % directive, path.read_text(), re.M) for path in files}
    return {name: Version(match[1]) for name, match in found.items() if match}


def named_in_guides() -> dict[str, Version]:
    """The version in texts like 'GoLang 1.26+', in core's README and in the documents of the plugins."""
    guides = [ROOT / 'README.md', *(path for plugin in PLUGINS for path in sorted((ROOT / 'plugins' / plugin).rglob('*.md')) if 'node_modules' not in path.parts)]
    return {'%s: %s' % (path.relative_to(ROOT), match[0]): Version(match[1])
            for path in guides for match in re.finditer(r'\bgo(?:lang)?\W{1,3}v?(\d+(?:\.\d+)+)\+', path.read_text(encoding='utf-8'), re.I)}


class TestGoVersion:

    def test_the_image_builds_agents_with_its_own_go(self):
        """With an older one, each build in the image first downloads another Go."""
        image = Version(re.search(r'^ARG GO_VERSION=(\S+)', (ROOT / 'Dockerfile').read_text(), re.M)[1])
        assert {name: version for name, version in {**asked_for('go'), **asked_for('toolchain')}.items() if version > image} == {}

    def test_the_guides_name_a_go_that_can_build_the_agents(self):
        guides, newest = named_in_guides(), max(asked_for('go').values())
        assert len(guides) >= 2  # as many as on 26 Dec 2026
        assert {name: version for name, version in guides.items() if version.release[:2] < newest.release[:2]} == {}

    def test_the_server_reports_a_go_that_cannot_build_the_agents(self):
        wanted = yaml.safe_load((ROOT / 'conf/default.yml').read_text())['requirements']['go']['version']
        assert Version(str(wanted)) >= min(FETCHES_NEWER_GO, max(asked_for('go').values()))
