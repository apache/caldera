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

"""A quote mark in a value ends no quotes in a command for PowerShell.

There is no PowerShell here, so read_powershell() reads a command as about_Quoting_Rules and tokenizer.cs of PowerShell say.
"""

import itertools
import string
import sys
from pathlib import Path

import pytest
import yaml

from app.objects.secondclass.c_fact import Fact, escape_ref
from app.utility.base_planning_svc import BasePlanningService

PLUGINS = Path(__file__).parents[2] / 'plugins'
SINGLE, DOUBLE = "'\u2018\u2019\u201a\u201b", '"\u201c\u201d\u201e'  # IsSingleQuote and IsDoubleQuote in CharTraits.cs of PowerShell
MARKS = SINGLE + DOUBLE
SIGNS = set('(){};|&<>@#')  # what has a meaning between words; a comma has one too, but a user gives a list like that
CHARACTERS = {*string.punctuation, *filter(str.isspace, map(chr, range(sys.maxunicode + 1))), *MARKS}
LIKE_POWERSHELL = [name for name, shell in escape_ref.items() if shell['escape_prefix'] == '`']
OTHERS = [*(name for name in escape_ref if name not in LIKE_POWERSHELL), 'proc']

# Places of a value in a command: in each pair of quote marks, outside of them, and in quotes within quotes.
IN_SINGLE = ['x %s#{x.y}%s' % pair for pair in itertools.product(SINGLE, repeat=2)] + [
    "x 'a#{x.y}b' 'c'", "x '''#{x.y}'''", "x '#{x.y}#{x.y}'", "x '\"#{x.y}\"'", "x \"it's\" '#{x.y}'", "x `' '#{x.y}'", "x ('#{x.y}', 'a'); y 'b'",
    "x \"$(y '#{x.y}')\""]
ELSEWHERE = ['x %s#{x.y}%s' % pair for pair in itertools.product(DOUBLE, repeat=2)] + [
    'x #{x.y}', 'x a#{x.y}b', "x 'a' #{x.y} 'b'", "x \"'#{x.y}'\"", 'x "$(y #{x.y})"', 'x "$(y "#{x.y}")"']
MIXED = "x '#{x.y}' #{x.y} \"#{x.y}\" '#{x.y}'"
READ_LATER = ["x 'y #{x.y}'", "x 'y \"#{x.y}\"'", "x 'y ''#{x.y}'''", "x 'y #{x.y} \"#{x.y}\" ''#{x.y}'''"]  # the text is a command itself


def read_powershell(command, at=0, nested=False):
    """
    The words of a command. A list among them is a sign with a meaning, or the command in $().

    :return: the words, and where they end
    :raises ValueError: there are quotes without an end, so that PowerShell starts nothing
    """
    parts, word, quotes, opened = [], None, '', 0
    while at < len(command):
        sign, after = command[at], command[at + 1:at + 2]
        at += 1
        if quotes and sign in quotes:
            if after and after in quotes:  # twice: the second one is text
                word, at = word + after, at + 1
            else:
                quotes = ''
        elif sign == '`' and quotes != SINGLE and after:
            word, at = (word or '') + after, at + 1
        elif not quotes and sign in MARKS:
            word, quotes = word or '', SINGLE if sign in SINGLE else DOUBLE
        elif sign == '$' and quotes != SINGLE:
            word, inner = (word or '') + sign, [sign]
            if after == '(':
                inner, at = read_powershell(command, at + 1, True)
            parts.append(inner)
        elif quotes or not (sign.isspace() or sign in SIGNS):
            word = (word or '') + sign
        else:
            parts, word = parts + ([] if word is None else [word]), None
            if sign == ')' and nested and not opened:
                return parts, at
            opened += (sign == '(') - (sign == ')')
            if not sign.isspace():
                parts.append([sign])
    if quotes or nested:
        raise ValueError('This has no end: %s' % command)
    return parts + ([] if word is None else [word]), at


def replaced(parts, texts):
    """What was read, with other texts in its words."""
    if isinstance(parts, list):
        return [replaced(part, texts) for part in parts]
    for text, new in texts.items():
        parts = parts.replace(text, new)
    return parts


def without_escapes(parts):
    return replaced(parts, {'`': ''})


async def build(command, executor, **values):
    text, _, _ = await BasePlanningService._build_single_test_variant(command, [Fact(trait.replace('_', '.'), value) for trait, value in values.items()], executor)
    return text


def commands_of_plugins():
    """Every command for PowerShell with a variable, in one line as an agent gets it, from both forms of an ability."""
    found = set()
    for path in PLUGINS.glob('*/data/abilities/**/*.yml'):
        for ability in yaml.load(path.read_text(), Loader=getattr(yaml, 'CSafeLoader', yaml.SafeLoader)):
            executors = [(name, executor) for platform in (ability.get('platforms') or {}).values() for name, executor in platform.items()]
            executors += [(executor['name'], executor) for executor in ability.get('executors') or ()]
            for names, executor in executors:
                cleanup = executor.get('cleanup') or []
                for text in [executor.get('command') or '', *([cleanup] if isinstance(cleanup, str) else cleanup)]:
                    found.update((name.strip(), text.replace('\n', '')) for name in names.split(',') if name.strip() in LIKE_POWERSHELL and '#{' in text)
    return sorted(found)


