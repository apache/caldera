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

import asyncio
from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request

from app.service.auth_svc import check_authorization

REFUSALS = [web.HTTPFound('/login'), web.HTTPUnauthorized(), web.HTTPForbidden(), web.HTTPServiceUnavailable(),
            RuntimeError('login backend unavailable')]


class RecordingAuthService:
    """Writes each permission check into the shared list of events, then refuses if it was given a refusal."""

    def __init__(self, events, refusal=None):
        self.events = events
        self.refusal = refusal

    async def check_permissions(self, group, request):
        self.events.append(('check', group, request))
        if self.refusal:
            raise self.refusal


class Inherited:
    async def inherited(self, request):
        return 'inherited'


class Endpoints(Inherited):
    """One member of every kind a class can define."""
    CONSTANT = 'constant'
    _PRIVATE_CONSTANT = 'private constant'

    def __init__(self, auth_svc=None, events=None):
        self.auth_svc = auth_svc
        self.events = events

    async def answer(self, request, *args, **kwargs):
        self.events.append(('run', request, args, kwargs))
        return 'answer'

    async def fail(self, request):
        raise KeyError('no such object')

    def plain(self):
        return 'plain'

    @staticmethod
    def static():
        return 'static'

    @classmethod
    def of_class(cls):
        return 'class'

    @property
    def prop(self):
        return 'property'

    async def _private(self, request):
        return 'private'

    class Nested:
        pass


@pytest.fixture
def events():
    return []


@pytest.fixture
def request_():
    return make_mocked_request('GET', '/')


class TestCheckAuthorization:
    async def test_request_is_checked_before_the_method_runs(self, events, request_):
        endpoints = Endpoints(RecordingAuthService(events), events)

        result = await check_authorization(Endpoints.answer)(endpoints, request_, 'extra', option=1)

        assert result == 'answer'
        assert events == [('check', 'app', request_), ('run', request_, ('extra',), dict(option=1))]

    @pytest.mark.parametrize('refusal', REFUSALS, ids=lambda r: type(r).__name__)
    async def test_refused_request_never_reaches_the_method(self, events, request_, refusal):
        endpoints = Endpoints(RecordingAuthService(events, refusal), events)

        with pytest.raises(type(refusal)) as raised:
            await check_authorization(Endpoints.answer)(endpoints, request_)

        assert raised.value is refusal
        assert events == [('check', 'app', request_)]

    async def test_error_of_the_method_is_passed_on(self, events, request_):
        endpoints = Endpoints(RecordingAuthService(events), events)
        with pytest.raises(KeyError, match='no such object'):
            await check_authorization(Endpoints.fail)(endpoints, request_)

    @pytest.mark.parametrize('argument', [None, 'text', dict(paw='abc'), SimpleNamespace(headers={})],
                             ids=lambda a: type(a).__name__)
    async def test_call_without_a_request_is_not_checked(self, events, argument):
        endpoints = Endpoints(RecordingAuthService(events, web.HTTPFound('/login')), events)

        assert await check_authorization(Endpoints.answer)(endpoints, argument) == 'answer'
        assert events == [('run', argument, (), {})]

    def test_guarded_method_is_a_coroutine_function(self):
        assert asyncio.iscoroutinefunction(check_authorization(Endpoints.answer))
