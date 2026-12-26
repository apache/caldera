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

import ast
import re
from pathlib import Path

ROOT = Path(__file__).parents[2]

# Logging keeps the format string and its arguments apart and only joins them when a record is
# emitted (record.getMessage() runs msg % args). A call that passes arguments but whose format
# string has the wrong number of placeholders therefore raises while a record is being logged,
# and that error is swallowed: the message, and whatever it was meant to show, is lost.
LOG_METHODS = {'debug', 'info', 'warning', 'warn', 'error', 'exception', 'critical'}
LOG_RECEIVERS = {'log', '_log', 'logger', 'logging'}
# A printf-style conversion specifier; '%%' is an escaped literal percent, not a placeholder.
CONVERSION = re.compile(r'%(?:\((?P<key>[^)]*)\))?[-+ #0]*(?:\*|\d+)?(?:\.(?:\*|\d+))?[diouxXeEfFgGcrsab%]')

# 116 literal-message logging calls were found on 2026-12-26. The floor guards against the scan
# silently finding nothing (a broken walk or matcher); lower it only with a written reason.
MINIMUM_SCANNED = 100


def _receiver(attribute):
    """The name the logging method is called on, e.g. 'log' for self.log.error(...)."""
    target = attribute.value
    if isinstance(target, ast.Attribute):
        return target.attr
    if isinstance(target, ast.Name):
        return target.id
    return None


def _placeholders(fmt):
    """(number of positional placeholders, whether any mapping-style placeholder is present)."""
    positional, mapping = 0, False
    for found in CONVERSION.finditer(fmt):
        if found.group(0) == '%%':
            continue
        if found.group('key') is not None:
            mapping = True
        else:
            positional += 1
    return positional, mapping


def _logging_calls():
    """Every logging call in core whose message is a literal string, found from the source itself."""
    for path in sorted((ROOT / 'app').rglob('*.py')):
        tree = ast.parse(path.read_text(encoding='utf-8'), str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
                continue
            if node.func.attr not in LOG_METHODS or _receiver(node.func) not in LOG_RECEIVERS:
                continue
            positional_args = [arg for arg in node.args if not isinstance(arg, ast.Starred)]
            if not positional_args:
                continue
            message = positional_args[0]
            if isinstance(message, ast.Constant) and isinstance(message.value, str):
                yield path.relative_to(ROOT), node.lineno, message.value, positional_args[1:]


class TestLoggingFormat:

    def test_every_logging_call_has_a_placeholder_for_each_argument(self):
        """A logger given arguments must have a matching placeholder for each, so none is dropped on a failed format."""
        scanned, wrong = 0, []
        for path, lineno, fmt, extra in _logging_calls():
            scanned += 1
            positional, mapping = _placeholders(fmt)
            if mapping and len(extra) == 1:
                continue  # a single mapping argument (msg % {...}) is formatted by key, not position
            if positional != len(extra):
                wrong.append('%s:%d has %d placeholder(s) for %d argument(s): %r'
                             % (path, lineno, positional, len(extra), fmt))
        assert scanned >= MINIMUM_SCANNED, 'only %d logging calls scanned; the scan may be broken' % scanned
        assert wrong == [], 'logging format string(s) do not match their arguments:\n' + '\n'.join(wrong)
