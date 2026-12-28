#!/usr/bin/env python3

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

"""Install the Font Awesome Free 5.15.3 web fonts used by the web interface.

static/css/lib/fa-all.min.css draws its icons with these fonts. They are licensed
under the SIL Open Font License 1.1 and are not part of the Apache Caldera source
release. This script downloads the @fortawesome/fontawesome-free 5.15.3 package from
the npm registry, checks it against the SHA-512 digest the registry publishes for
it, and copies the 15 font files and the package's LICENSE.txt into
static/css/webfonts/.

Usage:
  python3 tools/fetch_webfonts.py                    download the package and install
  python3 tools/fetch_webfonts.py --from-file PKG    install from a copy of the package
  python3 tools/fetch_webfonts.py --check            only report whether they are installed
"""
import argparse
import base64
import hashlib
import io
import os
import shutil
import subprocess
import sys
import tarfile
import urllib.request

PACKAGE_URL = 'https://registry.npmjs.org/@fortawesome/fontawesome-free/-/fontawesome-free-5.15.3.tgz'
# The "integrity" value of @fortawesome/fontawesome-free 5.15.3 in the npm registry.
PACKAGE_INTEGRITY = 'sha512-rFnSUN/QOtnOAgqFRooTA3H57JLDm0QEG/jPdk+tLQNL/eWd+Aok8g3qCI+Q1xuDPWpGW/i9JySpJVsq8Q0s9w=='
FONT_FILES = ['fa-%s.%s' % (face, ext)
              for face in ('brands-400', 'regular-400', 'solid-900')
              for ext in ('eot', 'svg', 'ttf', 'woff', 'woff2')]
LICENSE_FILE = 'LICENSE.txt'
DEFAULT_TARGET = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                              'static', 'css', 'webfonts')
MAX_PACKAGE_BYTES = 50 * 1024 * 1024


def download(url):
    """Fetch the package, with curl if Python cannot do it and curl is installed.

    :param url: Address of the package
    :return: Its bytes; Python stops one byte above MAX_PACKAGE_BYTES, which check_integrity refuses
    :raises OSError: Python cannot fetch it and there is no curl
    :raises subprocess.CalledProcessError: curl cannot fetch it either
    """
    try:
        # PACKAGE_URL is a fixed https URL, so bandit's URL scheme check (B310) does not apply.
        with urllib.request.urlopen(url, timeout=120) as response:  # nosec B310
            return response.read(MAX_PACKAGE_BYTES + 1)
    except OSError as error:
        curl = shutil.which('curl')
        if not curl:
            raise
        print('Python could not download the package (%s); trying curl' % error, file=sys.stderr)
        return subprocess.run([curl, '-fsSL', '--max-time', '300', url],
                              check=True, stdout=subprocess.PIPE).stdout


def check_integrity(data, integrity=PACKAGE_INTEGRITY):
    """Tell if data is the package that is expected: not too large, and with the right digest.

    :param data: Bytes of the package
    :param integrity: Algorithm and base64 digest, joined by a hyphen as the npm registry writes them
    :return: True if both are right
    """
    algorithm, _, expected = integrity.partition('-')
    actual = base64.b64encode(hashlib.new(algorithm, data).digest()).decode('ascii')
    return len(data) <= MAX_PACKAGE_BYTES and actual == expected


def read_package(data):
    """Return {file name: bytes} for the font files and the license in the package."""
    wanted = {'package/webfonts/%s' % name: name for name in FONT_FILES}
    wanted['package/%s' % LICENSE_FILE] = LICENSE_FILE
    found = {}
    with tarfile.open(fileobj=io.BytesIO(data), mode='r:gz') as package:
        for member in package.getmembers():
            if member.isfile() and member.name in wanted:
                found[wanted[member.name]] = package.extractfile(member).read()
    missing = sorted(set(wanted.values()) - set(found))
    if missing:
        raise ValueError('the package does not contain: %s' % ', '.join(missing))
    return found


def install(files, target):
    """Write the fonts and their license to a folder, which is made if it is missing. Each file is replaced only when its new one is complete.

    :param files: Content as bytes by file name, from read_package
    :param target: Folder to write to
    """
    os.makedirs(target, exist_ok=True)
    for name, content in sorted(files.items()):
        path = os.path.join(target, name)
        with open(path + '.part', 'wb') as out:
            out.write(content)
        os.replace(path + '.part', path)


def missing_fonts(target):
    """List the names in FONT_FILES that are no file in the folder target."""
    return [name for name in FONT_FILES if not os.path.isfile(os.path.join(target, name))]


def main(argv=None):
    """Install the fonts or, with --check, only report whether they are there.

    :param argv: Arguments of the command line without the name of the program; None reads those of this process
    :return: Exit code: 0 if the fonts are installed, 1 if some are missing or the package is refused
    """
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('--from-file', metavar='PKG',
                        help='use this copy of fontawesome-free-5.15.3.tgz instead of downloading it')
    parser.add_argument('--check', action='store_true', help='only report whether the fonts are installed')
    parser.add_argument('--target', default=DEFAULT_TARGET, help='install directory (default: %(default)s)')
    args = parser.parse_args(argv)

    if args.check:
        missing = missing_fonts(args.target)
        if missing:
            print('Font Awesome web fonts missing from %s: %s' % (args.target, ', '.join(missing)))
            return 1
        print('Font Awesome web fonts installed in %s' % args.target)
        return 0

    if args.from_file:
        with open(args.from_file, 'rb') as f:
            data = f.read(MAX_PACKAGE_BYTES + 1)
    else:
        print('Downloading %s' % PACKAGE_URL)
        data = download(PACKAGE_URL)
    if not check_integrity(data):
        print('The package does not match its published SHA-512 digest; nothing was installed.', file=sys.stderr)
        return 1
    try:
        files = read_package(data)
    except (tarfile.TarError, ValueError) as error:
        print('The package could not be read (%s); nothing was installed.' % error, file=sys.stderr)
        return 1
    install(files, args.target)
    print('Installed %d Font Awesome web fonts and %s in %s' % (len(FONT_FILES), LICENSE_FILE, args.target))
    return 0


if __name__ == '__main__':
    sys.exit(main())
