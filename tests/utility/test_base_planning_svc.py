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
import itertools
import string
import time

import pytest

from app.objects.c_adversary import Adversary
from app.objects.c_source import Source
from app.objects.secondclass.c_fact import Fact

OPENS_A_VARIABLE = '#{'
VALUES = [Fact(trait='a.b.c', value='low', score=1, technique_id='T1'), Fact(trait='a.b.c', value='high', score=3),
          Fact(trait='a.b.c', value='middle', score=2, technique_id='T1'), Fact(trait='d', value='other', technique_id='T2')]
# Every form of a variable, and the values that it gets. Brackets that hold no filters are no limit, nor are filters that do not stand last.
VARIABLES = {
    '#{a.b.c}': ['high', 'low', 'middle'],
    '#{a.b.c[0]}': ['high', 'low', 'middle'],
    '#{a.b.c[filters(max=1)]}': ['high'],
    '#{a.b.c[0][filters(max=1)]}': ['high'],
    '#{a.b.c[filters(max=1)][0]}': ['high', 'low', 'middle'],
    '#{a.b.c[filters(technique=T1)]}': ['low', 'middle'],
    '#{a.b.c[filters(technique=T1,max=1)]}': ['middle'],
}
# Every two signs, also with a letter between them; what opens a variable itself is no text beside one.
TEXTS = [text for one, two in itertools.product(string.punctuation, repeat=2) for text in (one + two, one + 'x' + two)
         if OPENS_A_VARIABLE not in text]
LONG_LINE = 200000


@pytest.fixture(scope='module', autouse=True)
def use_own_config(own_config):
    pass


@pytest.fixture
def plan(agent, ability, executor, link, planning_svc, file_svc):
    """Give the commands that the planning service makes of one command."""
    tagent = agent(sleep_min=1, sleep_max=2, watchdog=0, executors=['sh'], platform='linux', server='http://127.0.0.1:8000')

    async def _plan(command):
        texecutor = executor(name='sh', platform='linux', command=command)
        template = link(command=planning_svc.encode_string(command), paw=tagent.paw, executor=texecutor,
                        ability=ability(ability_id='1', executors=[texecutor]))
        links = await planning_svc.add_test_variants([template], tagent, facts=VALUES, trim_unset_variables=True)
        return sorted(planning_svc.decode_bytes(made.command) for made in links)

    return _plan


class TestTextBesideVariable:
    async def test_variable_before_a_bracket_does_not_stop_the_other_abilities(self, agent, ability, executor, operation, data_svc, knowledge_svc,
                                                                               planning_svc, event_svc, file_svc, obfuscator):
        for ability_id, command in (('beside', 'whoami'), ('bracket', 'echo #{server.name} ${a[0]}')):
            await data_svc.store(ability(ability_id=ability_id, name=ability_id,
                                         executors=[executor(name='sh', platform='linux', command=command)]))
        tagent = agent(sleep_min=1, sleep_max=2, watchdog=0, executors=['sh'], platform='linux', server='http://127.0.0.1:8000')
        toperation = operation(name='test', agents=[tagent], source=Source(id='1', name='test', facts=[]),
                               adversary=Adversary(name='test', adversary_id='1', description='', atomic_ordering=['bracket', 'beside']))
        await data_svc.store(tagent)
        await knowledge_svc.add_fact(Fact(trait='server.name', value='one', source=toperation.id))
        links = await planning_svc.get_links(toperation, agent=tagent)
        assert sorted(planning_svc.decode_bytes(link.command) for link in links) == ['echo one ${a[0]}', 'whoami']

    async def test_text_beside_a_variable_changes_nothing(self, plan):
        """Whatever stands beside a variable stays as it is, and the variable gets its values as if it stood alone."""
        assert len(TEXTS) > 2000
        wrong = {}
        for variable, values in VARIABLES.items():
            assert await plan(variable) == values
            for text in TEXTS:
                for before, after, filled in ((text, text, text), ('#{d} ' + text, text + ' #{d}', 'other ' + text)):
                    command = '%s %s %s' % (before, variable, after)
                    expected = ['%s %s %s' % (filled, value, after.replace('#{d}', 'other')) for value in values]
                    try:
                        made = await plan(command)
                    except Exception as e:
                        made = repr(e)
                    if made != expected:
                        wrong[command] = made
        assert not wrong, '%d commands, for example %s' % (len(wrong), list(wrong.items())[:5])

    async def test_only_the_first_limit_of_a_command_counts(self, plan):
        assert await plan('#{a.b.c[filters(max=1)]} #{d[filters(technique=T2)]}') == ['high other']
        assert await plan('#{d[filters(technique=T2)]} #{a.b.c[filters(max=1)]}') == ['other high', 'other low', 'other middle']

    @pytest.mark.parametrize('piece', [*string.punctuation, '${x[0]} '])
    async def test_long_line_is_planned_at_once(self, plan, piece):
        text = piece * (LONG_LINE // len(piece))
        start = time.monotonic()
        assert await plan('#{a.b.c[filters(max=1)]} ' + text) == ['high ' + text]
        assert time.monotonic() - start < 2