class TestQuotesInPowerShell:

    @pytest.mark.parametrize('command, parts', [
        ("a 'b c' \"d e\"f g`'h", ['a', 'b c', 'd ef', "g'h"]), ("a 'it''s' '' '''b'", ['a', "it's", '', "'b"]), ('a ‘b’‘c‛', ['a', 'b‘c']),
        ('a "b""c`"d" \'`"\'', ['a', 'b"c"d', '`"']), ('a "b$(c \'d\' (e))f"; g', ['a', ['c', 'd', ['('], 'e', [')']], 'b$f', [';'], 'g']),
        ('a`;b | c', ['a;b', ['|'], 'c']), ("a '$b' $c", ['a', '$b', ['$'], '$c'])])
    def test_a_command_is_read_as_powershell_does(self, command, parts):
        assert read_powershell(command)[0] == parts

    @pytest.mark.parametrize('command', ["a 'b", 'a "b', "a 'b''", 'a "$(b"', "a 'b`'c'"])
    def test_quotes_without_an_end_are_noticed(self, command):
        with pytest.raises(ValueError):
            read_powershell(command)

    @pytest.mark.parametrize('executor', LIKE_POWERSHELL)
    async def test_a_quote_mark_is_text_in_every_place(self, executor):
        """In single quotes there is no escape character, so each mark that would end them is there twice. What core puts before other
        signs is left in them, because such a text can be a command itself."""
        values = {form.replace('1', first).replace('2', second) for form in ('1', 'x1', '1x', 'x1y', '12', 'x1y2z', '1xx2') for first in MARKS for second in MARKS}
        assert len(values) >= 250 and len(IN_SINGLE) >= 30 and len(ELSEWHERE) >= 20
        for place in [*IN_SINGLE, *ELSEWHERE, MIXED]:
            shape, _ = read_powershell(place.replace('#{x.y}', 'VALUE'))
            for value in values:
                found, _ = read_powershell(await build(place, executor, x_y=value))
                if place not in ELSEWHERE and set(value) & set(DOUBLE):
                    found = without_escapes(found)
                assert found == replaced(shape, dict(VALUE=value)), (place, value)

    @pytest.mark.parametrize('executor', LIKE_POWERSHELL)
    async def test_no_character_beside_a_quote_mark_has_a_meaning(self, executor):
        assert len(CHARACTERS) >= 60
        for place in (IN_SINGLE[0], MIXED, IN_SINGLE[-1]):
            shape, _ = read_powershell(place.replace('#{x.y}', 'VALUE'))
            for char, mark in itertools.product(CHARACTERS, SINGLE):
                value = 'a%sb%sother%sother%sc' % (char, mark, char, mark)
                found, _ = read_powershell(await build(place, executor, x_y=value))
                kept = value.replace('\r', '').replace('\n', '').replace('`', '')
                assert without_escapes(found) == replaced(shape, dict(VALUE=kept)), (place, value)

    @pytest.mark.parametrize('executor', LIKE_POWERSHELL)
    async def test_a_command_that_is_read_later_starts_nothing_more(self, executor):
        """A mark can leave a command that PowerShell refuses then."""
        refused = 0
        for place, first, second, last in itertools.product(READ_LATER, MARKS, MARKS, ['', *MARKS]):
            now, _ = read_powershell(await build(place, executor, x_y='%s;other;%s;other%s' % (first, second, last)))
            assert len(now) == 2
            try:
                later, _ = read_powershell(now[1])
            except ValueError:
                refused += 1
            else:
                assert not [part for part in later if isinstance(part, list)], (place, first, second, last)
        assert refused

    @pytest.mark.parametrize('executor', OTHERS)
    async def test_other_executors_write_no_mark_twice(self, executor):
        for place, mark in itertools.product([*IN_SINGLE, *ELSEWHERE, MIXED], MARKS):
            value = 'a%sb' % mark
            assert await build(place, executor, x_y=value) == place.replace('#{x.y}', Fact('x.y', value).escaped(executor)), place

    async def test_every_command_of_a_plugin_stays_whole(self):
        """All variables of a command have such a value at the same time."""
        commands = commands_of_plugins()
        if not commands:
            pytest.skip('No plugin with abilities is here')
        assert len(commands) >= 100
        for executor, command in commands:
            names = {trait.split('[')[0]: 'VALUE%dEND' % number for number, trait in enumerate(sorted(set(BasePlanningService.re_variable.findall(command))))}
            shape, _ = read_powershell((await BasePlanningService._build_single_test_variant(command, [Fact(*fact) for fact in names.items()], executor))[0])
            for mark in MARKS:
                values = {name: 'a%sb%s' % (mark, name[5]) for name in names.values()}
                text, _, _ = await BasePlanningService._build_single_test_variant(command, [Fact(trait, values[name]) for trait, name in names.items()], executor)
                assert without_escapes(read_powershell(text)[0]) == without_escapes(replaced(shape, values)), command
