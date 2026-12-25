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

"""Watches the files that take the place of others."""

import contextlib
import os
from unittest import mock


@contextlib.contextmanager
def watched_swaps():
    """-> A list. It gets each file that takes the place of another one in here, as its path and whether the disk had all of the new
    content by then. Without that, a power cut can leave an empty file there on some file systems, and the old one is gone."""
    def fsync(file):
        real['fsync'](file)
        found = os.fstat(file)
        on_disk[found.st_ino] = found.st_size

    def swap(name):
        def watch(source, target, **options):
            new, replaces = os.stat(source), os.path.exists(target)
            real[name](source, target, **options)
            if replaces:
                swaps.append((os.path.relpath(target), on_disk.get(new.st_ino) == new.st_size))
        return watch

    swaps, on_disk, real = [], {}, {name: getattr(os, name) for name in ('fsync', 'replace', 'rename')}
    with mock.patch.multiple(os, fsync=fsync, replace=swap('replace'), rename=swap('rename')):
        yield swaps
