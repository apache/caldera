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
"""Read-only installation diagnostics: python3 -m app.utility.doctor.

Keep server and plugin imports out of this module: it must run even when the
installation is incomplete. PyYAML and packaging are loaded only for checks
which need them, and missing dependencies are reported rather than raised.
"""

import argparse
import json
import operator
import os
import platform
import re
import shutil
import subprocess
import sys
from dataclasses import asdict, dataclass
from importlib import metadata
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
INSTALL_CORE = 'Install core dependencies with: python3 -m pip install -r requirements.txt'
COMPARISONS = {'>=': operator.ge, '<=': operator.le, '>': operator.gt, '<': operator.lt, '=': operator.eq}


@dataclass(frozen=True)
class Check:
    name: str
    status: str
    message: str
    remedy: str = ''


def check_requirements(path, root, required=True):
    """Inspect installed distribution metadata without importing dependencies.

    Only PEP 508 requirement lines are evaluated. pip-specific directives are
    reported as unchecked; the doctor never installs packages or follows URLs.
    """
    severity = 'FAIL' if required else 'WARN'
    label = path.relative_to(root).as_posix()
    remedy = f'Install dependencies with: python3 -m pip install -r {label}'
    try:
        lines = path.read_text(encoding='utf-8').splitlines()
    except (OSError, UnicodeError):
        return [Check(label, severity, 'Cannot read the requirements file.', remedy)]
    try:
        from packaging.requirements import InvalidRequirement, Requirement
    except ImportError:
        return [Check(label, severity, 'Cannot check package versions: packaging is not installed.', INSTALL_CORE)]

    checks = []
    for number, line in enumerate(lines, 1):
        requirement = re.split(r'\s+#', line, maxsplit=1)[0].strip()
        if not requirement or requirement.startswith('#'):
            continue
        name = f'{label}:{number}'
        try:
            spec = Requirement(requirement)
        except InvalidRequirement:
            checks.append(Check(name, 'WARN', 'Requirement syntax is not checked by doctor.',
                                'Review this line with pip; included files and pip options are not evaluated.'))
            continue
        if spec.marker and not spec.marker.evaluate({'extra': ''}):
            continue
        if spec.url or spec.extras:
            checks.append(Check(name, 'WARN', f'URL or extras requirement for {spec.name} is not checked.',
                                'Verify this dependency with pip.'))
            continue
        try:
            installed = metadata.version(spec.name)
        except metadata.PackageNotFoundError:
            checks.append(Check(name, severity, f'{spec.name} is not installed.', remedy))
            continue
        except (OSError, ValueError):
            checks.append(Check(name, severity, f'Cannot read installed metadata for {spec.name}.', remedy))
            continue
        try:
            # As with pip check, validate installed prereleases against the
            # bounds rather than applying an install-time candidate preference.
            matches = spec.specifier.contains(installed, prereleases=True)
        except (TypeError, ValueError):
            matches = False
        if not matches:
            checks.append(Check(name, severity, f'{spec.name} {installed} does not satisfy {spec.specifier}.', remedy))
    if not checks:
        checks.append(Check(label, 'PASS', 'Installed packages satisfy the checked requirements.'))
    return checks


def required_fields():
    """Ask the configuration validator which settings the server requires; never keep a copy here.

    doctor runs both as ``python3 -m app.utility.doctor`` and as a standalone script file, so the
    module may be importable by either name. When neither is importable (an incomplete checkout),
    return None and skip the check rather than guessing the list.
    """
    try:
        from app.utility import config_validator
    except ImportError:
        try:
            import config_validator
        except ImportError:
            return None
    return getattr(config_validator, 'REQUIRED_FIELDS', None)


