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
from marshmallow import ValidationError

from app.objects.secondclass.c_rule import Rule, RuleSchema
from app.utility.rule_set import RuleAction


class TestRule:

    @pytest.mark.parametrize('action', list(RuleAction))
    def test_rule_action_round_trip_by_name(self, action):
        dumped = RuleSchema().dump(Rule(action=action, trait='test.trait'))
        assert dumped == dict(action=action.name, trait='test.trait', match='.*')
        loaded = RuleSchema().load(dict(action=action.name, trait='test.trait'))
        assert loaded.action == action

    @pytest.mark.parametrize('action', ['BOGUS', 'allow', 1, None])
    def test_invalid_rule_action_is_a_validation_error(self, action):
        with pytest.raises(ValidationError) as exc_info:
            RuleSchema().load(dict(action=action, trait='test.trait'))
        assert 'action' in exc_info.value.messages
