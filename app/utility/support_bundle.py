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
"""Collect an allowlisted support report; raw configuration/logs stay local."""
import argparse
import hashlib
import io
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import zipfile
from datetime import datetime, timezone
from importlib import metadata
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
MAX_CONFIG = 1024 * 1024
MAX_LOG = 1024 * 1024
PLUGINS = ('access', 'atomic', 'builder', 'compass', 'debrief', 'emu', 'fieldmanual', 'gameboard',
           'human', 'magma', 'manx', 'response', 'sandcat', 'ssl', 'stockpile', 'training')
PACKAGES = ('aiohttp', 'aiohttp-apispec', 'aiohttp-jinja2', 'aiohttp-session', 'aiohttp-security',
            'argon2-cffi', 'cryptography', 'jinja2', 'PyYAML', 'marshmallow', 'packaging', 'websockets', 'rich',
            'dirhash', 'dnspython', 'asyncssh', 'aioftp', 'croniter', 'setuptools',
            'Markdown', 'reportlab', 'lxml', 'svglib', 'Sphinx', 'sphinx-rtd-theme', 'myst-parser', 'ldap3', 'pyasn1', 'docker')
NUMBERS = {'port': (1, 65535), 'ability_refresh': (1, 2147483647),
           'client_max_size_mb': (1, 2147483647), 'api_upload_max_size_mb': (1, 2147483647)}
MAX_SESSION_DAYS = 2147483647
# The server converts quoted decimals such as "64" for these settings, so they are values it really applies.
DECIMAL = re.compile(r'[0-9]{1,10}')
FRACTIONAL = re.compile(r'[0-9]{1,10}\.[0-9]{1,10}')
CATEGORIES = {'missing_plugin': 'Problem locating the', 'plugin_import_error': 'Error importing plugin',
              'plugin_enable_error': 'Error enabling plugin', 'ui_missing': 'Magma plugin dist not found',
              'permission_error': 'PermissionError', 'missing_module': 'ModuleNotFoundError',
              'traceback': 'Traceback (most recent call last)'}


def safe_version(value):
    """Return value if it is a plain version number, such as '3.12.1', else None, so that no other text gets into the report."""
    if isinstance(value, str) and re.fullmatch(r'\d+(?:\.\d+){1,3}(?:(?:a|b|rc)\d+)?', value):
        return value
    return None


def present(path, directory=False):
    """Tell whether path is a file, or a folder if directory is True. None if the system does not allow a look at it."""
    try:
        return path.is_dir() if directory else path.is_file()
    except OSError:
        return None


def probe(command, root, pattern):
    """Run a program for at most five seconds, and take from its output only what a pattern allows.

    :param command: list of the program and its arguments
    :param root: the folder that it runs in
    :param pattern: regular expression; its first group is the value
    :return: dict of `status`, which is 'available', 'unavailable' or 'missing', and `value`, which is None unless it is available
    """
    executable = shutil.which(command[0])
    if executable is None:
        return {'status': 'missing', 'value': None}
    environment = dict(os.environ, GOTOOLCHAIN='local', GIT_OPTIONAL_LOCKS='0')
    for option in ('NODE_OPTIONS', 'NODE_PATH', 'GIT_DIR', 'GIT_WORK_TREE', 'GIT_INDEX_FILE'):
        environment.pop(option, None)
    try:
        result = subprocess.run([executable, *command[1:]], cwd=root, env=environment, stdin=subprocess.DEVNULL,
                                capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=5, check=False)
        match = re.search(pattern, result.stdout) if result.returncode == 0 else None
        return {'status': 'available' if match else 'unavailable', 'value': match.group(1) if match else None}
    except (OSError, subprocess.TimeoutExpired):
        return {'status': 'unavailable', 'value': None}


