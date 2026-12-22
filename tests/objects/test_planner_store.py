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

from app.objects.c_planner import Planner


class TestPlannerStore:
    def test_store_finds_a_planner_by_its_id_or_name(self):
        ram = dict(planners=[])
        stored = Planner(name='first', planner_id='1').store(ram)
        assert Planner(name='renamed', planner_id='1').store(ram) is stored
        assert Planner(name='renamed', planner_id='2', description='same name').store(ram) is stored
        assert Planner(name='second', planner_id='2').store(ram) is not stored
        assert [(p.name, p.planner_id) for p in ram['planners']] == [('renamed', '1'), ('second', '2')]
        assert stored.description == 'same name'

    @pytest.mark.parametrize('field, value', [
        ('description', 'changed'),
        ('params', {'depth': 2}),
        ('stopping_conditions', [{'a.b': '1'}]),
        ('ignore_enforcement_modules', ['app.requirements.basic']),
        ('allow_repeatable_abilities', True),
        ('supports_steps', True),
    ])
    def test_store_updates_a_planner(self, field, value):
        ram = dict(planners=[])
        stored = Planner(name='test', planner_id='1').store(ram)
        changed = Planner(name='test', planner_id='1', **{field: value})
        assert getattr(stored, field) != getattr(changed, field)
        changed.store(ram)
        assert ram['planners'] == [stored]
        assert getattr(stored, field) == getattr(changed, field)
