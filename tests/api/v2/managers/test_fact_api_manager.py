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

from app.api.v2.errors import RequestValidationError
from app.api.v2.managers.fact_api_manager import FactApiManager
from app.objects.secondclass.c_fact import OriginType

FACT_ALLOWED = dict(trait='t', value='v', score=2, source='s', origin_type='USER', links=['l'], relationships=['r'],
                    limit_count=1, collected_by=['p'], technique_id='T1')
FACT_CONVERTED = dict(FACT_ALLOWED, origin_type=OriginType.USER)


@pytest.fixture
def fact_api_manager():
    return FactApiManager(data_svc=None, file_svc=None, knowledge_svc=None)


class TestFactApiManager:
    def test_filter_fact_updates(self, fact_api_manager):
        read_only = dict(unique='u', name='n', created='2000-01-01T00:00:00Z')
        unknown = dict(_knowledge_id='k', not_a_fact_field='x')
        assert fact_api_manager.filter_fact_updates({**FACT_ALLOWED, **read_only, **unknown}) == FACT_CONVERTED

    def test_filter_relationship_updates(self, fact_api_manager):
        fact_ignored = dict(unique='u', name='n', created='2000-01-01T00:00:00Z', _knowledge_id='k',
                            not_a_fact_field='x')
        allowed = dict(edge='e', score=3, origin='o')
        ignored = dict(unique='u', _knowledge_id='k', not_a_relationship_field='x')
        updates = {**allowed, **ignored, 'source': {**FACT_ALLOWED, **fact_ignored},
                   'target': {**FACT_ALLOWED, **fact_ignored}}
        expected = {**allowed, 'source': FACT_CONVERTED, 'target': FACT_CONVERTED}
        assert fact_api_manager.filter_relationship_updates(updates) == expected

    def test_filter_updates_converts_values(self, fact_api_manager):
        """The schemas accept a number as text, a fact and a relationship store a number."""
        assert fact_api_manager.filter_fact_updates(dict(score='3')) == dict(score=3)
        assert fact_api_manager.filter_relationship_updates(dict(score='3', source=dict(score='4'))) == \
            dict(score=3, source=dict(score=4))

    def test_filter_updates_accepts_an_empty_origin_type(self, fact_api_manager):
        """This is what a fact without an origin type shows."""
        assert fact_api_manager.filter_fact_updates(dict(origin_type='')) == dict(origin_type=None)
        assert fact_api_manager.filter_relationship_updates(dict(source=dict(origin_type=''))) == dict(source=dict(origin_type=None))

    @pytest.mark.parametrize('updates', [dict(score='high'), dict(target=dict(score='high')),
                                         dict(source=dict(value='x', score='high'))])
    def test_filter_relationship_updates_rejects_non_numeric_score(self, fact_api_manager, updates):
        with pytest.raises(RequestValidationError) as error:
            fact_api_manager.filter_relationship_updates(updates)
        assert error.value.errors

    @pytest.mark.parametrize('updates', [dict(score='high'), dict(origin_type='NOT_AN_ORIGIN')])
    def test_filter_fact_updates_rejects_invalid_values(self, fact_api_manager, updates):
        with pytest.raises(RequestValidationError) as error:
            fact_api_manager.filter_fact_updates(updates)
        assert error.value.errors
