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

import itertools
from base64 import b64decode
from http import HTTPStatus

import pytest

from app.objects.c_ability import Ability
from app.objects.secondclass.c_executor import Executor, ExecutorSchema
from app.utility.base_service import BaseService

URL = '/api/v2/operations/123/potential-links'
MISSING = "'command' is a required field for link executor."
VALUES = dict(command='cat #{paw}', code='package main', language='go', build_target='built.exe')


async def fill(ability, executor):
    """Like the hook of the Builder plugin: a command of the executor stays."""
    executor.command = executor.command or './%s #{paw}' % executor.build_target
    executor.payloads.append('built.exe')


async def replace(ability, executor):
    executor.command = 'run #{paw} of %s' % ability.ability_id


async def keep(ability, executor):
    executor.payloads.append('built.exe')


async def clear(ability, executor):
    executor.command = ''


HOOKS = dict(none=None, fill=fill, replace=replace, keep=keep, clear=clear)


def make_executors():
    """An executor for each set of fields that can be left out, once without them and once with null."""
    optional = [name for name, field in ExecutorSchema().fields.items() if field.load_default is None and name not in ('name', 'platform')]
    assert set(optional) == set(VALUES), 'Give the new field a value'
    for given in itertools.product((True, False), repeat=len(optional)):
        executor = {name: VALUES[name] for name, is_given in zip(optional, given) if is_given}
        yield executor
        yield {**dict.fromkeys(optional), **executor}
    yield dict(VALUES, command='')


@pytest.fixture
def register(monkeypatch):
    def set_hook(name, language='go'):
        monkeypatch.setattr(Executor, 'HOOKS', {language: HOOKS[name]} if HOOKS[name] else {})
    return set_hook


@pytest.mark.usefixtures('setup_operations_api_test')
class TestCommandsAddedByHand:

    @staticmethod
    async def _add(client, cookies, executor, **more):
        """Get the answer and the new links of the operation."""
        operation, = await BaseService.get_service('data_svc').locate('operations', dict(id='123'))
        operation.state = 'running'  # Else the request waits until somebody continues the operation.
        count = len(operation.chain)
        body = dict(paw='123', ability=dict(ability_id='made', name='made'), executor=dict(name='sh', platform='linux', **executor), **more)
        resp = await client.post(URL, cookies=cookies, json=body)
        return resp.status, await resp.json(), operation.chain[count:]

    @staticmethod
    async def _plan(agent, executor):
        """Get the command and the payloads that a planner gives to the agent, if any."""
        operation, = await BaseService.get_service('data_svc').locate('operations', dict(id='123'))
        ability = Ability(ability_id='made', name='made', executors=[Executor(name='sh', platform='linux', **executor)])
        links = await BaseService.get_service('planning_svc')._generate_new_links(operation, agent, [ability], operation.link_status())
        return [(agent.replace(link.command, BaseService.get_service('file_svc')), link.executor.payloads) for link in links]

    async def test_the_command_of_a_hook_is_added(self, api_v2_client, api_cookies, register):
        register('fill')
        status, answer, links = await self._add(api_v2_client, api_cookies, dict(code='package main', language='go', build_target='built.exe'))
        assert status == HTTPStatus.OK
        assert answer['command'] == answer['plaintext_command'] == './built.exe 123'
        assert [(b64decode(link.command).decode(), link.executor.payloads) for link in links] == [('./built.exe 123', ['built.exe'])]

    @pytest.mark.parametrize('hook, language', [('none', 'go'), ('fill', 'csharp'), ('keep', 'go'), ('clear', 'go')])
    async def test_without_a_command_nothing_is_added(self, api_v2_client, api_cookies, register, hook, language):
        """No hook, the hook of another language, and hooks that leave no command."""
        register(hook, language)
        assert await self._add(api_v2_client, api_cookies, dict(code='package main', language='go')) == \
            (HTTPStatus.BAD_REQUEST, dict(error=MISSING), [])

    @pytest.mark.parametrize('error', [TypeError, KeyError, AttributeError, OSError, RuntimeError])
    @pytest.mark.parametrize('executor', [dict(), dict(code='package main'), dict(build_target='built.exe'), dict(VALUES)], ids=' '.join)
    async def test_a_hook_that_fails_adds_nothing_and_the_answer_says_so(self, api_v2_client, api_cookies, monkeypatch, executor, error):
        async def fail(ability, executor):
            raise error('text of the plugin')
        monkeypatch.setattr(Executor, 'HOOKS', dict(go=fail))
        status, answer, links = await self._add(api_v2_client, api_cookies, dict(executor, language='go'))
        assert (status, links) == (HTTPStatus.BAD_REQUEST, [])
        assert "'go'" in answer['error'] and 'text of the plugin' not in answer['error']

    @pytest.mark.parametrize('hook', HOOKS)
    async def test_by_hand_and_by_a_planner_give_the_same(self, api_v2_client, api_cookies, test_agent, register, hook):
        """Whatever an executor has and a hook does, an agent gets what a planner would give it, or the answer is clear."""
        register(hook)
        different, executors = {}, list(make_executors())
        assert len(executors) >= 33
        for executor in executors:
            planned = await self._plan(test_agent, executor)
            status, answer, links = await self._add(api_v2_client, api_cookies, executor)
            added = [(b64decode(link.command).decode(), link.executor.payloads) for link in links]
            expected = (HTTPStatus.OK, planned) if planned else (HTTPStatus.BAD_REQUEST, [])
            if (status, added) != expected or (not planned and answer != dict(error=MISSING)):
                different[str(executor)] = (status, answer.get('error'), added, planned)
        assert not different
