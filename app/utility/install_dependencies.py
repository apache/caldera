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
"""Preview or install Python dependencies for a selected Caldera plugin set."""

import argparse
import json
import re
import shlex
import subprocess
import sys
from dataclasses import asdict, dataclass
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
CORE = 'requirements.txt'


@dataclass(frozen=True)
class Plan:
    """What pip has to install for a choice of plugins. make_plan() creates it.

    It has the names of the plugins, the requirements files, the plugins without such a file, and those whose file the user leaves out.
    """

    plugins: tuple
    files: tuple
    without_manifest: tuple
    skipped: tuple = ()


def configured_plugins(path):
    """Read which plugins a settings file turns on.

    :param path: the YAML file, as a Path
    :return: the value of its `plugins`, not checked yet
    :raises ValueError: PyYAML is missing, the file cannot be read, or it has no `plugins`
    """
    try:
        import yaml
    except ImportError as error:
        raise ValueError('Reading YAML needs PyYAML. Install PyYAML or use --plugins for initial setup.') from error
    try:
        config = yaml.safe_load(path.read_text(encoding='utf-8'))
    except (OSError, ValueError, KeyError, IndexError, AttributeError, RecursionError, yaml.YAMLError) as error:
        # The same errors as in doctor.load_config: besides YAMLError, for example an impossible date or !!bool word.
        raise ValueError(f'Cannot read {path.name}. Check its path, permissions and YAML syntax.') from error
    if not isinstance(config, dict) or 'plugins' not in config:
        raise ValueError('Configuration must contain a plugins list. Use plugins: [] for core and Magma only.')
    return config['plugins']


def check_names(names):
    """Check that names is a list of plain folder names.

    :param names: the names of plugins
    :return: the names as a set
    :raises ValueError: it is no list, or a name is empty or has characters such as a slash
    """
    if not isinstance(names, list) or any(not isinstance(p, str) or not re.fullmatch(r'\w[\w-]*', p, flags=re.ASCII) for p in names):
        raise ValueError('Plugin selection must be a list of directory names, without paths or empty names.')
    return set(names)


def manifest(root, name):
    """Find the requirements file of a plugin.

    :param root: folder of Caldera, as a Path
    :param name: name of the plugin
    :return: path of the file below root as text, or None if the plugin has none
    :raises ValueError: the plugin has no hook.py, so its code is not there
    """
    directory = root / 'plugins' / name
    if not (directory / 'hook.py').is_file():
        raise ValueError(f'Plugin {name} is not checked out. Run git submodule update --init --recursive or restore the plugin.')
    declared = directory / 'requirements.txt'
    if declared.is_file():
        return declared.relative_to(root).as_posix()
    return None


def make_plan(root, names, skip=()):
    """List the requirements files for core and the selected plugins, leaving out those of the plugins in skip."""
    plugins = tuple(sorted(check_names(names) | {'magma'}))
    skipped = tuple(sorted(check_names(list(skip))))
    unknown = [name for name in skipped if name not in plugins]
    if unknown:
        raise ValueError(f'Cannot skip the requirements of a plugin which is not selected: {", ".join(unknown)}')
    if not (root / CORE).is_file():
        raise ValueError(f'Requirements file is missing: {CORE}')
    files, without_manifest = [CORE], []
    for name in plugins:
        requirement = manifest(root, name)
        if requirement is None:
            without_manifest.append(name)
        elif name not in skipped:
            files.append(requirement)
    return Plan(plugins, tuple(files), tuple(without_manifest), skipped)


def pip_command(plan):
    """Build the command that installs all requirements files of a plan at once, with the Python that runs this.

    :param plan: the Plan
    :return: list with the program and its arguments
    """
    command = [sys.executable, '-m', 'pip', 'install']
    for requirement in plan.files:
        command.extend(['-r', requirement])
    return command


def install(plan, root):
    """Install the packages of a plan with pip, into the virtual environment that is active.

    :param plan: the Plan
    :param root: folder of Caldera, in which pip runs
    :return: exit code of pip
    :raises ValueError: no virtual environment is active
    """
    if sys.prefix == sys.base_prefix:
        raise ValueError('Activate a Python virtual environment before using --install.')
    # One pip invocation resolves core and all selected plugin constraints
    # together. Execute only pip, never plugin hooks or configured commands.
    return subprocess.run(pip_command(plan), cwd=root, check=False).returncode


def split_names(value):
    """Split value at its commas into a list of names. An empty text or None gives an empty list."""
    return value.split(',') if value else []


def requested_plugins(args):
    """Get the names of the plugins that the user asks for: from --plugins, else from the file in --config, else from conf/local.yml or conf/default.yml.

    :param args: the options as main() has parsed them
    :return: the names, not checked yet
    :raises ValueError: the settings file cannot be used
    """
    if args.plugins is not None:
        return split_names(args.plugins)
    if args.config is not None:
        return configured_plugins(args.config)
    # Like the server, prefer conf/local.yml. It does not exist before the first start.
    local = ROOT / 'conf' / 'local.yml'
    return configured_plugins(local if local.exists() else ROOT / 'conf' / 'default.yml')


def display_plan(plan):
    """Print a plan for the user: plugins, requirements files, what is left out, and the command for pip.

    :param plan: the Plan
    """
    print('Selected plugins (Magma is automatic): ' + ', '.join(plan.plugins))
    print('Requirements files:\n  ' + '\n  '.join(plan.files))
    if plan.without_manifest:
        print('No Python requirements manifest: ' + ', '.join(plan.without_manifest))
    if plan.skipped:
        print('Requirements left out, install them yourself if you need them: ' + ', '.join(plan.skipped))
    print('Command (run from the Caldera directory): ' + shlex.join(pip_command(plan)))
    print('Use the same configuration and --plugins ' + ','.join(plan.plugins) + ' when starting server.py.')


def main(argv=None):
    """Show from the command line what the chosen plugins need, and install it if --install is given.

    :param argv: the options; those of the command line if it is None
    :return: exit code: that of pip with --install, 1 after an error, else 0
    :raises SystemExit: the options cannot be used, or ask for help
    """
    parser = argparse.ArgumentParser(description='Preview Python dependencies for enabled plugins; add --install to run pip in a virtual environment.')
    group = parser.add_mutually_exclusive_group()
    group.add_argument('--config', type=Path, help='Read the plugins list from this YAML file (default: conf/local.yml, or conf/default.yml when it does not exist).')
    group.add_argument('--plugins', help='Comma-separated plugin names; an empty string selects only core and automatic Magma.')
    parser.add_argument('--skip-requirements', metavar='PLUGINS', default='',
                        help='Comma-separated selected plugins whose packages are not installed, for example because one does not support this platform.')
    parser.add_argument('--install', action='store_true', help='Install the displayed plan using this interpreter (virtual environment required).')
    parser.add_argument('--json', action='store_true', help='Print the preview as JSON; incompatible with --install.')
    args = parser.parse_args(argv)
    if args.json and args.install:
        parser.error('--json is preview-only and cannot be combined with --install')
    try:
        plan = make_plan(ROOT, requested_plugins(args), split_names(args.skip_requirements))
        if args.json:
            print(json.dumps(asdict(plan), indent=2))
            return 0
        display_plan(plan)
        if args.install:
            return install(plan, ROOT)
        print('Preview only. Add --install to install in your active virtual environment.')
        return 0
    except (ValueError, OSError) as error:
        print(f'Error: {error}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
