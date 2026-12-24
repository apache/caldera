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

"""What a plugin takes from core, or from another plugin, exists and can be used the way the plugin uses it.

Checked are imports, services, settings, calls and fields. A call or a field is checked when the code tells what it is used on: a
service, a class, a module, the plugin's own object, or a variable that has the name of an object of core (`operation`, `op`), also
one of several (`agents[0]`, `for f in operation.all_facts()`). A call on anything else, such as the result of another call, is not
checked, and neither is a field that is read with a value for the case that it does not exist: `getattr(agent, 'host_ip_addrs', [])`.
"""

import ast
import importlib
import inspect
import re
from collections.abc import Iterator
from functools import cache
from pathlib import Path

import marshmallow as ma
import pytest
import yaml

from app.utility.base_object import BaseObject
from app.utility.base_service import BaseService
from tests.all_plugins.plugin_files import PLUGINS, ROOT, check_enough, in_caldera, packages_missing, plugin_files, plugin_modules, plugin_of

SHORT_NAMES = dict(op='operation', lnk='link', adv='adversary')  # what the plugins often call a variable that holds this object
ANYTHING = object()

# What a plugin asks for although core does not have it. The reason has to be a known and decided one.
KNOWN = {
    ('plugins.training.app.flags.developers.flag_2', 'AuthService has no bypass'): 'nobody can solve this flag, so it is in no certificate',
}


def classes_of(folder: str, pattern: str) -> Iterator[tuple[str, type]]:
    for path in sorted((ROOT / 'app' / folder).glob(pattern)):
        module = importlib.import_module('.'.join(path.relative_to(ROOT).with_suffix('').parts))
        for item in vars(module).values():
            if inspect.isclass(item) and item.__module__ == module.__name__:
                yield path.stem, item


@cache
def core_services() -> dict[str, type]:
    return {name: item for name, item in classes_of('service', '*_svc.py') if issubclass(item, BaseService)}


@cache
def core_objects() -> dict[str, type]:
    found = [item for folder in ('objects', 'objects/secondclass') for _, item in classes_of(folder, 'c_*.py')]
    return {item.__name__.lower(): item for item in found if not issubclass(item, ma.Schema)}


@cache
def attributes_of(item: type) -> frozenset[str]:
    """What an object of this class has: what the class holds, and what its methods set. A method that only an interface has does nothing."""
    names = {name for name in dir(item) if '.interfaces.' not in next((p.__module__ for p in item.__mro__ if name in vars(p)), '')}
    for parent in item.__mro__:
        if in_caldera(parent.__module__):
            names |= set_on_self(ast.parse(Path(inspect.getfile(parent)).read_text(encoding='utf-8')))
    return frozenset(names)


def set_on_self(tree: ast.AST) -> set[str]:
    """The attributes that the methods set: `self.a = self.b = 1`, `self.a, self.b = 1, 2`, `self.a: int = 1`, `for self.a in b`."""
    return {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Store) and variable_of(node.value) == 'self'}


def asked_service(node: ast.AST) -> str | None:
    """The name in get_service('data_svc'), services.get('data_svc') or services['data_svc']."""
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.args:
        by_name = node.func.attr == 'get_service' or node.func.attr == 'get' and ast.unparse(node.func.value).endswith('services')
        node = node.args[0] if by_name else None
    elif isinstance(node, ast.Subscript) and ast.unparse(node.value).endswith('services'):
        node = node.slice
    else:
        node = None
    return node.value if isinstance(node, ast.Constant) else None


def variable_of(node: ast.AST) -> str | None:
    return node.id if isinstance(node, ast.Name) else node.attr if isinstance(node, ast.Attribute) else None


def one_of(many: ast.AST) -> type | None:
    """The class of the core objects in `facts`, `all_facts()`, `self.ops` or `operation.chain`, or None."""
    many = many.value if isinstance(many, ast.Await) else many
    word = (variable_of(many.func if isinstance(many, ast.Call) else many) or '').split('_')[-1]
    one = 'link' if word == 'chain' else re.sub('ies$', 'y', word) if word.endswith('ies') else word.removesuffix('s')
    return core_objects().get(SHORT_NAMES.get(one, one)) if one != word else None


def object_kinds(tree: ast.AST) -> dict[ast.AST, type]:
    """The class of the core object that an expression stands for, as far as names tell: `link`, `self.link`, `lnk`, `links[0]`, and
    `f` in a loop over `facts` or `all_facts()`."""
    known = {}
    for node in ast.walk(tree):
        name = variable_of(node)
        kind = one_of(node.value) if isinstance(node, ast.Subscript) and not isinstance(node.slice, ast.Slice) else \
            core_objects().get(SHORT_NAMES.get(name, name))
        if kind:
            known[node] = kind
    for loop in ast.walk(tree):
        for part in getattr(loop, 'generators', [loop] if isinstance(loop, (ast.For, ast.AsyncFor)) else []):
            if isinstance(part.target, ast.Name) and one_of(part.iter):
                known.update({node: one_of(part.iter) for node in ast.walk(loop) if isinstance(node, ast.Name) and node.id == part.target.id})
    return known