def load_config(root, environment):
    """Read the selected config without generating local credentials or files."""
    path = root / 'conf' / f'{environment}.yml'
    checks = []
    if environment == 'local' and not os.path.exists(path):
        path = root / 'conf' / 'default.yml'
        checks.append(Check('configuration', 'WARN', 'conf/local.yml is absent or not accessible; checking conf/default.yml.',
                            'Normal server startup generates local.yml; doctor does not create it.'))
    try:
        import yaml
    except ImportError:
        return None, checks + [Check('configuration', 'FAIL', 'Cannot read configuration: PyYAML is not installed.', INSTALL_CORE)]
    try:
        config = yaml.safe_load(path.read_text(encoding='utf-8'))
    except (OSError, ValueError, KeyError, IndexError, AttributeError, RecursionError, yaml.YAMLError):
        # Impossible dates raise ValueError, deep nesting RecursionError, and explicit tags which do not fit
        # their value, such as !!bool word, KeyError, IndexError or AttributeError. YAML exception messages may
        # contain passwords or tokens from the file.
        checks.append(Check('configuration', 'FAIL', 'Cannot read the selected YAML configuration.',
                            'Check the selected conf/<environment>.yml file and its read permissions.'))
        return None, checks
    if not isinstance(config, dict):
        return None, checks + [Check('configuration', 'FAIL', 'Configuration must be a YAML mapping.')]
    plugins = config.get('plugins', [])
    if not isinstance(plugins, list) or any(not isinstance(p, str) or not re.fullmatch(r'[A-Za-z0-9_-]+', p) for p in plugins):
        return None, checks + [Check('configuration', 'FAIL', 'plugins must be a list of plugin directory names.')]
    required = required_fields()
    missing = [field for field in required if field not in config] if required else []
    if missing:
        checks.append(Check('configuration', 'FAIL', 'Required settings are missing: ' + ', '.join(missing),
                            'Add these settings to the configuration; see conf/default.yml for their structure.'))
    else:
        checks.append(Check('configuration', 'PASS', f'Read conf/{path.name}; credentials are not displayed.'))
    return config, checks


def parse_version(value):
    """Return a numeric version as three integers, or None for other syntax."""
    match = re.fullmatch(r'(\d+)\.(\d+)(?:\.(\d+))?', value)
    return tuple(int(part or 0) for part in match.groups()) if match else None


def meets_comparator(installed, comparator):
    """Evaluate one comparator such as >=22.12.0 or ^20.19.0; return None for unsupported syntax."""
    match = re.fullmatch(r'(\^|>=|<=|>|<|=)?(\d+\.\d+(?:\.\d+)?)', comparator)
    if not match:
        return None
    symbol, target = match.groups()
    if target.count('.') != 2 and symbol not in ('>=', '<'):
        return None  # npm reads a two-part version as a zero patch only after these two
    bound = parse_version(target)
    if symbol != '^':
        return COMPARISONS[symbol or '='](installed, bound)
    # A caret range allows changes to the right of the first number which is not zero.
    index = next((i for i, part in enumerate(bound) if part), 2)
    upper = bound[:index] + (bound[index] + 1,) + (0,) * (2 - index)
    return bound <= installed < upper


def version_satisfies(version, constraints):
    """Evaluate numeric runtime ranges; return None for unsupported syntax.

    Supports comparator conjunctions, || alternatives and npm caret ranges.
    Wildcards, prereleases and other npm syntax are deliberately unchecked.
    """
    installed = parse_version(version)
    if installed is None or constraints is None:
        return None
    alternatives = [[meets_comparator(installed, comparator) for comparator in alternative.split()]
                    for alternative in constraints.split('||')]
    if any(not outcomes or None in outcomes for outcomes in alternatives):
        return None
    return any(all(outcomes) for outcomes in alternatives)


def node_constraints(root):
    """Read requirements of the checked-out UI, rather than hardcoding Vite versions.

    A range which cannot be read is None, so that the other one is still checked.
    """
    def read(name, *keys, default=None):
        try:
            value = json.loads((root / 'plugins' / 'magma' / name).read_text(encoding='utf-8'))
            for key in keys[:-1]:
                value = value.get(key, {})
            value = value.get(keys[-1], default)
        except (OSError, ValueError, AttributeError, RecursionError):
            return None
        return value if isinstance(value, str) else None

    vite = read('package-lock.json', 'packages', 'node_modules/vite', 'engines', 'node')
    declared = read('package.json', 'engines', 'node', default='')  # Magma does not have to declare one
    return [vite] if declared == '' else [vite, declared]