def environment_report(root):
    """Collect the system, the git commit, and the versions of Caldera, Python, the Python packages and the tools.

    :param root: the folder of Caldera
    :return: dict for environment.json; what is not known is None or 'other', and each tool has 'available', 'missing' or 'unavailable' as its status
    """
    packages = {}
    for name in PACKAGES:
        try:
            packages[name] = safe_version(metadata.version(name))
        except (metadata.PackageNotFoundError, OSError, ValueError):
            packages[name] = None
    try:
        version_path = root / 'app/version.py'
        if not present(version_path):
            raise OSError
        with version_path.open('rb') as source:
            version_source = source.read(MAX_CONFIG).decode('utf-8')
        match = re.search(r'^__version__\s*=\s*[\'\"](\d+\.\d+\.\d+)[\'\"]\s*$', version_source, re.MULTILINE)
    except (OSError, UnicodeError):
        match = None
    system = platform.system()
    machine = platform.machine()
    return {'system': system if system in ('Linux', 'Darwin', 'Windows') else 'other',
            'architecture': machine if machine in ('x86_64', 'AMD64', 'aarch64', 'arm64') else 'other',
            'python': safe_version(platform.python_version()), 'virtual_environment': sys.prefix != sys.base_prefix,
            'caldera_version': match.group(1) if match else None, 'python_packages': packages,
            # Git also searches parent folders. The prefix line is empty only when root is the top of the
            # repository, so the commit of an unrelated enclosing repository is never reported.
            'revision': probe(['git', 'rev-parse', '--show-prefix', 'HEAD'], root, r'\A\n([a-f0-9]{40})\s*\Z'),
            'tools': {'node': probe(['node', '--version'], root, r'\Av?(\d+\.\d+\.\d+)(?=\s|$)'),
                      'npm': probe(['npm', '--version'], root, r'\A(\d+\.\d+\.\d+)(?=\s|$)'),
                      'go': probe(['go', 'version'], root, r'\Ago version go(\d+\.\d+(?:\.\d+)?)(?=\s|$)')}}


def session_days(value):
    """Return the positive, possibly fractional number of days the server applies, or None."""
    if type(value) is str and (DECIMAL.fullmatch(value) or FRACTIONAL.fullmatch(value)):
        value = float(value) if '.' in value else int(value)
    return value if type(value) in (int, float) and 0 < value <= MAX_SESSION_DAYS else None


def numeric_configuration(config):
    """Report the settings that are numbers, such as `port`, if their value is in the valid range.

    :param config: dict of the main settings
    :return: dict with the names and values of the valid ones, and with only the names of the others
    """
    report = {'numeric_settings': {}, 'invalid_numeric_fields': []}
    for name, (minimum, maximum) in NUMBERS.items():
        if name not in config:
            continue
        value = config[name]
        if type(value) is str and DECIMAL.fullmatch(value):
            value = int(value)
        if type(value) is int and minimum <= value <= maximum:
            report['numeric_settings'][name] = value
        else:
            report['invalid_numeric_fields'].append(name)
    if 'session_expiration_days' in config:
        days = session_days(config['session_expiration_days'])
        if days is None:
            report['invalid_numeric_fields'].append('session_expiration_days')
        else:
            report['numeric_settings']['session_expiration_days'] = days
    return report


def plugin_configuration(config):
    """Tell which plugins of Caldera the settings turn on. A name in the setting `plugins` that is not in PLUGINS is not reported.

    :param config: dict of the main settings
    :return: dict with these names, and whether the setting is a list and was too long to look at all of it
    """
    report = {}
    plugins = config.get('plugins')
    report['plugins_is_list'] = isinstance(plugins, list)
    report['known_enabled_plugins'] = sorted({name for name in (plugins[:64] if isinstance(plugins, list) else [])
                                             if isinstance(name, str) and name in PLUGINS})
    report['plugin_list_truncated'] = isinstance(plugins, list) and len(plugins) > 64
    return report


def project_configuration(config):
    """Project trusted field names and bounded values, never arbitrary text."""
    report = {'status': 'readable', **numeric_configuration(config), **plugin_configuration(config)}
    host = config.get('host')
    report['host_binding'] = 'loopback' if host in ('localhost', '127.0.0.1', '::1') else 'other_or_unspecified'
    report['credential_fields_present'] = {name: name in config for name in ('api_key_red', 'api_key_blue', 'encryption_key', 'crypt_salt', 'users')}
    return report


def configuration_report(root, environment):
    """Read a settings file and report what it holds without its texts.

    :param root: the folder of Caldera
    :param environment: the name of a file in conf without .yml; for 'local', default.yml is read if there is no local.yml
    :return: dict with `status`, which is 'readable' or says why nothing else is reported
    """
    path = root / 'conf' / f'{environment}.yml'
    fallback = environment == 'local' and present(path) is False
    if fallback:
        path = root / 'conf/default.yml'
    try:
        import yaml
    except ImportError:
        return {'status': 'yaml_parser_unavailable'}
    try:
        if not present(path):
            return {'status': 'unreadable_or_invalid_yaml'}
        with path.open('rb') as source:
            contents = source.read(MAX_CONFIG + 1)
        if len(contents) > MAX_CONFIG:
            return {'status': 'too_large'}
        config = yaml.safe_load(contents.decode('utf-8'))
    except (OSError, ValueError, KeyError, IndexError, AttributeError, yaml.YAMLError, RecursionError):
        # KeyError, IndexError and AttributeError come from explicit tags which do not fit their value, such as !!bool word.
        return {'status': 'unreadable_or_invalid_yaml'}
    if not isinstance(config, dict):
        return {'status': 'invalid_mapping'}
    report = project_configuration(config)
    report['used_default_fallback'] = fallback
    return report


