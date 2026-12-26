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
"""The legacy PUT /api/rest path for creating an operation (RestService._build_operation_object) must refuse a named
object that does not exist, the same 400 shape the v2 path uses, instead of silently creating an operation that then
runs no step. The setup_rest_svc_test fixture stores a planner 'test', a fact source 'test' and an obfuscator
'plain-text'."""
import pytest

from aiohttp import web


def _access(svc):
    return dict(access=(svc.Access.RED, svc.Access.APP))


# Each key is a field of the create-operation body that names a stored object the server must resolve; the value is a
# name that is not stored, so the server must refuse it. The server cannot tell us which of its fields are such
# references, so the list is kept here, with a floor in the type test.
UNKNOWN_NAMED_REFERENCES = dict(planner='no-such-planner', source='no-such-source', obfuscator='no-such-obfuscator')


@pytest.mark.usefixtures('setup_rest_svc_test')
class TestLegacyOperationSource:

    def test_an_unknown_named_source_is_refused(self, event_loop, rest_svc, data_svc):
        # Fix test: naming a fact source that does not exist used to make an operation with no source; now it is a 400.
        svc = rest_svc(event_loop)
        with pytest.raises(web.HTTPBadRequest):
            event_loop.run_until_complete(svc._build_operation_object(
                _access(svc), dict(name='op', planner='test', source='no-such-source')))

    def test_a_valid_named_source_still_works(self, event_loop, rest_svc, data_svc):
        svc = rest_svc(event_loop)
        op = event_loop.run_until_complete(svc._build_operation_object(
            _access(svc), dict(name='op', planner='test', source='test')))
        assert op.source is not None and op.source.name == 'test'

    def test_an_empty_or_absent_source_is_still_allowed(self, event_loop, rest_svc, data_svc):
        # An empty source name, or none at all, means "no particular source" and must not be refused.
        svc = rest_svc(event_loop)
        for data in (dict(name='op-empty', planner='test', source=''), dict(name='op-none', planner='test')):
            op = event_loop.run_until_complete(svc._build_operation_object(_access(svc), data))
            assert op.source is None

    def test_every_unknown_named_reference_is_refused(self, event_loop, rest_svc, data_svc):
        """Type test: for each field of the body that names a stored object the server resolves, an unknown name is
        refused with a 400, not silently dropped. Floor: the three reference fields the legacy path validates."""
        svc = rest_svc(event_loop)
        assert len(UNKNOWN_NAMED_REFERENCES) >= 3  # floor
        for field, unknown in UNKNOWN_NAMED_REFERENCES.items():
            data = dict(name='op', planner='test', source='test')
            data[field] = unknown  # one unknown reference at a time, the rest valid
            with pytest.raises(web.HTTPBadRequest):
                event_loop.run_until_complete(svc._build_operation_object(_access(svc), data))
