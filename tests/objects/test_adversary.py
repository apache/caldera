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

from app.objects.c_ability import Ability
from app.objects.c_adversary import Adversary


@pytest.fixture
def unrepeatable_ability():
    return Ability(ability_id='123', repeatable=False)


@pytest.fixture
def repeatable_ability():
    return Ability(ability_id='456', repeatable=True)


class TestAdversary:

    def test_store_not_existing(self, adversary):
        test_adversary = adversary()
        ram = dict(adversaries=[])
        test_adversary.store(ram)
        assert ram == dict(adversaries=[test_adversary])

    def test_store_existing(self, unrepeatable_ability, repeatable_ability):
        test_adversary = Adversary(adversary_id='123', name='test', description='',
                                   atomic_ordering=['123'])
        ram = dict(adversaries=[test_adversary], abilities=[unrepeatable_ability, repeatable_ability])
        test_adversary.atomic_ordering = ['456']
        test_adversary.store(ram)
        assert ram['adversaries'][0].has_repeatable_abilities
        assert ram['adversaries'][0].atomic_ordering[0] == '456'

    def test_check_repeatable_abilities(self, repeatable_ability):
        test_adversary = Adversary(adversary_id='123', name='test', description='',
                                   atomic_ordering=['456'])
        ram = dict(adversaries=[test_adversary], abilities=[repeatable_ability])
        assert test_adversary.check_repeatable_abilities(ram['abilities'])

    def test_update_empty_list(self, adversary, ability):
        test_adversary = adversary()
        test_adversary.atomic_ordering = [ability()]
        test_adversary.update('atomic_ordering', [])
        assert test_adversary.atomic_ordering == []

    def test_update_boolean(self, adversary):
        test_adversary = adversary()
        test_adversary.update('has_repeatable_abilities', False)
        assert not test_adversary.has_repeatable_abilities