def log_report(path):
    """Summarize a bounded log tail. Neither lines nor filenames leave the host."""
    try:
        if not present(path):
            return {'status': 'unreadable'}
        with path.open('rb') as source:
            size = source.seek(0, os.SEEK_END)
            source.seek(max(0, size - MAX_LOG))
            text = source.read(MAX_LOG).decode('utf-8', errors='replace')
    except OSError:
        return {'status': 'unreadable'}
    levels = {level: len(re.findall(r'\b' + level + r'\b', text)) for level in ('ERROR', 'WARNING', 'INFO', 'DEBUG', 'CRITICAL')}
    return {'status': 'summarized', 'tail_truncated': size > MAX_LOG, 'severity_token_counts': levels,
            'category_counts': {name: text.count(marker) for name, marker in CATEGORIES.items()}}


def collect(root, environment='local', logs=()):
    """Put together everything that the support bundle has. Nothing is written here.

    :param root: the folder of Caldera
    :param environment: the name of the settings file, see configuration_report()
    :param logs: paths of log files; each gets a summary without its lines and its name
    :return: dict from the name of each JSON file in the bundle to its content
    """
    entries = {'environment.json': environment_report(root), 'configuration.json': configuration_report(root, environment),
               'plugins.json': {name: {'entrypoint_present': present(root / 'plugins' / name / 'hook.py')} for name in PLUGINS}}
    entries['plugins.json']['magma']['built_index_present'] = present(root / 'plugins/magma/dist/index.html')
    entries['filesystem.json'] = {}
    for name in ('conf', 'data', 'data/results', 'data/payloads'):
        entries['filesystem.json'][name] = {'directory_present': present(root / name, directory=True),
                                            'current_process_access': os.access(root / name, os.R_OK | os.W_OK | os.X_OK)}
    for number, path in enumerate(logs, 1):
        entries[f'logs/summary-{number}.json'] = log_report(path)
    entries['manifest.json'] = {'schema_version': 1, 'created_utc': datetime.now(timezone.utc).isoformat(),
                                'privacy': 'Allowlisted metadata and log counts only; no raw source text.',
                                'omitted': ['raw configurations', 'raw logs', 'environment variables', 'usernames', 'hostnames',
                                            'credentials', 'sessions', 'operation data', 'payloads', 'Git remotes', 'unlisted packages']}
    return entries


def write_bundle(output, entries):
    """Create exclusively, requesting mode 0600 on POSIX; never overwrite files."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
        for name, report in entries.items():
            # ZipInfo has a fixed date. The default is local time, which next to created_utc reveals the time zone.
            archive.writestr(zipfile.ZipInfo(name), json.dumps(report, indent=2).encode('utf-8'), compress_type=zipfile.ZIP_DEFLATED)
    payload = buffer.getvalue()
    descriptor = os.open(output, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        with os.fdopen(descriptor, 'wb') as stream:
            stream.write(payload)
    except (OSError, ValueError, zipfile.BadZipFile):
        output.unlink(missing_ok=True)
        raise
    return hashlib.sha256(payload).hexdigest()


def main(argv=None):
    """Run the command line: show the report as JSON, or write it to a new ZIP file if there is an --output.

    :param argv: list of arguments; None for those of the process
    :return: the exit code: 0, or 1 if the file cannot be written
    :raises SystemExit: the arguments are not valid, or ask for the help
    """
    parser = argparse.ArgumentParser(description='Preview allowlisted support diagnostics or create a ZIP. Raw logs and configurations are excluded.')
    parser.add_argument('-E', '--environment', default='local', help='Configuration name in conf/ (default local, falling back to default).')
    parser.add_argument('--log', action='append', type=Path, default=[], help='Summarize a log tail; repeat up to five times. Text and filenames are excluded.')
    parser.add_argument('--output', type=Path, help='Create this new .zip file. Without --output, print the report preview as JSON.')
    args = parser.parse_args(argv)
    if not re.fullmatch(r'\w[\w-]*', args.environment, flags=re.ASCII):
        parser.error('environment must be a configuration name, not a path')
    if len(args.log) > 5:
        parser.error('at most five log files may be summarized')
    if args.output and args.output.suffix.lower() != '.zip':
        parser.error('output must have a .zip extension')
    entries = collect(ROOT, args.environment, args.log)
    if args.output is None:
        print(json.dumps(entries, indent=2))
        return 0
    try:
        digest = write_bundle(args.output, entries)
    except OSError:
        print('Cannot create archive. Choose a new filename in an existing writable directory.', file=sys.stderr)
        return 1
    print(f'Created {args.output}; {len(entries)} JSON reports; SHA-256 {digest}. No files were uploaded.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
