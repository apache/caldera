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

from app.service.auth_svc import check_authorization, for_all_public_methods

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


def _own_members(cls, public):
    return {name for name in vars(cls) if name.startswith('_') is not public}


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


class TestForAllPublicMethods:
    @pytest.fixture
    def decorated(self):
        """A fresh copy of the class with every wrapped callable replaced by a (marker, callable) pair."""
        original = type('Endpoints', (Inherited,), dict(vars(Endpoints)))
        before = dict(vars(original))
        wrapped = for_all_public_methods(lambda member: ('wrapped', member))(original)
        return SimpleNamespace(cls=wrapped, original=original, before=before)

    def test_the_class_itself_is_returned(self, decorated):
        assert decorated.cls is decorated.original

    def test_every_public_callable_is_wrapped_and_nothing_else(self, decorated):
        expected = {name for name in _own_members(Endpoints, public=True) if callable(getattr(Endpoints, name))}
        assert {'answer', 'fail', 'plain', 'static', 'of_class', 'Nested'} == expected

        changed = {name for name, member in vars(decorated.cls).items() if member is not decorated.before[name]}

        assert changed == expected
        assert all(vars(decorated.cls)[name][0] == 'wrapped' for name in expected)
        assert vars(decorated.cls)['answer'][1] is Endpoints.answer

    def test_method_that_dir_does_not_list_is_wrapped(self):
        class Unlisted(type):
            def __dir__(cls):
                return []

        cls = Unlisted('Endpoints', (), {'answer': lambda self: None})
        assert for_all_public_methods(lambda member: 'wrapped')(cls).answer == 'wrapped'

    def test_private_and_inherited_members_stay_as_they_are(self, decorated):
        for name in _own_members(Endpoints, public=False):
            assert vars(decorated.cls)[name] is decorated.before[name], name
        assert 'inherited' not in vars(decorated.cls)
        assert decorated.cls.inherited is Inherited.inherited

    async def test_every_public_coroutine_of_a_guarded_class_refuses(self, events, request_):
        guarded = for_all_public_methods(check_authorization)(type('Endpoints', (), dict(vars(Endpoints))))
        endpoints = guarded(RecordingAuthService(events, web.HTTPFound('/login')), events)
        names = [name for name in _own_members(Endpoints, public=True)
                 if asyncio.iscoroutinefunction(getattr(Endpoints, name))]
        assert names

        for name in names:
            with pytest.raises(web.HTTPFound):
                await getattr(endpoints, name)(request_)

        assert events == [('check', 'app', request_)] * len(names)
        assert await endpoints._private(request_) == 'private'
