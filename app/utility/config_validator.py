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
"""Validate main server YAML without importing or starting the server."""

import argparse
import json
import re
import sys
from dataclasses import asdict, dataclass
from pathlib import Path


# The settings the server cannot start without. This is the one source of the required list; the
# validator and the installation doctor both read it here rather than keeping their own copy.
REQUIRED_FIELDS = ('host', 'port', 'plugins', 'users', 'ability_refresh', 'requirements', 'crypt_salt', 'encryption_key')


@dataclass(frozen=True)
class Problem:
    """One mistake in a settings file: where it is, with line and column counted from 1, the setting (field), what is wrong (message) and what to do (remedy)."""

    file: str
    line: int
    column: int
    field: str
    message: str
    remedy: str


class _Validator:
    """Checks one main configuration file and collects a Problem for each fault. validate() makes one for each file."""

    def __init__(self, path, yaml):
        """Take the path of the file to check, and as yaml the imported PyYAML module."""
        self.path = path
        self.yaml = yaml
        self.problems = []
        self.marks = {}

    def report(self, field, message, remedy, node=None):
        """Add a Problem to the list.

        :param field: setting that it is about
        :param message: what is wrong, without the value from the file
        :param remedy: what the user can do
        :param node: YAML node that gives line and column; without one the start of the file counts
        """
        mark = getattr(node, 'start_mark', None)
        self.problems.append(Problem(str(self.path), mark.line + 1 if mark else 1,
                                     mark.column + 1 if mark else 1, field, message, remedy))

    def read(self):
        """Return the text of the file. If it cannot be read, is not UTF-8 or is larger than 1 MiB, report that and return None."""
        try:
            with self.path.open('rb') as source:
                contents = source.read(1024 * 1024 + 1)
            if len(contents) > 1024 * 1024:
                self.report('configuration', 'Configuration exceeds the 1 MiB validation limit.', 'Use a smaller main configuration file.')
                return None
            return contents.decode('utf-8')
        except (OSError, ValueError):
            self.report('configuration', 'Cannot read the configuration as UTF-8 YAML.', 'Check that the selected file exists and is readable UTF-8.')
            return None

    def mapping_duplicates(self, node, loader, visited):
        """Report each key that a mapping has twice, and look into its values for more.

        :param node: YAML node of the mapping
        :param loader: YAML loader that turns the node of a key into its value
        :param visited: ids of the nodes that were looked at already
        """
        keys = set()
        for key, value in node.value:
            if isinstance(key, self.yaml.ScalarNode) and key.tag != 'tag:yaml.org,2002:merge':
                identity = loader.construct_object(key)
                if identity in keys:
                    self.report('mapping', 'Duplicate YAML key.', 'Keep one explicit occurrence of this key in this mapping.', key)
                keys.add(identity)
            self.duplicates(value, loader, visited)

    def duplicates(self, node, loader, visited):
        """Report the keys that any mapping in or below a node has twice.

        :param node: YAML node to start at, or None for an empty file
        :param loader: YAML loader that turns the node of a key into its value
        :param visited: ids of the nodes that were looked at already; this node is added, so that aliases do not lead in circles
        """
        if node is None or id(node) in visited:
            return
        visited.add(id(node))
        if isinstance(node, self.yaml.MappingNode):
            self.mapping_duplicates(node, loader, visited)
        elif isinstance(node, self.yaml.SequenceNode):
            for child in node.value:
                self.duplicates(child, loader, visited)

    def scalar_keys(self, node):
        """Return the value nodes of a mapping node by the text of their keys; an empty mapping if node is something else."""
        if not isinstance(node, self.yaml.MappingNode):
            return {}
        return {key.value: value for key, value in node.value if isinstance(key, self.yaml.ScalarNode)}

    def invalid(self, field, valid, message, remedy):
        """Report a problem with a top-level setting unless it is valid.

        :param field: name of the setting; it gives the place in the file
        :param valid: result of the check
        :param message: what is wrong if it is not valid
        :param remedy: what the user can do then
        """
        if not valid:
            self.report(field, message, remedy, self.marks.get(field))

    def document(self, root, loader):
        """Check all settings of the file: first that the required ones are there, then their values.

        :param root: YAML node of the whole file, or None for an empty one
        :param loader: YAML loader that turns the node into settings
        """
        config = loader.construct_document(root) if root is not None else None
        if not isinstance(config, dict):
            self.report('configuration', 'Main configuration must be a YAML mapping.', 'Use key: value entries at the top level.', root)
            return
        self.marks = self.scalar_keys(root)
        for field in REQUIRED_FIELDS:
            self.invalid(field, field in config, 'Required field is missing (reported at the start of the file).',
                         'Add this field; see conf/default.yml for its structure.')
        self.strings(config)
        self.integers(config)
        self.session_expiration(config)
        self.requirements(config)
        self.plugins(config)
        self.traits(config)
        self.users(config)

    def strings(self, config):
        """Report each setting of config that has to be a text, if it is there, and is empty or something else."""
        strings = ('host', 'api_key_red', 'api_key_blue', 'crypt_salt', 'encryption_key',
                   'reports_dir', 'exfil_dir', 'auth.login.handler.module')
        for field in strings:
            if field in config:
                value = config[field]
                self.invalid(field, isinstance(value, str) and bool(value.strip()), 'Expected a non-empty string.', 'Provide a non-empty YAML string.')

    def integers(self, config):
        """Report each setting of config that has to be a whole number, if it is there, and is something else or out of its range."""
        integers = {'port': (1, 65535), 'ability_refresh': (1, None), 'client_max_size_mb': (1, None), 'api_upload_max_size_mb': (1, None),
                    'live_updates_max_waiting': (0, None), 'live_updates_wait_seconds': (1, None)}
        for field, (minimum, maximum) in integers.items():
            if field in config:
                value = config[field]
                valid = type(value) is int and value >= minimum and (maximum is None or value <= maximum)
                remedy = f'Use an integer from {minimum} to {maximum}.' if maximum else f'Use an integer of at least {minimum}.'
                self.invalid(field, valid, 'Invalid integer setting (booleans are not integers here).', remedy)

    def session_expiration(self, config):
        """Report session_expiration_days of config, if it is there, and is not a positive finite number."""
        if 'session_expiration_days' in config:
            value = config['session_expiration_days']
            valid = type(value) in (int, float) and value > 0 and value != float('inf')
            self.invalid('session_expiration_days', valid, 'Expected a positive number of days (booleans are not numbers here).',
                         'Use a positive number such as 1 or 0.5.')

    def requirements(self, config):
        """Report the requirements of config, if they are there, and are not a mapping of names to settings with a version."""
        if 'requirements' in config:
            value = config['requirements']
            self.invalid('requirements', isinstance(value, dict), 'Expected a mapping of requirement names to settings.',
                         'Use the requirements structure in conf/default.yml.')
            if isinstance(value, dict):
                self.requirement_entries(value)

    def requirement_entries(self, requirements):
        """Report each entry of requirements, a mapping of name to settings, that is not a mapping or has no usable version."""
        outer = self.marks.get('requirements')
        nodes = self.scalar_keys(outer)
        for name, settings in requirements.items():
            field = f'requirements.{name}'
            node = nodes.get(str(name), outer)
            if not isinstance(settings, dict):
                self.report(field, 'Expected a mapping of requirement settings.',
                            'Use a mapping with a version, like the entries in conf/default.yml.', node)
            elif not self.valid_version(settings.get('version')):
                self.report(field, 'Requirement has no usable version (the server reports it when the check fails).',
                            'Add version: with a non-empty string or a number, such as 3.11.0.', node)

    @staticmethod
    def valid_version(version):
        """True if version is a number or a text that is not blank."""
        if isinstance(version, str):
            return bool(version.strip())
        return type(version) in (int, float)

    def plugins(self, config):
        """Report the plugins of config, if they are there, and are not a list of plain folder names with each name once."""
        if 'plugins' in config:
            value = config['plugins']
            valid = isinstance(value, list) and all(isinstance(p, str) and re.fullmatch(r'[A-Za-z0-9_-]+', p) for p in value)
            self.invalid('plugins', valid, 'Expected a list of plugin directory names.', 'Use a YAML list of names such as stockpile and sandcat.')
            if valid:
                self.invalid('plugins', len(value) == len(set(value)), 'A plugin is listed more than once.', 'List each plugin once.')

    def traits(self, config):
        """Report reachable_host_traits of config, if it is there, and is not a list of texts that are not blank."""
        if 'reachable_host_traits' in config:
            value = config['reachable_host_traits']
            self.invalid('reachable_host_traits', isinstance(value, list) and all(isinstance(v, str) and v.strip() for v in value),
                         'Expected a list of non-empty strings.', 'Use a YAML list of fact trait names.')

    @staticmethod
    def valid_account(name, password):
        """True if name and password of an account are both texts that are not blank."""
        return isinstance(name, str) and bool(name.strip()) and isinstance(password, str) and bool(password.strip())

    def valid_group(self, group, accounts):
        """True if group is a text and accounts is a mapping of user names to passwords, each of them valid."""
        return isinstance(group, str) and isinstance(accounts, dict) and all(self.valid_account(name, password) for name, password in accounts.items())

    def users(self, config):
        """Report the users of config, if they are there, and are not groups of user names with their passwords, with at least one group."""
        if 'users' in config:
            users = config['users']
            valid = isinstance(users, dict) and bool(users)
            if valid:
                valid = all(self.valid_group(group, accounts) for group, accounts in users.items())
            self.invalid('users', valid, 'Expected user groups containing username: password string mappings.',
                         'Use the users structure in conf/default.yml; quote passwords that YAML could interpret as other types.')

    def yaml_error(self, error):
        """Report error, raised while the file was read as YAML, with the line and column if it has them."""
        mark = getattr(error, 'problem_mark', None)
        self.problems.append(Problem(str(self.path), mark.line + 1 if mark else 1, mark.column + 1 if mark else 1,
                                     'configuration', 'Invalid or unsupported YAML structure.',
                                     'Check indentation, delimiters and key types; use standard safe YAML tags.'))

    def run(self):
        """Check the file and return the list of Problem objects, empty if it is valid. Values are checked only if no key is there twice."""
        contents = self.read()
        if contents is None:
            return self.problems
        loader = None
        try:
            loader = self.yaml.SafeLoader(contents)
            root = loader.get_single_node()
            self.duplicates(root, loader, set())
            if not self.problems:
                self.document(root, loader)
        except (self.yaml.YAMLError, ValueError, TypeError, RecursionError) as error:
            self.yaml_error(error)
        finally:
            if loader is not None:
                loader.dispose()
        return self.problems


