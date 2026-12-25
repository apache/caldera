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

from app.objects.secondclass.c_fact import Fact, FactSchema, OriginType


class TestFact:

    def test_escaped_cmd(self):
        test_fact = Fact('test', 'test value| &')
        assert test_fact.escaped('cmd') == 'test^ value^|^ ^&'
        assert test_fact.escaped('cmd') != 'test value| &'

    def test_escaped_sh(self):
        test_fact = Fact('test', 'test value| &')
        test_dupe = test_fact.escaped('sh').replace('\\', '*')
        assert test_dupe == 'test* value*|* *&'
        assert test_fact.escaped('sh') != 'test value| &'

    def test_escaped_psh(self):
        test_fact = Fact('test', 'test value| &')
        assert test_fact.escaped('psh') == 'test` value`|` `&'
        assert test_fact.escaped('psh') != 'test value| &'

    def test_escaped_what_ends_a_command(self):
        test_fact = Fact('test', '(a);\t{b}\r\nc')
        assert test_fact.escaped('sh') == test_fact.escaped('bash') == '\\(a\\)\\;\\\t\\{b\\}c'
        assert test_fact.escaped('psh') == test_fact.escaped('pwsh') == '`(a`)`;`\t`{b`}c'
        assert test_fact.escaped('cmd') == '^(a^);\t{b}c'
        assert test_fact.escaped('proc') == test_fact.value == '(a);\t{b}\r\nc'

    def test_escaped_in_quotes(self):
        test_fact = Fact('test', '(a);{b}')
        assert test_fact.escaped('sh', in_quotes=True) == '(a);\\{b\\}'
        assert test_fact.escaped('psh', in_quotes=True) == '`(a`);{b}'
        assert test_fact.escaped('bash', in_quotes=True) == test_fact.escaped('pwsh', in_quotes=True) == test_fact.escaped('cmd', in_quotes=True) == '(a);{b}'

    def test_escaped_space_at_the_ends(self):
        assert Fact('test', '\t a \t').escaped('sh') == '\\ a\\ '
        assert Fact('test', '\t a \t').escaped('proc') == 'a'

    def test_fact_trait_and_name_equals(self):
        test_fact = Fact('test', 'test value')
        assert test_fact.trait == test_fact.name

    def test_fact_trait_change_equals(self):
        expected_value = 'another value'
        test_fact = Fact('test', 'test value')
        test_fact.trait = expected_value
        assert test_fact.name == expected_value
        assert test_fact.trait == expected_value

    def test_fact_name_change_equals(self):
        expected_value = 'another value'
        test_fact = Fact('test', 'test value')
        test_fact.name = expected_value
        assert test_fact.trait == expected_value
        assert test_fact.name == expected_value

    def test_fact_restriction(self):
        test_fact = Fact('test', 'test value', limit_count=2)
        fact_display = test_fact.display
        assert test_fact.limit_count == 2
        assert fact_display['limit_count'] == 2

    def test_fact_source(self):
        test_fact = Fact('test', 'test value', source='123456')
        fact_display = test_fact.display
        assert test_fact.source == '123456'
        assert fact_display['source'] == '123456'

    def test_fact_origin_type(self):
        test_fact = Fact('test', 'test value', origin_type=OriginType.DOMAIN)
        fact_display = test_fact.display
        assert test_fact.origin_type == OriginType.DOMAIN
        assert fact_display['origin_type'] == 'DOMAIN'

    def test_load_a_fact_as_it_is_shown(self):
        test_fact = Fact.load(Fact('test', 'test value').display)
        assert test_fact.origin_type is None
        assert test_fact.display['origin_type'] == ''

    @pytest.mark.parametrize('origin_type', list(OriginType))
    def test_fact_origin_type_round_trip_by_name(self, origin_type):
        dumped = FactSchema().dump(Fact('test', 'test value', origin_type=origin_type))
        assert dumped['origin_type'] == origin_type.name
        loaded = FactSchema().load(dict(trait='test', value='test value', origin_type=origin_type.name))
        assert loaded.origin_type == origin_type

    @pytest.mark.parametrize('origin_type', ['BOGUS', 'seeded', 2])
    def test_fact_invalid_origin_type_is_a_validation_error(self, origin_type):
        with pytest.raises(ValidationError) as exc_info:
            FactSchema().load(dict(trait='test', value='test value', origin_type=origin_type))
        assert 'origin_type' in exc_info.value.messages
