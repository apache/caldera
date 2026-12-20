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

# Tests that RestService keeps the parameters its interface (RestServiceInterface) declares, in the same order and
# of the same kind, so a caller written against the interface binds its arguments to the intended parameters.
import inspect

from app.service.interfaces.i_rest_svc import RestServiceInterface
from app.service.rest_svc import RestService

ABSTRACT = sorted(RestServiceInterface.__abstractmethods__)


def _params(func):
    return [(p.name, p.kind) for p in inspect.signature(func).parameters.values()]


def test_service_keeps_the_interface_parameters():
    differ = {}
    for name in ABSTRACT:
        declared = _params(getattr(RestServiceInterface, name))
        implemented = list(inspect.signature(getattr(RestService, name)).parameters.values())
        # the service may add parameters after the declared ones, each with a default
        if _params(getattr(RestService, name))[:len(declared)] != declared or \
                any(p.default is inspect.Parameter.empty for p in implemented[len(declared):]):
            differ[name] = (declared, _params(getattr(RestService, name)))
    assert differ == {}


def test_update_operation_takes_access_by_keyword_only():
    for cls in (RestServiceInterface, RestService):
        params = inspect.signature(cls.update_operation).parameters
        assert params['access'].kind is inspect.Parameter.KEYWORD_ONLY
        assert list(params) == ['self', 'op_id', 'state', 'autonomous', 'obfuscator', 'access']
