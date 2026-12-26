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

import pytest

from app.objects.secondclass.c_fact import Fact, FactSchema
from app.objects.secondclass.c_link import Link

# Values that are falsy in Python but are real findings a parser can return, so a learned fact with one of them must be
# stored, not dropped as if the fact had no value at all. Python cannot enumerate its own falsy set, so it is written here.
FALSY_BUT_REAL = [0, 0.0, False, '']


def _learn(event_loop, knowledge_svc, link, trait, value):
    """Save one found fact through a link (no operation, so the fact is stored under the link's own id) and return
    what the fact store then holds for that link."""
    event_loop.run_until_complete(link.save_fact(None, Fact(trait=trait, value=value), 1, None))
    return event_loop.run_until_complete(knowledge_svc.get_facts(dict(source=link.id)))


def _link(ability, executor, link_id):
    return Link(command='', paw='testpaw', id=link_id,
                ability=ability(ability_id='123', executors=[executor(name='psh', platform='windows')]),
                executor=executor(name='psh', platform='windows'))


@pytest.mark.usefixtures('data_svc', 'knowledge_svc', 'fire_event_mock')
class TestFoundFactValuesAreStored:

    def test_a_found_value_of_zero_or_false_is_stored_and_reloads(self, event_loop, ability, executor, knowledge_svc,
                                                                  data_svc, fire_event_mock):
        # Fix test: a finding whose value is 0 or False used to be dropped by a truthiness guard. Each must now be saved
        # and survive a dump/reload of the fact.
        for value in (0, False):
            link = _link(ability, executor, 'zf-%r' % value)
            stored = _learn(event_loop, knowledge_svc, link, 'host.flag', value)
            kept = [fact for fact in stored if fact.trait == 'host.flag']
            assert kept, 'a found value of %r was dropped instead of stored' % value
            assert kept[0].value == value
            reloaded = FactSchema().load(FactSchema().dump(kept[0]))
            assert reloaded.value == str(value), 'the value %r did not survive a reload' % value

    def test_no_falsy_found_value_is_dropped(self, event_loop, ability, executor, knowledge_svc, data_svc,
                                             fire_event_mock):
        """Type test: every value a parser can legitimately return but that reads as false in Python is stored and
        reloads, whatever the cause of a drop (the save guard, the fact store or the schema). It finds its subjects from
        the falsy-value table and fails if the table shrinks below the floor."""
        assert len(FALSY_BUT_REAL) >= 4  # floor: the four falsy shapes a found value can take
        for index, value in enumerate(FALSY_BUT_REAL):
            link = _link(ability, executor, 'falsy-%d' % index)
            stored = _learn(event_loop, knowledge_svc, link, 'host.reading', value)
            kept = [fact for fact in stored if fact.trait == 'host.reading']
            assert kept, 'a found value of %r (%s) was dropped' % (value, type(value).__name__)
            assert kept[0].value == value
            reloaded = FactSchema().load(FactSchema().dump(kept[0]))
            assert reloaded.value == str(value), 'the value %r did not survive a reload' % value
