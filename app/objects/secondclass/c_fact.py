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
import sys
from datetime import datetime, timezone
from enum import Enum

import marshmallow as ma

from app.utility.base_object import BaseObject

# PowerShell ends a word at each of these.
WHITE_SPACE = ''.join(filter(str.isspace, map(chr, range(sys.maxunicode + 1))))
PLAIN_QUOTES = {'"': '"', "'": "'"}
# PowerShell reads typographic quotes like the plain ones.
POWERSHELL_QUOTES = {**PLAIN_QUOTES, **dict.fromkeys('\u201c\u201d\u201e', '"'), **dict.fromkeys('\u2018\u2019\u201a\u201b', "'")}

# How a shell reads a command:
# special: characters that are escaped everywhere
# bare: characters that are escaped only outside quotes, because the shell reads them in quotes as they are
# quotes: each quote mark, with the plain one that it stands for
# verbatim: the quotes in which the escape prefix is a character like any other
# doubled: True if a quote mark is written twice in these quotes
# variable: what stands before and after the name of a variable, if the shell looks for it before it reads the escape prefix
escape_ref = {
    'sh': {
        'special': ['\\', ' ', '$', '#', '^', '&', '*', '|', '`', '>',
                    '<', '"', '\'', '[', ']', '{', '}', '?', '~', '%'],
        'bare': [';', '(', ')', '\t'],
        'escape_prefix': '\\',
        'quotes': PLAIN_QUOTES,
        'verbatim': "'"
    },
    'psh': {
        'special': ['`', '^', '(', ')', '[', ']', '|', '+', '%',
                    '?', '$', '#', '&', '@', '>', '<', '\'', '"', ' '],
        'bare': [';', '{', '}', *(set(WHITE_SPACE) - {' '}), *(set(POWERSHELL_QUOTES) - set(PLAIN_QUOTES))],
        'escape_prefix': '`',
        'quotes': POWERSHELL_QUOTES,
        'verbatim': "'",
        'doubled': True
    },
    'cmd': {
        'special': ['^', '&', '<', '>', '|', ' ', '?', '\'', '"'],
        'bare': ['(', ')'],
        'escape_prefix': '^',
        'quotes': {'"': '"'},
        'verbatim': '"',
        'variable': '%'
    }
}
MEANT_IN_QUOTES = '\\`$'


def _escape_less_in_quotes(shell):
    """
    How another name of a shell is escaped: in quotes only what has a meaning there

    The names above escape more in quotes, and commands count on it.
    """
    special = [char for char in shell['special'] if char in MEANT_IN_QUOTES]
    return {**shell, 'special': special, 'bare': [char for char in shell['special'] + shell['bare'] if char not in special]}


escape_ref.update(dict.fromkeys(('pwsh', 'powershell'), _escape_less_in_quotes(escape_ref['psh'])))
escape_ref.update(dict.fromkeys(('bash', 'dash'), _escape_less_in_quotes(escape_ref['sh'])))
escape_ref['zsh'] = {**escape_ref['bash'], 'bare': [*escape_ref['bash']['bare'], '=']}  # a word that begins with = is the path of a program


class OriginType(Enum):
    DOMAIN = 0
    SEEDED = 1
    LEARNED = 2
    IMPORTED = 3
    USER = 4


WILDCARD_STRING = '[USER INPUT THIS UNBOUNDED FACT/RELATIONSHIP]'


class OriginTypeField(ma.fields.Enum):
    """The name of an origin type. An empty text is what a fact without an origin type shows."""

    def __init__(self, **kwargs):
        """Make a field for the names of OriginType that takes None too. `kwargs` are those of a marshmallow field."""
        super().__init__(OriginType, allow_none=True, **kwargs)

    def _deserialize(self, value, attr, data, **kwargs):
        """Read an origin type from its name.

        :param value: the name, or an empty text for none
        :param attr: name of the field, from marshmallow
        :param data: the whole input, from marshmallow
        :param kwargs: other arguments from marshmallow
        :return: the OriginType, None for an empty text
        :raises ValidationError: there is no origin type with this name
        """
        return None if value == '' else super()._deserialize(value, attr, data, **kwargs)


def _read_quotes(command: str, shell: dict) -> tuple[str, str]:
    """
    Read a command as its shell does

    :return: what closes the part that is open at the end of the command, and the last character if it has a meaning
    """
    closers, before = [''], ''  # what closes each part of the command that is open, and the character before if it has a meaning
    for char in command:
        char, inside = shell['quotes'].get(char, char), closers[-1]
        if before == shell['escape_prefix'] or (inside == shell['verbatim'] != char):
            char = ''
        elif char == inside:
            closers.pop()
        elif char in shell['quotes'] and inside != '"':
            closers.append(char)
        elif char == '(' and (inside != '"' or before == '$'):
            closers.append(')')
        elif char == '`' != shell['escape_prefix']:
            closers.append(char)
        before = char
    return closers[-1], before


