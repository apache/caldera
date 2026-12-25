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

import re
import shutil
import string
import subprocess
import sys
import unicodedata
from pathlib import Path

import pytest
import yaml

from app.objects.secondclass.c_fact import Fact, OriginType, escape_ref, stands_in_quotes
from app.utility.base_planning_svc import BasePlanningService

PLUGINS = Path(__file__).parents[2] / 'plugins'
ASCII = [chr(code) for code in range(1, 128) if not chr(code).isalnum()]  # no program can be given a NUL
LINE_BREAKS = '\r\n'
WHITE_SPACE = ''.join(filter(str.isspace, map(chr, range(sys.maxunicode + 1))))
SPACE = ' '
# Every sign, space and control character that is not in ASCII.
OTHERS = [char for char in map(chr, range(128, sys.maxunicode + 1)) if unicodedata.category(char)[0] in 'PSZ' or unicodedata.category(char) in ('Cc', 'Cf')]
LIKE_SH = [name for name, shell in escape_ref.items() if shell['escape_prefix'] == '\\' and shutil.which(name)]
LIKE_POWERSHELL = [name for name, shell in escape_ref.items() if shell['escape_prefix'] == '`']

# Names of executors that start no shell, of Sandcat and of plugins. Core does not change a value for them. The code does not tell this.
NO_SHELL = {'proc', 'native', 'osa', 'python2', 'python3', 'donut_amd64', 'shellcode_386', 'shellcode_amd64', 'elasticsearch'}

# What the program that reads the command takes for more than a letter outside quotes. The code does not tell this. A comma is not
# here: it makes a list for PowerShell, which a program gets as one argument, and users give such lists.
POWERSHELL_READS = {*'`"\'$(){};|&<>#@', *'\u2018\u2019\u201a\u201b\u201c\u201d\u201e', *WHITE_SPACE}
CMD_READS = set('^&|<>()"\r\n')

# Places of a value in a command for sh: outside quotes, in quotes, and outside again within or after quotes.
PLACES = ['record #{x.y}', 'record a#{x.y}b', 'record "#{x.y}"', "record '#{x.y}'", 'record "a b"#{x.y}\'c d\'', 'record "$(record #{x.y})"',
          'record "$(record "#{x.y}")"', 'record "it\'s" #{x.y} "it\'s"', "record \\' #{x.y} \\'", '( record #{x.y} )', '{ record #{x.y}; }', 'record "$#{x.y}"',
          'record "$(record \'"\')" #{x.y} \'"\'', "record '#{x.y}' #{x.y} '#{x.y}'", 'x=#{x.y}; record "$x"', 'record ${0+#{x.y}}', 'if record #{x.y}; then record 1; fi']

# The start of a command, and whether what comes next stands in quotes.
STARTS = {
    'sh': {'x ': False, 'x "': True, "x '": True, 'x "a" ': False, "x 'a' ": False, 'x \\"': False, "x \\'": False, 'x "\\"': True, "x '\\'": False, 'x "it\'s" ': False,
           "x '\"' ": False, 'x "$(y ': False, 'x "$(y) ': True, 'x "$(y "': True, 'x "$(y "a" ': False, 'x "$(y (z) ': False, 'x "(': True, 'x "\\$(': True, 'x "`y ': False,
           'x "`y` ': True, 'x "$': False, 'x "a’b" ': False, 'x a’b ': False},
    'psh': {'x ': False, 'x "': True, "x '": True, 'x "`"': True, "x '`'": False, 'x "$(y ': False, 'x "$(y) ': True, 'x "it\'s" ': False, 'x “': True, 'x “a" ': False,
            "x ‘a' ": False, 'x "a’b" ': False, "x 'it''s": True, 'x "$': False},
    'cmd': {'x ': False, 'x "': True, 'x "a" ': False, "x '": False, 'x ^"': False, 'x "^" ': False, 'x "(': True}}

# Runs each command and prints what it starts, also within quotes. Everything that a command could start is a stand-in.
RUN_EACH = '''exec 3>&1
record() { { printf 'record'; for argument; do printf '<%s>' "$argument"; done; printf '\\0'; } >&3; }
other() { printf 'other\\0' >&3; }
for text; do (eval "$text") >/dev/null 2>&1; printf '\\0end\\0'; done'''