class PluginFile:
    """One file of a plugin, with what its names stand for."""

    def __init__(self, name: str):
        self.name, self.tree, self.items = name, plugin_files()[name], vars(plugin_modules()[name])
        self.objects, nodes = object_kinds(self.tree), list(ast.walk(self.tree))
        self.local = {n.id for n in nodes if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)} | {n.arg for n in nodes if isinstance(n, ast.arg)}
        self.set_on_self = {n.attr for n in nodes if isinstance(n, ast.Attribute) and isinstance(n.ctx, ast.Store)}
        # `plugin_svc = EmuService()` is not the service of core with that name
        self.own = {ast.unparse(target) for n in nodes if isinstance(n, ast.Assign) for target in n.targets
                    if isinstance(n.value, ast.Call) and ast.unparse(n.value.func) in self.items}

    def service(self, node: ast.AST) -> type | None:
        """The class of the core service that an expression stands for, or None."""
        if isinstance(node, (ast.Name, ast.Attribute)) and ast.unparse(node) not in self.own:
            return core_services().get(node.id if isinstance(node, ast.Name) else node.attr.lstrip('_'))
        return core_services().get(asked_service(node))

    def owner(self, node: ast.AST, inside: type | None) -> tuple:
        """The class or module whose attribute is used, and whether it is used on an object of that class."""
        if self.service(node):
            return self.service(node), True
        if isinstance(node, ast.Name) and node.id in ('self', 'cls'):
            return inside, node.id == 'self'
        if node in self.objects:
            return self.objects[node], True
        item = self.items.get(node.id) if isinstance(node, ast.Name) and node.id not in self.local else None
        known = inspect.isclass(item) and in_caldera(item.__module__) or inspect.ismodule(item) and in_caldera(item.__name__)
        return (item if known else None), False

    def nodes(self, node: ast.AST | None = None, inside: type | None = None) -> Iterator[tuple[ast.AST, type | None]]:
        """Every node of the file, with the class that it stands in."""
        for child in ast.iter_child_nodes(node or self.tree):
            yield child, inside
            yield from self.nodes(child, self.items.get(child.name) if isinstance(child, ast.ClassDef) else inside)


def misfit(call: ast.Call, function: object, bound: bool) -> str:
    """Why a function cannot be called this way, or nothing."""
    if isinstance(function, (staticmethod, classmethod)):
        function, bound = function.__func__, isinstance(function, classmethod)
    try:
        signature = inspect.signature(function)
    except ValueError:  # a class without a constructor of its own
        return ''
    values = [ANYTHING] * (bound + sum(not isinstance(value, ast.Starred) for value in call.args))
    names = {keyword.arg: ANYTHING for keyword in call.keywords if keyword.arg}
    open_end = len(names) < len(call.keywords) or any(isinstance(value, ast.Starred) for value in call.args)
    try:
        (signature.bind_partial if open_end else signature.bind)(*values, **names)
    except TypeError as e:
        return str(e)
    return ''


class TestAttributesOfCore:

    def test_all_that_an_object_has_are_known(self):
        """Else a plugin that reads one is called wrong."""
        made, unknown = [], {}
        for item in [item for item in core_objects().values() if issubclass(item, BaseObject)]:
            try:
                parameters = inspect.signature(item).parameters.values()
                made.append(item(**{p.name: '' for p in parameters if p.default is p.empty and p.kind is p.POSITIONAL_OR_KEYWORD}))
            except Exception:  # it takes other values
                continue
            unknown[item.__name__] = set(vars(made[-1])) - attributes_of(item)
        assert len(made) >= 23
        assert {name: names for name, names in unknown.items() if names} == {}

    @pytest.mark.parametrize('code', ['self.a = self.b = 1', 'self.a, self.b, c = 1, 2, 3', '(self.a, [c, *self.b]) = d', 'self.a: int = 1; self.b += 1',
                                      'for self.a, self.b in c: pass', 'with c as self.a, d as self.b: pass'])
    def test_each_way_to_set_one_is_seen(self, code):
        assert set_on_self(ast.parse(code)) == {'a', 'b'}


