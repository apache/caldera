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

"""Core and our own plugins use nothing of the older interface, which is left only for plugins of others and goes in the next release. So
the log never names one of ours, and what the table of that interface holds is exactly what nobody here needs."""

import ast
from pathlib import Path

from app.service.rest_svc import RestService
from app.utility.older_interface import FUNCTIONS, find_uses
from tests.all_plugins.plugin_files import PLUGINS, ROOT, plugin_files

SERVICE = ('rest_svc', "rest_svc')", "rest_svc']")  # how the code that finds the service ends
OWN_FILE = Path(ROOT, 'app', 'service', 'rest_svc.py')


def functions_called(tree: ast.Module, names: tuple) -> set[str]:
    """The functions that this code takes from the rest service."""
    return {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute) and ast.unparse(node.value).endswith(names)}


def test_the_table_has_what_nobody_uses():
    """A function that core or one of our plugins calls is no part of the older interface, and one that nobody calls any more is."""
    public = {name for name, value in vars(RestService).items() if callable(value) and not name.startswith('_')}
    of_plugins = set().union(*(functions_called(tree, SERVICE) for tree in plugin_files().values())) & public
    of_core = set().union(*(functions_called(ast.parse(path.read_text(encoding='utf-8')), (*SERVICE, 'self') if path == OWN_FILE else SERVICE)
                            for path in (ROOT / 'server.py', *(ROOT / 'app').rglob('*.py')))) & public
    assert len(public) >= 30 and len(of_plugins) >= 6 and len(of_core) >= 8, (len(public), len(of_plugins), len(of_core))
    assert public - of_core - of_plugins == set(FUNCTIONS)


def test_the_log_names_none_of_our_plugins(monkeypatch):
    """Their pages and programs, as the start of the server reads them."""
    monkeypatch.chdir(ROOT)
    plugin_files()  # skips the test without the plugins
    assert {name: list(map(str, find_uses(name))) for name in PLUGINS if find_uses(name)} == {}
