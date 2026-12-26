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

import copy
import itertools
import re
from base64 import b64decode
from collections import Counter
from http import HTTPStatus
from pathlib import Path

import marshmallow as ma
import pytest

from app.objects.c_ability import Ability, AbilitySchema
from app.objects.c_agent import Agent
from app.objects.secondclass.c_executor import Executor, ExecutorSchema
from app.objects.secondclass.c_fact import Fact
from app.objects.secondclass.c_link import Link
from app.utility.base_object import AppConfigGlobalVariableIdentifier
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld
from app.utility.config_util import CONTACT_SECRETS

LINKS = '/api/v2/operations/123/links'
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


# How an executor gives its command: by itself, or with code for which a plugin makes one.
WAYS = (dict(command='run it'), dict(code='package main', language='go'), dict(VALUES))
# Fields that need a value of their own: what they name is looked up.
NAMED = dict(module='no.such.module', privilege='Elevated', access=BaseWorld.Access.RED.name)
FILLED_IN = (None, '', 'auto-generated', 'Manual Command', 'Manual command ability')
# The two ways differ here, and why.
DIFFERENT_ON_PURPOSE = {'timeout=0': 'By hand it means that no time is given. The agent gets the default one.'}
# Values for the variables of give_values(). Only the tests that store them have any. A shell reads some of the signs, so they are escaped.
KNOWN = (('some.value', 'alice', 2), ('some.value', 'it\'s "$HOME" \\1 & more', 1), ('other.value', 42, 1))


def give_values(name, field):
    """Values of each kind that a field allows. A text can also be empty, unknown to Caldera or a variable."""
    if isinstance(field, ma.fields.Nested):
        values = [{part: next(give_values(part, inner)) for part, inner in field.schema.fields.items()}]
    elif isinstance(field, ma.fields.List):
        values = [[next(give_values(name, field.inner))], []]
    elif isinstance(field, ma.fields.Dict):
        values = [{'own': 'own'}, {}]
    elif isinstance(field, ma.fields.Boolean):
        values = [True, False]
    elif isinstance(field, ma.fields.Integer):
        values = [7, 0]
    else:
        of_link, of_agent = [[word for word in kind.RESERVED.values() if isinstance(word, str)] for kind in (Link, Agent)]
        settings = ['#{%s}' % name for name in BaseWorld.get_config() if name.startswith('app.') and name not in CONTACT_SECRETS]
        assert settings
        values = [NAMED[name]] if name in NAMED else []
        values += ['own', '', ' ', 'two words', *map(' '.join, (of_link, of_agent, settings)), '#{some.value}', '#{some.value} #{paw}',
                   '#{some.value[filters(max=1)]} #{other.value} #{some.value}', *Executor.RESERVED.values()]
    yield from values
    if field.allow_none:
        yield None


def make_abilities():
    """An ability for each value of each field of it and of its executor, in each way to give a command. Before it, which value that is."""
    for way in WAYS:
        executor, ability = dict(name='sh', platform='linux', **way), dict(ability_id='made', name='made')
        for name, field in ExecutorSchema().fields.items():
            for value in give_values(name, field):
                yield f'{name}={value}', dict(ability, executors=[{**executor, name: value}])
        for name, field in AbilitySchema().fields.items():
            if name not in ('ability_id', 'executors'):
                for value in give_values(name, field):
                    yield f'{name}={value}', {**ability, 'executors': [dict(executor)], name: value}


def describe(link):
    """What an agent gets, and what is kept of the ability. By hand, empty fields of the ability are filled in. Each link has its own id."""
    shown = link.display
    command, plaintext_command = [b64decode(text).decode().replace(link.id, 'id of the link') for text in (link.command, link.plaintext_command)]
    return dict(command=command, plaintext_command=plaintext_command, executor=shown['executor'],
                ability={name: value for name, value in shown['ability'].items() if name != 'executors' and value not in FILLED_IN})