class TestPluginsUseCore:

    @pytest.mark.parametrize('plugin', PLUGINS)
    def test_every_plugin_can_be_tried(self, plugin):
        missing = packages_missing(plugin)
        if missing:
            pytest.skip('%s asks for %s, which is not installed here. The tests on a server leave this plugin out' % (plugin, ', '.join(missing)))
        left_out = [name for name in plugin_files() if plugin_of(name) == plugin and name not in plugin_modules()]
        if left_out:
            pytest.skip('A package is not installed here, so the calls and settings are not checked in %s' % ', '.join(left_out))

    def test_every_import_exists(self):
        imports = [(name, node.module, alias.name) for name, tree in plugin_files().items() for node in ast.walk(tree)
                   if isinstance(node, ast.ImportFrom) and not node.level and in_caldera(node.module) for alias in node.names]
        check_enough('imports', (plugin_of(name) for name, *_ in imports))
        wrong = []
        for name, module, item in imports:
            try:
                found = hasattr(importlib.import_module(module), item) or importlib.util.find_spec('%s.%s' % (module, item))
            except ModuleNotFoundError as e:
                found = not in_caldera(e.name)  # a package that is not installed here
            except ImportError:  # the file that it imports from has a wrong import itself
                found = False
            if not found:
                wrong.append((name, '%s.%s' % (module, item)))
        assert wrong == []

    def test_every_service_exists(self):
        asked = [(name, asked_service(node)) for name, tree in plugin_files().items() for node in ast.walk(tree) if asked_service(node)]
        added = {node.args[0].value for tree in plugin_files().values() for node in ast.walk(tree)
                 if isinstance(node, ast.Call) and getattr(node.func, 'attr', '') == 'add_service'}
        assert len(added) >= 5 and len(core_services()) >= 11
        check_enough('services', (plugin_of(name) for name, _ in asked))
        assert [(name, service) for name, service in asked if service not in added | set(core_services())] == []

    def test_every_call_fits(self):
        """Core can rename a method or change what it takes. A plugin that still uses it the old way is found here."""
        calls, problems = [], set()
        for file in map(PluginFile, plugin_modules()):
            for node, inside in file.nodes():
                service = file.service(node.value) if isinstance(node, ast.Attribute) else None
                if service and node.attr not in attributes_of(service):
                    problems.add((file.name, '%s has no %s' % (service.__name__, node.attr)))
                if not isinstance(node, ast.Call):
                    continue
                function, on_object = None, False
                if isinstance(node.func, ast.Name) and node.func.id not in file.local:
                    function = file.items.get(node.func.id)
                elif isinstance(node.func, ast.Attribute):
                    owner, on_object = file.owner(node.func.value, inside)
                    is_checked = file.service(node.func.value) or node.func.value in file.objects  # here above, or as a field
                    if owner and not is_checked and not hasattr(owner, node.func.attr) and node.func.attr not in file.set_on_self:
                        problems.add((file.name, '%s has no %s' % (owner.__name__, node.func.attr)))
                    function = inspect.getattr_static(owner, node.func.attr, None) if owner else None
                plain = getattr(function, '__func__', function)
                if (inspect.isfunction(plain) or inspect.isclass(plain)) and in_caldera(plain.__module__):
                    calls.append(plugin_of(file.name))
                    reason = misfit(node, function, on_object and inspect.isfunction(function))
                    if reason:
                        problems.add((file.name, '%s: %s' % (ast.unparse(node.func), reason)))
        check_enough('calls', calls)
        assert problems - set(KNOWN) == set()
        assert set(KNOWN) - problems == set(), 'No longer needed: take it off the list'

    def test_every_field_of_an_object_exists(self):
        """The name of the variable tells what it holds: `link.status` is read from a link."""
        reads, wrong = [], []
        for name, tree in plugin_files().items():
            kinds = object_kinds(tree)
            for node in ast.walk(tree):
                if not isinstance(node, ast.Attribute) or not isinstance(node.ctx, ast.Load) or node.value not in kinds:
                    continue
                possible = [kinds[node.value]]
                if variable_of(node.value) == 'source':
                    possible.append(core_objects()['fact'])  # the source of a relationship is a fact
                if not any(hasattr(plain, node.attr) for plain in (list, dict, str)):
                    reads.append(plugin_of(name))
                    if not any(node.attr in attributes_of(kind) for kind in possible):
                        wrong.append((name, node.lineno, ast.unparse(node)))
        assert len(core_objects()) >= 20
        check_enough('fields', reads)
        assert wrong == []

    def test_every_setting_exists(self):
        """A setting that nobody ships reads as None, and nothing says so."""
        shipped = {name: set(yaml.safe_load((ROOT / 'conf' / file).read_text()))
                   for name, file in dict(main='default.yml', agents='agents.yml', payloads='payloads.yml').items()}
        for name, tree in plugin_files().items():
            files = sorted((ROOT / 'plugins' / name.split('.')[1] / 'conf').glob('*.yml'))
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and getattr(node.func, 'attr', '') == 'apply_config' and isinstance(node.args[0], ast.Constant):
                    shipped[node.args[0].value] = {key for file in files for part in yaml.safe_load_all(file.read_text()) for key in part or ()}
        reads, wrong = [], []
        for name, module in plugin_modules().items():
            for node in ast.walk(plugin_files()[name]):
                if isinstance(node, ast.Call) and getattr(node.func, 'attr', '') == 'get_config':
                    given = dict(zip(('prop', 'name'), node.args), **{keyword.arg: keyword.value for keyword in node.keywords})
                    value = {key: item.value if isinstance(item, ast.Constant) else getattr(module, getattr(item, 'id', ''), None)
                             for key, item in given.items()}
                    section, setting = value.get('name') or 'main', value.get('prop')
                    reads.append(plugin_of(name))
                    if section not in shipped or isinstance(setting, str) and setting not in shipped[section]:
                        wrong.append((name, node.lineno, section, setting))
        assert len(shipped) >= 7
        check_enough('settings', reads)
        assert wrong == []