def stands_in_quotes(command: str, executor: str, values: list) -> bool:
    """
    Tell whether the shell of an executor reads what comes next in a command as text in quotes

    :param command: the command up to there
    :param values: all values of the command; a quote mark in one of them can end the quotes, so that the answer is False
    """
    shell = escape_ref.get(executor)
    if not shell or any(mark in str(value) for value in values for mark in shell['quotes']):
        return False
    closer, before = _read_quotes(command, shell)
    return closer in shell['quotes'] and before != '$'


def doubles_quotes(command: str, executor: str) -> bool:
    """
    Tell whether the shell of an executor takes a quote mark as text only if it is written twice in what comes next in a command

    :param command: the command up to there
    """
    shell = escape_ref.get(executor, {})
    return shell.get('doubled', False) and _read_quotes(command, shell)[0] == shell['verbatim']


class FactSchema(ma.Schema):
    """The fields of a fact in files, requests and answers. Loading makes a Fact; unknown fields are ignored."""

    class Meta:
        unknown = ma.EXCLUDE

    unique = ma.fields.String(dump_only=True)
    trait = ma.fields.String(required=True)
    name = ma.fields.String(dump_only=True)
    value = ma.fields.Function(lambda x: x.value, deserialize=lambda x: str(x), allow_none=True)
    created = ma.fields.DateTime(format=BaseObject.TIME_FORMAT, dump_only=True)
    score = ma.fields.Integer()
    source = ma.fields.String(allow_none=True)
    origin_type = OriginTypeField()
    links = ma.fields.List(ma.fields.String())
    relationships = ma.fields.List(ma.fields.String())
    limit_count = ma.fields.Integer()
    collected_by = ma.fields.List(ma.fields.String())
    technique_id = ma.fields.String(allow_none=True)

    @ma.post_load()
    def build_fact(self, data, **kwargs):
        return None if kwargs.get('partial') is True else Fact(**data)


class FactUpdateRequestSchema(ma.Schema):
    criteria = ma.fields.Nested(FactSchema(partial=True), required=True)
    updates = ma.fields.Nested(FactSchema(partial=True), required=True)


class Fact(BaseObject):
    """A piece of information with a name (trait) and a value, such as `host.user.name` with the value `root`. Its value is put into commands that ask for the trait.

    Facts come from fact sources, users and parsed results. Two are equal if trait, value and source are the same.
    """

    schema = FactSchema()
    load_schema = FactSchema(exclude=['unique'])
    SET_BY_USERS = ('score', 'limit_count', 'technique_id')  # what a fact source says about a fact, beside its trait and value
    # Each result changes these of the facts that its link has used or found, and many links share a fact: it is no news about the others.
    UNNOTED = ('score', 'links', 'relationships', 'collected_by')

    @property
    def unique(self):
        return self.hash('%s%s' % (self.trait, self.value))

    @property
    def name(self):
        return self._trait

    @name.setter
    def name(self, value):
        # Keep both values in sync if changed. (backwards compatibility)
        self._trait = value

    @property
    def trait(self):
        return self._trait

    @trait.setter
    def trait(self, value):
        # Keep both values in sync if changed. (backwards compatibility)
        self._trait = value

    def escaped(self, executor, in_quotes=False, doubled=False):
        """
        The value for a command, so that the shell of the executor reads it as one text

        A command is one line, so line breaks are left out. So is white space at the ends, but a shell keeps a space there.

        :param in_quotes: True if the value stands in quotes, see stands_in_quotes()
        :param doubled: True if it stands in quotes in which a quote mark is written twice, see doubles_quotes()
        """
        if executor not in escape_ref:
            return str(self.value).strip()
        shell = escape_ref[executor]
        escaped_value = re.sub('[\r\n]', '', str(self.value)).strip(WHITE_SPACE.replace(' ', ''))
        twice = [mark for mark, plain in shell['quotes'].items() if doubled and plain == shell['verbatim']]
        for char in shell['special'] + ([] if in_quotes else shell['bare']):
            if char not in twice:
                escaped_value = escaped_value.replace(char, (shell['escape_prefix'] + char))
        for mark in twice:
            escaped_value = escaped_value.replace(mark, mark * 2)
        if 'variable' in shell and self.origin_type is OriginType.LEARNED:
            # No variable has a name that begins with the prefix. A user can name one on purpose, such as %temp%.
            escaped_value = re.sub('%s(?=[^%s])' % (shell['variable'], re.escape(shell['escape_prefix'])),
                                   lambda sign: sign.group() + shell['escape_prefix'], escaped_value)
        return escaped_value

    def __eq__(self, other):
        if isinstance(other, Fact):
            return self.unique == other.unique and self.source == other.source
        return False

    def __init__(self, trait, value=None, score=1, source=None, origin_type=None, links=None,
                 relationships=None, limit_count=-1, collected_by=None, technique_id=None):
        super().__init__()
        self.trait = trait
        self.value = value
        self.created = datetime.now(timezone.utc)
        self.score = score
        self.source = source
        self.origin_type = origin_type
        self.links = links or []
        self.relationships = relationships or []
        self.limit_count = limit_count
        self.collected_by = collected_by or []
        self.technique_id = technique_id