@pytest.fixture
def known_words(api_v2_client, monkeypatch):
    """Give the planning service of the test the classes that server.py names: they know the words that core fills in itself."""
    source = (Path(__file__).parents[3] / 'server.py').read_text()
    owners = {owner.__name__: owner for owner in (Agent, AppConfigGlobalVariableIdentifier, Executor, Link)}
    names = re.findall(r'\w+', re.search(r'global_variable_owners=\[(.*?)\]', source, re.DOTALL)[1])
    monkeypatch.setattr(BaseService.get_service('planning_svc'), '_global_variable_owners', [owners[name] for name in names])


@pytest.fixture
def register(monkeypatch):
    def set_hook(name, language='go'):
        monkeypatch.setattr(Executor, 'HOOKS', {language: HOOKS[name]} if HOOKS[name] else {})
    return set_hook


@pytest.mark.usefixtures('setup_operations_api_test')
class TestCommandsAddedByHand:

    @staticmethod
    async def _add(client, cookies, executor, of_ability=(), **more):
        """Get the answer and the new links of the operation."""
        operation, = await BaseService.get_service('data_svc').locate('operations', dict(id='123'))
        operation.state = 'running'  # Else the request waits until somebody continues the operation.
        count = len(operation.chain)
        body = dict(paw='123', executor={**dict(name='sh', platform='linux'), **executor}, **more)
        if of_ability is not None:
            body['ability'] = dict(dict(ability_id='made', name='made'), **dict(of_ability))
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

    async def test_any_ability_by_hand_and_by_a_planner(self, api_v2_client, api_cookies, test_agent, register, known_words):
        """Whatever an ability says, both ways give the agent the same command, or both refuse it."""
        register('fill')
        operation, = await BaseService.get_service('data_svc').locate('operations', dict(id='123'))
        operation.state = 'running'
        count, different, given = len(operation.chain), {}, Counter()
        for kind, ability in make_abilities():
            try:
                loaded = [AbilitySchema().load(copy.deepcopy(ability))]
            except (AttributeError, ValueError, ma.ValidationError):
                loaded = []  # Neither a file nor a request can make such an ability.
            planned = await BaseService.get_service('planning_svc').generate_and_trim_links(test_agent, operation, loaded)
            resp = await api_v2_client.post(URL, cookies=api_cookies, json=dict(paw='123', ability=ability, executor=ability['executors'][0]))
            added = operation.chain[count:]
            del operation.chain[count:]
            by_planner, by_hand = [describe(link) for link in planned], [describe(link) for link in added]
            given[len(planned)] += 1
            if by_hand != by_planner or resp.ok != bool(planned) or loaded and not (planned or resp.status == HTTPStatus.BAD_REQUEST):
                different[kind] = (resp.status, by_hand, by_planner)
        assert {kind: found for kind, found in different.items() if kind not in DIFFERENT_ON_PURPOSE} == {}
        assert set(different) == set(DIFFERENT_ON_PURPOSE)
        assert given[1] >= 407 and given[0] >= 124  # 3 more as long as the platform of an executor may be null.

    @pytest.mark.parametrize('of_ability, of_executor, reason', [
        (dict(), dict(platform='windows'), 'Needs windows'),
        (dict(privilege='Elevated'), dict(), 'Needs Elevated rights'),
        (dict(privilege='unheard of'), dict(), 'Needs unheard of rights'),
        (dict(), dict(command='cat #{one.value} #{other.value}'), 'No value for one.value, other.value.')])
    async def test_a_step_that_no_planner_gives_is_refused_and_the_answer_says_why(self, api_v2_client, api_cookies, of_ability, of_executor, reason):
        status, answer, links = await self._add(api_v2_client, api_cookies, dict(dict(command='id'), **of_executor), of_ability=of_ability)
        assert (status, links) == (HTTPStatus.BAD_REQUEST, [])
        assert reason in answer['error']

    @pytest.mark.parametrize('used, status, command, reason', [
        ([('host.user.name', 'alice'), ('host.file.path', '/tmp/a b')], HTTPStatus.OK, 'cat alice /tmp/a\\ b 123', None),
        ([('host.user.name', 'alice')], HTTPStatus.BAD_REQUEST, None, 'No value for host.file.path[filters(max=1)].'),
        ([('host.user.name', '#{one.value}'), ('host.file.path', '/tmp/a b')], HTTPStatus.OK, 'cat \\#\\{one.value\\} /tmp/a\\ b 123', None)])
    async def test_the_values_of_a_shown_step_go_into_its_command(self, api_v2_client, api_cookies, test_agent, used, status, command, reason):
        """The button "Re-run Link" sends a step with the variables in its command and the facts that filled them."""
        template = 'cat #{host.user.name} #{host.file.path[filters(max=1)]} #{paw}'
        body = dict(command=template, cleanup=['rm #{host.file.path}'])
        found, answer, links = await self._add(api_v2_client, api_cookies, body, used=[dict(trait=trait, value=value) for trait, value in used])
        assert (found, answer.get('command'), len(links)) == (status, command, int(status == HTTPStatus.OK))
        assert reason is None or reason in answer['error']
        if links:
            assert (answer['plaintext_command'], answer['executor']['command']) == (command, template)
            operation, = await BaseService.get_service('data_svc').locate('operations', dict(id='123'))
            operation.chain = links
            assert [link.raw_command for link in await BaseService.get_service('planning_svc').get_cleanup_links(operation, test_agent)] == ['rm /tmp/a\\ b']

    async def test_the_obfuscator_of_the_operation_changes_a_step_and_no_typed_command(self, api_v2_client, api_cookies, test_agent):
        """The agent gets a step as a planner gives it. What it was before is shown too."""
        operation, = await BaseService.get_service('data_svc').locate('operations', dict(id='123'))
        operation.obfuscator = 'base64'
        ability = Ability(ability_id='made', name='made', executors=[Executor(name='sh', platform='linux', command='id #{paw}')])
        planned, = await BaseService.get_service('planning_svc').generate_and_trim_links(test_agent, operation, [ability])
        status, answer, (added,) = await self._add(api_v2_client, api_cookies, dict(command='id #{paw}'))
        assert (status, answer['command'], answer['plaintext_command']) == (HTTPStatus.OK, planned.raw_command, 'id 123')
        assert added.raw_command == planned.raw_command != 'id 123'
        status, answer, _ = await self._add(api_v2_client, api_cookies, dict(command='id #{paw}'), of_ability=None)
        assert (status, answer['command'], answer['plaintext_command']) == (HTTPStatus.OK, 'id 123', 'id 123')

    @pytest.mark.parametrize('platform', ['linux', 'Linux'])
    async def test_a_command_without_an_ability_runs_as_it_was_typed(self, api_v2_client, api_cookies, test_agent, platform):
        """tmux has variables that look like those of Caldera. The platform is that of the agent, whatever the request says and
        however the agent writes it."""
        test_agent.platform = platform
        body = dict(command="tmux ls -F '#{session_name}'", platform='windows')
        used = [dict(trait='session_name', value='a fact with the same name')]
        status, answer, _ = await self._add(api_v2_client, api_cookies, body, of_ability=None, used=used)
        assert (status, answer['command'], answer['executor']['platform']) == (HTTPStatus.OK, body['command'], 'linux')

    async def test_what_was_added_can_be_added_again(self, api_v2_client, api_cookies, register, known_words):
        """The web interface sends the link that it was shown, to run a command once more. The agent gets the same command."""
        register('fill')
        operation, = await BaseService.get_service('data_svc').locate('operations', dict(id='123'))
        operation.state = 'running'
        count, different, tried = len(operation.chain), {}, 0
        parts = 'command', 'plaintext_command', 'ability'  # The plugin of the test adds its file each time.
        typed = [(text, dict(executor=dict(name='sh', platform='linux', command=text))) for text in ("tmux ls -F '#{session_name}'", 'cat #{paw}')]
        for kind, body in [*typed, *((kind, dict(ability=ability, executor=ability['executors'][0])) for kind, ability in make_abilities())]:
            resp = await api_v2_client.post(URL, cookies=api_cookies, json=dict(body, paw='123'))
            if resp.ok:
                tried += 1
                again = await api_v2_client.post(URL, cookies=api_cookies, json=await resp.json())
                found = [[describe(link)[part] for part in parts] for link in operation.chain[count:]]
                if not again.ok or found[1:] != found[:1]:
                    different[kind] = again.status, found
            del operation.chain[count:]
        assert different == {}
        assert tried >= 407

    @pytest.mark.parametrize('shown_by, cleanup', [(LINKS, False), (URL, False), pytest.param(LINKS, True, marks=pytest.mark.xfail(
        strict=True, raises=AssertionError, reason='A clean-up command that is sent as it is shown runs its step again, not the clean-up.'))])
    async def test_what_a_planner_gives_can_be_added_as_it_is_shown(self, api_v2_client, api_cookies, test_agent, register, known_words, shown_by, cleanup):
        """A step that a planner gave, to run it once more, and a step that the server offers. The agent gets the same command: the
        facts that the planner took are in the link, and their values go into the command again."""
        register('fill')
        data_svc, planning_svc = BaseService.get_service('data_svc'), BaseService.get_service('planning_svc')
        operation, = await data_svc.locate('operations', dict(id='123'))
        operation.state = 'running'
        for trait, value, score in KNOWN:
            await BaseService.get_service('knowledge_svc').add_fact(Fact(trait, value, score=score, source=operation.id))
        abilities = []
        for number, (_, ability) in enumerate(make_abilities()):
            try:
                abilities.append(AbilitySchema().load(dict(copy.deepcopy(ability), ability_id='made %d' % number)))
            except (AttributeError, ValueError, ma.ValidationError):
                continue  # Neither a file nor a request can make such an ability.
            abilities[-1].access = operation.access
            await data_svc.store(abilities[-1])
        if shown_by == LINKS:
            operation.chain = await planning_svc.generate_and_trim_links(test_agent, operation, abilities)
        if cleanup:
            operation.chain = list(await planning_svc.get_cleanup_links(operation, test_agent))
        shown = await (await api_v2_client.get(shown_by, cookies=api_cookies)).json()
        given = {link.id: link for link in (operation.chain if shown_by == LINKS else operation.potential_links)}
        assert set(given) == {link['id'] for link in shown}
        different, parts = {}, ('command', 'plaintext_command', 'ability')  # The plugin of the test adds its file each time.
        for link in shown:
            resp = await api_v2_client.post(URL, cookies=api_cookies, json=link)
            added, link = (operation.chain.pop() if resp.ok else None), given[link['id']]
            if not added or [describe(added)[part] for part in parts] != [describe(link)[part] for part in parts] or added.used != link.used:
                different[link.ability.ability_id] = resp.status, (await resp.json()).get('error'), link.raw_command, added and added.raw_command
        assert given
        assert different == {}
        assert cleanup or len(given) >= 448 and len([link for link in given.values() if link.used]) >= 20

    async def test_what_the_old_api_added_can_be_added_again(self, api_v2_client, api_cookies):
        operation, = await BaseService.get_service('data_svc').locate('operations', dict(id='123'))
        operation.state, command = 'running', "tmux ls -F '#{session_name}'"
        answer = await BaseService.get_service('rest_svc').add_manual_command({}, dict(operation='123', agent='123', executor='sh', command=command))
        shown, = [link for link in operation.display['chain'] if link['id'] == answer['link']]
        again = await api_v2_client.post(URL, cookies=api_cookies, json=shown)
        assert (again.status, describe(operation.chain[-1])['command']) == (HTTPStatus.OK, describe(operation.chain[-2])['command'])