def validate(path):
    """Check main fields, allowing extension keys and suppressing source values."""
    try:
        import yaml
    except ImportError:
        return [Problem(str(path), 1, 1, 'configuration', 'PyYAML is not installed.',
                        'Run: python3 -m pip install -r requirements.txt')]
    return _Validator(path, yaml).run()


def main(argv=None):
    """Check a settings file from the command line and print what is wrong with it, as text or as JSON.

    :param argv: the arguments, None for those of the program
    :return: exit code: 0 if the file is valid, 1 if not
    """
    parser = argparse.ArgumentParser(description='Validate a main Caldera YAML configuration without starting the server.')
    parser.add_argument('file', nargs='?', type=Path, default=Path('conf/local.yml'), help='Main configuration file (default: conf/local.yml).')
    parser.add_argument('--json', action='store_true', help='Print structured diagnostics as JSON.')
    args = parser.parse_args(argv)
    problems = validate(args.file)
    if args.json:
        print(json.dumps({'file': str(args.file), 'valid': not problems, 'problems': [asdict(p) for p in problems]}, indent=2))
    else:
        for problem in problems:
            print(f'{problem.file}:{problem.line}:{problem.column}: {problem.field}: {problem.message}')
            print(f'  Fix: {problem.remedy}')
        if not problems:
            print(f'{args.file}: checked main configuration fields are valid.')
    return int(bool(problems))


if __name__ == '__main__':
    sys.exit(main())