def go_constraints(root):
    """Read the oldest Go version which Sandcat's module accepts."""
    try:
        module = (root / 'plugins' / 'sandcat' / 'gocat' / 'go.mod').read_text(encoding='utf-8')
    except (OSError, ValueError):
        return [None]
    match = re.search(r'^go\s+(\d+\.\d+(?:\.\d+)?)\s*$', module, re.MULTILINE)
    return [f'>={match.group(1)}'] if match else [None]


def check_tool(name, command, remedy, constraints=()):
    """Probe only fixed version commands, without a shell or network requests."""
    executable = shutil.which(command[0])
    if executable is None:
        return Check(name, 'WARN', f'{name} is not available on PATH.', remedy)
    # Keep go from downloading or switching to the toolchain which a go.mod or go.work asks for.
    environment = {**os.environ, 'GOTOOLCHAIN': 'local'}
    try:
        result = subprocess.run(
            [executable, *command[1:]], capture_output=True, text=True,
            encoding='utf-8', errors='replace', timeout=5, check=False, env=environment,
        )
    except (OSError, subprocess.TimeoutExpired):
        return Check(name, 'WARN', f'Could not query the {name} version.', remedy)
    # A prerelease such as v24.0.0-rc.1 or go1.25rc1 is not compared with the ranges.
    prefix = r'go version go' if command[0] == 'go' else r'v?'
    match = re.match(prefix + r'(\d+\.\d+(?:\.\d+)?)(?=\s|$)', result.stdout)
    if result.returncode or not match:
        return Check(name, 'WARN', f'Could not determine the {name} version.', remedy)
    installed = match.group(1)
    outcomes = {constraint: version_satisfies(installed, constraint) for constraint in constraints}
    unmet = [constraint for constraint, outcome in outcomes.items() if outcome is False]
    if unmet:  # certain, whatever the ranges which could not be checked say
        return Check(name, 'WARN', f'{name} {installed} does not satisfy {" and ".join(unmet)}.', remedy)
    if None in constraints:
        return Check(name, 'WARN', f'{name} {installed} is available; not all version requirements could be read.', remedy)
    if None in outcomes.values():
        return Check(name, 'WARN', f'{name} {installed} is available; the doctor cannot evaluate all version requirements.', remedy)
    satisfied = f' and satisfies {" and ".join(constraints)}' if constraints else ''
    return Check(name, 'PASS', f'{name} {installed} is available{satisfied}.')


def check_plugin(path, enabled):
    """Check one plugin without importing it; FAIL only for what makes the server exit."""
    name = f'plugin:{path.name}'
    if os.path.isfile(path / 'hook.py'):
        return Check(name, 'PASS', 'Plugin entrypoint is present; plugin code was not executed.')
    submodules = ('For a Git clone, run: git submodule update --init --recursive. '
                  'For a source archive, follow the README plugin-revisions.txt instructions.')
    try:
        # lstat separates an entry that is not there from one that cannot be read. A broken link still
        # lstats, so the server would still try to load it. os.path.lexists cannot tell these apart: it
        # returns False on a permission or I/O error too, which reported an unreadable entry as absent.
        os.lstat(path)
    except FileNotFoundError:
        reason = 'enabled in the configuration' if enabled else 'needed for the web interface'
        return Check(name, 'WARN', f'Plugin is {reason} but absent; the server starts without it.', submodules)
    except OSError:
        return Check(name, 'FAIL', 'Cannot read this plugin entry; a permission or I/O error hides whether it is installed.',
                     f'Grant this user read and search access to plugins/ and its entries. {submodules}')
    if not os.path.isdir(path) or path.name.startswith('__'):
        return Check(name, 'FAIL', 'Not a plugin directory; the server exits when plugins/ contains it.',
                     'Move or remove this entry from plugins/.')
    return Check(name, 'FAIL', 'Plugin entrypoint hook.py is missing or not accessible; the server exits.',
                 f'Check that this user may read the plugin directory. {submodules}')