async def build(command, value, executor, **fact):
    text, _, _ = await BasePlanningService._build_single_test_variant(command, [Fact('x.y', value, **fact)], executor)
    return text


def without_line_breaks(value):
    return re.sub('[%s]' % LINE_BREAKS, '', value)


def read_bare(executor, text):
    """Take a value back out of a command as its shell reads it outside quotes, with what is left of it that the shell reads as more than letters."""
    prefix = re.escape(escape_ref[executor]['escape_prefix'])
    return re.sub('%s(.)' % prefix, lambda match: match.group(1), text), re.sub('%s.' % prefix, '', text)


@pytest.fixture(params=[(name, called) for name in LIKE_SH for called in dict.fromkeys((name, 'sh'))], ids=' as '.join)
def shell(request, tmp_path):
    """A shell of this machine by its own name and as sh, and what a command starts in it."""
    name, called = request.param

    def run(*texts):
        result = subprocess.run([called, '-c', RUN_EACH, called, *texts], executable=shutil.which(name), cwd=tmp_path, env=dict(PATH=''), capture_output=True, timeout=300)
        return [[part for part in output.split('\0') if part] for output in result.stdout.decode().split('\0end\0')[:-1]]
    run.executor = name
    return run


class TestValuesInShells:
    """What is reported as a value stays one value in the command that it goes into, whatever its characters are."""

    def test_the_characters_and_shells_are_found(self):
        assert set(string.punctuation + string.whitespace) <= set(ASCII) and len(ASCII) >= 65 and len(OTHERS) > 5000
        assert {'sh', 'psh', 'pwsh', 'cmd'} <= set(escape_ref) and LIKE_SH and len(LIKE_POWERSHELL) >= 2

    async def test_a_program_gets_the_value_as_one_argument(self, shell):
        values = [value % {'c': char} for char in ASCII for value in ('a%(c)sother%(c)sb', '%(c)sother', "a%(c)sother'%(c)sother%(c)s")]
        values = [value.strip(WHITE_SPACE.replace(SPACE, '')) for value in values] + [SPACE, ''.join(OTHERS).strip()]
        started = shell(*[await build('record #{x.y}', value, shell.executor) for value in values])
        assert len(started) == len(values)
        assert [(value, found) for value, found in zip(values, started) if found != ['record<%s>' % without_line_breaks(value)]] == []

    async def test_a_command_starts_the_same_programs_wherever_the_value_stands(self, shell):
        """A quote mark in a value can leave a command that the shell refuses. Then nothing is started."""
        values = ['%sother%sother' % (char, char) for char in ASCII] + ["%s;other;%s'other" % (start, start) for start in ("'", '"', '`', '$(', '\\', '"\'')]
        for place in PLACES:
            started = shell(*[await build(place, value, shell.executor) for value in values])
            assert len(started) == len(values) and ['record' in ''.join(found) for found in started].count(True) > len(values) / 2
            assert [(place, value, found) for value, found in zip(values, started) if any(not part.startswith('record') for part in found)] == []

    async def test_a_program_gets_a_value_in_quotes_as_it_is(self, shell):
        """A shell reads these characters in quotes as they are, and it would keep the escape character."""
        value = 'a%sb' % ''.join(char for char in escape_ref[shell.executor]['bare'] if char not in escape_ref[shell.executor]['quotes'])
        commands = [start + '#{x.y}' + end for start, end in (('record "', '"'), ("record '", "'"), ('record "$(record 1)', '"'), ('record "it\'s ', '"'), ('record ${0+"', '"}'))]
        for command, started in zip(commands, shell(*[await build(command, value, shell.executor) for command in commands]), strict=True):
            assert value in started[-1], command

    async def test_a_real_program_gets_the_value(self, tmp_path):
        program, value = tmp_path / 'record', 'a%sother' % ''.join(ASCII)
        program.write_text('#!/bin/sh\nprintf "<%s>" "$@"')
        program.chmod(0o755)
        for name in LIKE_SH:
            text = await build('record #{x.y}', value, name)
            result = subprocess.run([shutil.which(name), '-c', text], cwd=tmp_path, env=dict(PATH=str(tmp_path)), capture_output=True, timeout=60)
            assert (result.stdout.decode(), result.stderr) == ('<%s>' % without_line_breaks(value), b''), name

    @pytest.mark.parametrize('executor', LIKE_POWERSHELL)
    async def test_powershell_reads_the_value_as_letters(self, executor):
        for char in [*ASCII, *OTHERS]:
            value = 'a%sb' % char
            got, left = read_bare(executor, await build('#{x.y}', value, executor))
            assert got == without_line_breaks(value) and not set(left) & POWERSHELL_READS, repr(char)

    @pytest.mark.parametrize('origin', [None, *OriginType])
    async def test_cmd_reads_the_value_as_letters(self, origin):
        for char in [*ASCII, *OTHERS]:
            value = 'a%sb' % char
            got, left = read_bare('cmd', await build('#{x.y}', value, 'cmd', origin_type=origin))
            assert got == without_line_breaks(value) and not set(left) & CMD_READS, repr(char)

    async def test_cmd_finds_no_variable_in_what_was_reported(self):
        """cmd puts in %name% before it reads ^, so that every name has to begin with it."""
        for value in ('%temp%', '%a%%b%', 'a%b:c=%d', '%a b%', '%(%', '%', '%%', '%^%'):
            text = await build('x #{x.y}y', value, 'cmd', origin_type=OriginType.LEARNED)
            assert not [name for name in re.findall('%(?=(.*?)%)', text) if not name.startswith('^')], text
            assert read_bare('cmd', text)[0] == 'x %sy' % value

    @pytest.mark.parametrize('origin', [None, *(origin for origin in OriginType if origin is not OriginType.LEARNED)])
    async def test_a_user_can_name_a_variable_of_cmd(self, origin):
        assert await build('dir #{x.y}', '%temp%\\a', 'cmd', origin_type=origin) == 'dir %temp%\\a'

    @pytest.mark.parametrize('executor', escape_ref)
    async def test_in_quotes_only_the_characters_change_that_always_did(self, executor):
        """In quotes a shell reads the others as they are, and it would keep the escape character."""
        shell = escape_ref[executor]
        value = without_line_breaks('a%sb' % ''.join(char for char in shell['bare'] if char not in shell['quotes']))
        for quote in {closer for closer in shell['quotes'].values()}:
            assert await build('x %s#{x.y}%s #{x.y}' % (quote, quote), value, executor) == 'x %s%s%s %s' % (quote, value, quote, Fact('x.y', value).escaped(executor))

    @pytest.mark.parametrize('executor', escape_ref)
    def test_quotes_are_read_as_the_shell_does(self, executor):
        starts = STARTS[next(name for name in STARTS if escape_ref[name]['escape_prefix'] == escape_ref[executor]['escape_prefix'])]
        assert {start: stands_in_quotes(start, executor, ['a']) for start in starts} == starts
        assert not [mark for mark in escape_ref[executor]['quotes'] for start in starts if stands_in_quotes(start, executor, ['a', 'b%sc' % mark])]

    def test_an_executor_without_a_shell_has_no_quotes(self):
        assert not stands_in_quotes('x "', 'proc', [])

    @pytest.mark.parametrize('executor', escape_ref)
    async def test_other_characters_do_not_change(self, executor):
        special = {*escape_ref[executor]['special'], *escape_ref[executor]['bare'], *LINE_BREAKS}
        for char in {*ASCII, *OTHERS} - special:
            assert await build('x #{x.y} y', 'a%sb' % char, executor) == 'x a%sb y' % char

    @pytest.mark.parametrize('executor', [*escape_ref, 'proc'])
    async def test_the_value_of_the_fact_stays(self, executor):
        fact = Fact('x.y', 'a;b\r\n(c)\t')
        fact.escaped(executor)
        assert fact.value == 'a;b\r\n(c)\t'

    def test_every_executor_of_an_ability_is_known(self):
        files, loader = list(PLUGINS.glob('*/data/abilities/**/*.yml')), getattr(yaml, 'CSafeLoader', yaml.SafeLoader)
        if not files:
            pytest.skip('No plugin with abilities is here')
        abilities = [ability for path in files for ability in yaml.load(path.read_text(), Loader=loader)]
        keys = [key for ability in abilities for executors in (ability.get('platforms') or {}).values() for key in executors]
        keys += [executor['name'] for ability in abilities for executor in ability.get('executors') or ()]
        names = {name.strip() for key in keys for name in key.split(',')}
        assert names and not names - set(escape_ref) - NO_SHELL
