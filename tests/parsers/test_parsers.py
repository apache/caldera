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

import importlib
import pkgutil

import app.learning
from app.learning.p_ip import Parser as p_ip
from app.learning.p_path import Parser as p_path
from app.utility.base_parser import BaseParser


def _discover_learning_parsers():
    """Instantiate every learning Parser found under app.learning at run time."""
    parsers = []
    for module_info in pkgutil.iter_modules(app.learning.__path__):
        module = importlib.import_module(f'app.learning.{module_info.name}')
        parser_class = getattr(module, 'Parser', None)
        if parser_class is not None:
            parsers.append(parser_class())
    return parsers


def _learning_parser_for_trait(trait):
    """Return the discovered learning parser that emits the given trait."""
    for parser in _discover_learning_parsers():
        if getattr(parser, 'trait', None) == trait:
            return parser
    raise AssertionError(f'no learning parser emits trait {trait!r}')


class TestFile:

    def test_ip(self):
        parser = p_ip()
        results = list(parser.parse('this ip 10.1.2.3 and 5.3.4.6 will be parsed, but 0.0.0.0, 1.2.3 and 127.0.0.1 will not'))
        assert len(results) == 2
        assert '10.1.2.3' in [r.value for r in results]
        assert '5.3.4.6' in [r.value for r in results]

    def test_path(self):
        parser = p_path()
        results = list(parser.parse('first /some/file/path/one.txt for linux and '
                                    '/Users/tricky/rsc.io_quote_v1.5.1.txt'))
        assert len(results) == 2
        assert '/some/file/path/one.txt' in [r.value for r in results]
        assert '/Users/tricky/rsc.io_quote_v1.5.1.txt' in [r.value for r in results]


def test_path_with_one_character_extension():
    results = p_path().parse('built /tmp/main.c and /tmp/main.o')
    assert [r.value for r in results] == ['/tmp/main.c', '/tmp/main.o']


def test_path_parser_captures_every_extension_length():
    # Discover the file-path parser by its trait rather than importing a fixed
    # symbol, so the check follows whichever learning parser owns host.file.path
    # and covers the whole class: a path dropped because of its extension length.
    parser = _learning_parser_for_trait('host.file.path')
    for ext_length in range(1, 6):
        extension = 'a' * ext_length
        unix_path = f'/var/log/report.{extension}'
        windows_path = f'C:\\logs\\report.{extension}'
        for path in (unix_path, windows_path):
            values = [fact.value for fact in parser.parse(f'wrote {path} to disk')]
            assert path in values, (ext_length, path, values)


def test_line_drops_blank_windows_lines():
    result = BaseParser.line('a\r\n\r\nb\r\n')
    assert result == ['a', 'b']
    assert '' not in result


def test_line_is_line_ending_agnostic():
    # The whole class: blank-line dropping must not depend on the line ending,
    # and no empty string may leak through for any ending style.
    content = ['alpha', 'beta', 'gamma']
    pieces = ['', 'alpha', '', '', 'beta', 'gamma', '']
    results = {}
    for ending in ('\n', '\r\n'):
        result = BaseParser.line(ending.join(pieces))
        assert '' not in result, (repr(ending), result)
        assert result == content, (repr(ending), result)
        results[ending] = result
    assert results['\n'] == results['\r\n']