def diagnose(root, environment='local'):
    checks = []
    supported = platform.system() in ('Linux', 'Darwin')
    checks.append(Check('platform', 'PASS' if supported else 'FAIL',
                        'Supported server platform.' if supported else 'The Caldera server requires Linux or macOS.',
                        '' if supported else 'On Windows, run Caldera and doctor inside WSL or a Linux container.'))
    supported_python = sys.version_info >= (3, 11)
    checks.append(Check('python', 'PASS' if supported_python else 'FAIL', f'Python {platform.python_version()}.',
                        '' if supported_python else 'Use Python 3.11 or later.'))
    checks.extend(check_requirements(root / 'requirements.txt', root))
    config, config_checks = load_config(root, environment)
    checks.extend(config_checks)

    # server.py attempts to load every entry of plugins/ whose name does not start
    # with a dot, including files and plugins not enabled in the config.
    plugin_dir = root / 'plugins'
    try:
        plugins = {p.name for p in plugin_dir.iterdir() if not p.name.startswith('.')}
    except OSError:
        plugins = set()
        checks.append(Check('plugins', 'FAIL', 'Cannot read the plugins directory.'))
    enabled = set(config.get('plugins', [])) if config is not None else set()
    for name in sorted(plugins | enabled | {'magma'}):
        path = plugin_dir / name
        check = check_plugin(path, name in enabled)
        checks.append(check)
        requirements = path / 'requirements.txt'
        if check.status == 'PASS' and os.path.exists(requirements):
            # The server logs a plugin which cannot be loaded and carries on.
            checks.extend(check_requirements(requirements, root, required=False))

    # LDAP dependencies live outside core requirements.
    if config is not None and config.get('ldap') and os.path.isfile(root / 'requirements-ldap.txt'):
        checks.extend(check_requirements(root / 'requirements-ldap.txt', root, required=False))

    if os.path.isfile(plugin_dir / 'magma' / 'dist' / 'index.html'):
        checks.append(Check('web-ui', 'PASS', 'Magma dist/index.html is present.'))
    else:
        checks.append(Check('web-ui', 'WARN', 'The built Magma web interface is missing; the server starts without it.',
                            'After installing dependencies and plugins, run: python3 server.py --build'))
        checks.append(check_tool('Node.js', ['node', '--version'], 'Install a Node.js version supported by plugins/magma.',
                                 node_constraints(root)))
        checks.append(check_tool('npm', ['npm', '--version'], 'Install npm to build the Magma web interface.'))
    checks.append(check_tool('Go', ['go', 'version'], 'Install Go to compile Go-based agents, in the version plugins/sandcat/gocat/go.mod asks for.',
                             go_constraints(root)))

    for directory in ('conf', 'data', 'data/results', 'data/payloads'):
        path = root / directory
        accessible = os.path.isdir(path) and os.access(path, os.R_OK | os.W_OK | os.X_OK)
        checks.append(Check(directory, 'PASS' if accessible else 'FAIL',
                            'Directory access check passed.' if accessible else 'Directory is missing or not accessible for reading/writing.',
                            '' if accessible else 'Restore this directory and grant the server user access.'))
    return checks


def main(argv=None):
    parser = argparse.ArgumentParser(description='Diagnose a Caldera installation without starting the server or modifying its files.')
    parser.add_argument('-E', '--environment', default='local', help='Configuration name in conf/ (default: local, falling back to default).')
    parser.add_argument('--json', action='store_true', help='Print a JSON report instead of text.')
    args = parser.parse_args(argv)
    if not re.fullmatch(r'[A-Za-z0-9_-]+', args.environment):
        parser.error('environment must be a configuration name, not a path')
    checks = diagnose(ROOT, args.environment)
    summary = {status: sum(c.status == status for c in checks) for status in ('PASS', 'WARN', 'FAIL')}
    if args.json:
        print(json.dumps({'checks': [asdict(check) for check in checks], 'summary': summary}, indent=2))
    else:
        print('Caldera installation doctor')
        for check in checks:
            print(f'[{check.status}] {check.name}: {check.message}')
            if check.remedy:
                print(f'       {check.remedy}')
        print(f"\n{summary['PASS']} passed, {summary['WARN']} warnings, {summary['FAIL']} failed.")
    return int(summary['FAIL'] > 0)


if __name__ == '__main__':
    sys.exit(main())
