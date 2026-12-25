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
import base64
import re
import sys
import unicodedata
import uuid
from pathlib import Path

import pytest

from app.objects.c_ability import Ability
from app.objects.c_adversary import Adversary
from app.objects.c_agent import Agent
from app.objects.c_obfuscator import Obfuscator
from app.objects.c_operation import Operation
from app.objects.c_planner import Planner
from app.objects.c_source import Source
from app.objects.secondclass.c_executor import Executor
from app.objects.secondclass.c_fact import Fact, escape_ref
from app.objects.secondclass.c_link import Link
from app.utility.base_planning_svc import BasePlanningService
from app.utility.base_world import BaseWorld

APP = Path(__file__).parents[2] / 'app'
EXECUTORS = [*escape_ref, 'proc']  # the last one stands for every executor without an escape character
SPECIAL = ['"double"', "it's", '$&', '$1', '\\1', '\\g<0>', '\\n', '\\x41', 'back\\slash', '\\', 'two\nlines', 'more\r\nlines',
           'a\tb', '%s', '{0}', '`x`', '^', 'a b', 'a;b', '(a)', 'a=b']


def words_in_every_script():
    """Three letters of every script that Python knows, such as Greek, Arabic and Hangul."""
    words = {}
    for letter in map(chr, range(0x80, sys.maxunicode + 1)):
        if letter.isalpha():
            script = unicodedata.name(letter, 'NONE').split()[0]
            if len(words.setdefault(script, '')) < 3:
                words[script] += letter
    return list(words.values())


VALUES = [*SPECIAL, *('é%sé' % special for special in SPECIAL),
          *('%s "it\'s" $& \\%s\\\n%s' % (word, word, word) for word in words_in_every_script())]


def in_one_line(text):
    """The command of a link is one line: Link.replace_origin_link_id() leaves out the line breaks."""
    return text.replace('\r\n', '').replace('\n', '')


def read_by(executor, text):
    """Take a value back out of a command, the way the shell of the target reads it."""
    prefix = escape_ref.get(executor, {}).get('escape_prefix')
    return re.sub('%s(.)' % re.escape(prefix), lambda match: match.group(1), text, flags=re.DOTALL) if prefix else text


def commands(links):
    return [base64.b64decode(link.command).decode() for link in links]


def functions_that_replace_variables():
    """Every function in app that replaces something in a text and knows how a variable is written, which is #{name}."""
    found = set()
    for path in APP.rglob('*.py'):
        for function in ast.walk(ast.parse(path.read_text())):
            if isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
                nodes = list(ast.walk(function))
                replaces = any(isinstance(node, ast.Attribute) and node.attr in ('replace', 'sub', 'subn') for node in nodes)
                if replaces and any((isinstance(node, ast.Constant) and '#{' in str(node.value)) or
                                    (isinstance(node, ast.Attribute) and node.attr in ('RESERVED', 're_variable')) for node in nodes):
                    found.add('%s:%s' % (path.relative_to(APP), function.name))
    return found


async def fill_in_facts(executor, value):
    text, _, _ = await BasePlanningService._build_single_test_variant('<#{x.y}>', [Fact('x.y', value)], executor)
    return [read_by(executor, text)]


async def fill_in_known_facts(executor, value):
    link = Link(command=BaseWorld.encode_string('<#{x.y}>'), executor=Executor(executor, 'linux'))
    links = await BasePlanningService().add_test_variants([link], Agent(), facts=[Fact('x.y', value)], trim_unset_variables=True)
    return [read_by(executor, text) for text in commands(links)]


async def fill_in_agent(executor, value):
    agent, names = Agent(), sorted(set(Agent.RESERVED) - {'payload'})
    for name in names:
        setattr(agent, 'paw' if name == 'agent_paw' else name, value)
    return [agent.replace(BaseWorld.encode_string('<%s>' % Agent.RESERVED[name]), file_svc=None) for name in names]


async def fill_in_payload_name(executor, value):
    class FileSvc:
        def get_payload_name_from_uuid(self, _):
            return 'payload', value
    return [Agent()._replace_payload_data('<#{payload:%s}>' % uuid.uuid4(), FileSvc())]


async def fill_in_cleanup_payload(executor, value):
    return [Executor(executor, 'linux').replace_cleanup('<#{payload}>', value)]


async def fill_in_setting(executor, value):
    BaseWorld.set_config('main', 'app.test', value)
    encoded = Executor(executor, 'linux').replace_app_props(BaseWorld.encode_string('<#{app.test}>'))
    BaseWorld.get_config().pop('app.test')
    return [base64.b64decode(encoded).decode()]


async def fill_in_link_id(executor, value):
    link = Link(command=BaseWorld.encode_string('<#{origin_link_id}>'), executor=Executor(executor, 'linux'), id=value)
    link.replace_origin_link_id()
    return commands([link])


PLACES = {'utility/base_planning_svc.py:_build_single_test_variant': fill_in_facts,
          'utility/base_planning_svc.py:add_test_variants': fill_in_known_facts,
          'utility/base_object.py:replace_app_props': fill_in_setting,
          'objects/c_agent.py:replace': fill_in_agent,
          'objects/c_agent.py:_replace_payload_data': fill_in_payload_name,
          'objects/secondclass/c_executor.py:replace_cleanup': fill_in_cleanup_payload,
          'objects/secondclass/c_link.py:replace_origin_link_id': fill_in_link_id}


@pytest.fixture(scope='module', autouse=True)
def use_own_config(own_config):
    """Every test of this file starts from the shipped settings."""


@pytest.fixture
async def start(data_svc, knowledge_svc, planning_svc, file_svc, fire_event_mock):
    async def make(executor, steps, facts):
        platform = 'linux' if executor == 'sh' else 'windows'
        for key in data_svc.ram:
            data_svc.ram[key] = []
        await data_svc.store(Obfuscator(name='plain-text', description='', module='app.obfuscators.plain_text'))
        await data_svc.store(Ability(ability_id='use', name='use', executors=[
            Executor(executor, platform, command='<#{x.y}>', cleanup='>#{x.y}<')]))
        agent = await data_svc.store(Agent(paw='test', platform=platform, executors=[executor]))
        source = await data_svc.store(Source(id='test', name='test', facts=[Fact('x.y', value) for value in facts]))
        operation = Operation(name='test', agents=[agent], adversary=Adversary(atomic_ordering=steps(platform)), planner=Planner(),
                              source=source)
        operation.set_start_details()
        await operation._init_source()
        return operation
    return make


class TestCommandValues:
    """A value reaches the target as it was given, whatever its letters and signs are."""

    def test_the_values_cover_every_script_and_sign(self):
        assert len(words_in_every_script()) > 100
        assert set('"\'$&\\\n') <= set(''.join(VALUES))

    def test_every_function_that_replaces_a_variable_is_tested(self):
        assert functions_that_replace_variables() == set(PLACES)

    @pytest.mark.parametrize('executor', EXECUTORS)
    @pytest.mark.parametrize('place', PLACES)
    async def test_a_value_is_not_changed_where_it_replaces_a_variable(self, place, executor):
        fill_in, wrong = PLACES[place], []
        for value in VALUES:
            in_shell = fill_in is fill_in_facts and executor in escape_ref  # a command is one line
            expected = '<%s>' % (in_one_line(value) if in_shell or fill_in is fill_in_known_facts else value)
            try:
                texts = await fill_in(executor, value)
            except Exception as e:
                texts = [repr(e)]
            if not texts or any(text != expected for text in texts):
                wrong.append((value, texts))
        assert wrong == []

    @pytest.mark.parametrize('executor', EXECUTORS)
    @pytest.mark.parametrize('origin', ['steps', 'facts'])
    async def test_a_value_reaches_the_target_and_the_clean_up(self, start, planning_svc, executor, origin):
        def steps(platform):
            return ['use'] if origin == 'facts' else [
                dict(ability_id='use', metadata=dict(executor_facts={platform: [dict(trait='x.y', value=value)]})) for value in VALUES]
        operation = await start(executor, steps, VALUES if origin == 'facts' else [])
        links = await planning_svc.get_links(operation)
        expected = sorted(map(in_one_line, VALUES))
        assert sorted(read_by(executor, command)[1:-1] for command in commands(links)) == expected
        for link in links:
            link.finish, link.status = operation.get_current_timestamp(), link.states['SUCCESS']
            operation.add_link(link)
        assert await planning_svc.get_links(operation) == []
        cleanup = await planning_svc.get_cleanup_links(operation)
        assert sorted(read_by(executor, command)[1:-1] for command in commands(cleanup)) == expected
