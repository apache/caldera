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
"""An agent gets a command without an operation: a user chooses an ability, the agent takes the command, and the user reads the result.
The routes below an agent come from the app, so a new one is tested without a change here."""

import base64
import itertools
import json
import pkgutil
import re
from http import HTTPStatus

import pytest

import app.obfuscators
from app.objects.c_ability import Ability
from app.objects.c_agent import Agent
from app.objects.c_obfuscator import Obfuscator
from app.objects.secondclass.c_executor import Executor
from app.objects.secondclass.c_fact import Fact
from app.objects.secondclass.c_link import Link, LinkSchema
from app.obfuscators import base64_basic
from app.utility.base_obfuscator import CannotObfuscateError
from app.utility.base_world import BaseWorld
from tests.api.v2.changes_page import KEYS, NAME

Access = BaseWorld.Access
STATES = Link.states.fget(None)
AGENT = '/api/v2/agents/{paw}'
DIRECT = 'direct-%s'  # the id of the command that the agent of each team got without an operation

# A valid body for each route below an agent that takes one, and what it changes in the command that the agent has.
BODIES = {
    ('POST', '/links'): dict(ability_id=NAME, obfuscator='plain-text'),
    ('PATCH', '/links/{link_id}'): dict(status=STATES['DISCARD']),
}
CONDITIONS = [  # What decides whether an agent gets a command: the values of each condition
    [('linux', ['sh']), ('linux', ['bash', 'sh']), ('windows', ['psh']), ('windows', [])],  # platform and executors of the agent
    ['User', 'Elevated'],  # its rights
    [[], [('linux', 'sh')], [('windows', 'psh'), ('darwin', 'sh')]],  # what the ability has a command for
    [None, 'Elevated'],  # the rights that it needs
    ['', 'id', 'id #{a.b}', 'id #{a.b} #{c.d}'],  # its command
    [[], [('a.b', 'one')], [('a.b', 'one'), ('c.d', 'two')]],  # the facts in the request
]


def encode(text):
    return base64.b64encode(text.encode()).decode()


def decode(text):
    return base64.b64decode(text).decode()


def v2_routes(server):
    v2, = [resource.get_info()['app'] for resource in server.client.app.router.resources() if resource.canonical == '/api/v2']
    return v2.router.routes()


def routes_below_agents(server):
    """{(method, path below the agent): whether it takes a body}"""
    return {(route.method, route.resource.canonical.removeprefix(AGENT)): any(s['location'] == 'json' for s in getattr(route.handler, '__schemas__', []))
            for route in v2_routes(server) if route.resource.canonical.startswith(AGENT + '/') and route.method != 'HEAD'}


def give_link(server, team, link_id, **values):
    """The agent of a team has a command, as if it got it from the old API or from v2."""
    link = server.make_link(link_id, team)
    link.access = Access[team.upper()]
    for name, value in values.items():
        setattr(link, name, value)
    server.get('agents', team).links.append(link)
    return link


async def state(server):
    facts = await server.services['knowledge_svc'].get_facts(criteria=None)
    return json.dumps([[agent.display, [(link.display, link.plaintext_command) for link in agent.links]] for agent in server.data_svc.ram['agents']] +
                      [operation.display for operation in server.data_svc.ram['operations']] + [fact.display for fact in facts], default=str, sort_keys=True)


async def ask(server, method, path='/links', team='red', paw='red', link_id=DIRECT % 'red', **body):
    path = AGENT + path
    return await server.request(method, path.format(paw=paw, link_id=link_id), team, **(dict(json=body) if body else {}))


async def beacon(server, paw, results=()):
    """The agent calls -> its commands"""
    agent = server.get('agents', paw)
    call = dict(paw=paw, platform=agent.platform, executors=agent.executors, privilege=agent.privilege, results=results)
    return (await server.services['contact_svc'].handle_heartbeat(**call))[1]


@pytest.fixture
async def agents(server):
    """A server with an agent of each team that has a command of its own."""
    for team in KEYS:
        give_link(server, team, DIRECT % team)
    await server.data_svc.store(Obfuscator(name='base64', description='', module='app.obfuscators.base64_basic'))
    return server


class TestRoutesBelowAnAgent:

    async def test_tables_match_the_app(self, agents):
        found = routes_below_agents(agents)
        assert len(found) >= 3
        assert {route for route, has_body in found.items() if has_body} == set(BODIES)

    async def test_only_the_team_of_the_agent_can_use_them(self, agents):
        """Who may not use the agent, and who names something that the agent does not have, changes nothing. The owner is answered."""
        callers = [(dict(team='blue'), HTTPStatus.FORBIDDEN), (dict(team=None), HTTPStatus.UNAUTHORIZED), (dict(paw='nobody'), HTTPStatus.NOT_FOUND)]
        others = [DIRECT % 'blue', 'red', 'potential-red', 'nothing']  # of the other agent, of an operation, a proposal, nothing
        wrong, asked, before = [], 0, await state(agents)
        for method, path in sorted(routes_below_agents(agents)):  # GET, PATCH, POST: the last one gives a new command
            body = BODIES.get((method, path), {})
            for caller, expected in callers + [(dict(link_id=link_id), HTTPStatus.NOT_FOUND) for link_id in others if '{link_id}' in path]:
                status, answer = await ask(agents, method, path, **caller, **body)
                asked += 1
                if status != expected or not answer or await state(agents) != before:
                    wrong.append((method, path, caller, status, answer))
            status, answer = await ask(agents, method, path, **body)
            if status != HTTPStatus.OK or (await state(agents) != before) != ((method, path) in BODIES):
                wrong.append((method, path, status, answer))
            before = await state(agents)
        assert asked >= 17
        assert wrong == []


class TestGiveACommand:

    async def test_the_agent_gets_it_and_the_user_its_result(self, agents):
        facts = [dict(trait='a.b', value='one')]
        ability = Ability(ability_id='with-value', name='with-value', tactic='discovery', executors=[Executor('sh', 'linux', command='echo #{a.b}')])
        ability.access = Access.APP
        await agents.data_svc.store(ability)
        agents.get('agents', 'red').links.clear()
        status, answer = await ask(agents, 'POST', ability_id='with-value', obfuscator='base64', facts=facts)
        assert status == HTTPStatus.OK, answer
        link, = agents.get('agents', 'red').links
        assert answer == [json.loads(json.dumps(link.display))]
        assert (link.ability.ability_id, link.paw, decode(link.plaintext_command)) == ('with-value', 'red', 'echo one')
        kept = await agents.services['knowledge_svc'].get_facts(criteria=dict(trait='a.b'))
        assert [(fact.value, fact.source, fact.access) for fact in kept] == [('one', 'red', Access.RED)]
        path = '/links/{link_id}/result'
        status, answer = await ask(agents, 'GET', path, link_id=link.id)
        assert (status, answer['link']['id'], answer['result']) == (HTTPStatus.OK, link.id, '')
        instruction, = await beacon(agents, 'red')
        assert (instruction.id, decode(instruction.command)) == (link.id, decode(link.command)) and encode('echo one') in decode(link.command)
        await beacon(agents, 'red', results=[dict(id=link.id, output=encode('one'), stderr='', exit_code='0', status=0, pid=1)])
        status, answer = await ask(agents, 'GET', path, link_id=link.id)
        assert (status, answer['link']['status'], answer['link']['id']) == (HTTPStatus.OK, STATES['SUCCESS'], link.id)
        assert json.loads(decode(answer['result']))['stdout'] == 'one'

    @pytest.mark.parametrize('refused, given', [((), 2), (('two',), 0), (('one', 'two'), 0)])
    async def test_the_agent_gets_all_commands_or_none(self, agents, monkeypatch, refused, given):
        """An ability has a command for each of two values. If one cannot be obfuscated, the answer says why, and the agent does not get the other one."""
        hide = base64_basic.Obfuscation.sh

        def _sh(self, link, **kwargs):
            if any(value in decode(link.command) for value in refused):
                raise CannotObfuscateError('it does not take this value')
            return hide(link, **kwargs)
        monkeypatch.setattr(base64_basic.Obfuscation, 'sh', _sh)
        ability = Ability(ability_id='with-value', name='with-value', tactic='discovery', executors=[Executor('sh', 'linux', command='echo #{a.b}')])
        ability.access = Access.APP
        await agents.data_svc.store(ability)
        agent = agents.get('agents', 'red')
        agent.links.clear()
        status, answer = await ask(agents, 'POST', ability_id='with-value', obfuscator='base64', facts=[dict(trait='a.b', value=value) for value in ('one', 'two')])
        assert len(agent.links) == given == len(await beacon(agents, 'red'))
        if given:
            assert (status, [link['id'] for link in answer]) == (HTTPStatus.OK, [link.id for link in agent.links])
        else:
            assert (status, answer['error']) == (HTTPStatus.BAD_REQUEST, 'The obfuscator base64 could not change the command: it does not take this value')
            assert not await agents.services['knowledge_svc'].get_facts(criteria=dict(trait='a.b'))
        facts = [Fact(trait='a.b', value=value) for value in ('one', 'two')]
        assert len(await agent.task([ability], 'base64', facts)) == 2 - len(refused), 'Who asks for no reasons gets the others, as at the first call of an agent.'

    async def test_the_old_api_does_the_same(self, agents):
        """Both ways of giving a command: the same links, facts and result."""
        body, given = dict(ability_id=NAME, obfuscator='base64', facts=[dict(trait='a.b', value='one')]), []
        agent, facts = agents.get('agents', 'red'), agents.services['knowledge_svc']
        for method, path, more in (('POST', '/api/rest', dict(index='task', paw='red')), ('POST', AGENT.format(paw='red') + '/links', {})):
            agent.links.clear()
            await facts.delete_fact(criteria=dict(trait='a.b'))
            status, answer = await agents.request(method, path, json=dict(body, **more))
            link, = agent.links
            shown = json.loads(json.dumps(link.display).replace(link.id, '<id>').replace(str(link.unique), '<id>'))
            shown.pop('decide')
            kept = [(fact.trait, fact.value, fact.source, fact.access) for fact in await facts.get_facts(criteria=dict(trait='a.b'))]
            given.append((status, len(answer), answer[0]['id'] == link.id, shown, kept))
        assert given[0] == given[1] and given[0][4] == [('a.b', 'one', 'red', Access.RED)]

    async def test_it_is_given_or_the_answer_says_why_not(self, agents):
        """Each combination of the conditions, with every obfuscator that Caldera has and with two that cannot be used. The agent
        takes the command at its next call if the answer is 200, and nothing is kept if it is not."""
        obfuscators = [module.name for module in pkgutil.iter_modules(app.obfuscators.__path__)]
        for name, module in ((name, 'app.obfuscators.' + name) for name in (*obfuscators, 'broken')):
            await agents.data_svc.store(Obfuscator(name=name, description='', module=module))
        usable, tried, given, reasons, wrong = set(obfuscators), 0, 0, set(), []
        for number, (computer, rights, places, needed, command, facts) in enumerate(itertools.product(*CONDITIONS)):
            for obfuscator in (*obfuscators, 'broken', 'unknown') if number % 7 == 0 else ['plain_text']:
                tried += 1
                agents.data_svc.ram['agents'].clear()
                agents.data_svc.ram['abilities'].clear()
                await agents.services['knowledge_svc'].delete_fact(criteria=dict(source='red'))
                agent = Agent(paw='red', platform=computer[0], executors=list(computer[1]), privilege=rights)
                ability = Ability(ability_id='chosen', name='chosen', tactic='discovery', privilege=needed,
                                  executors=[Executor(name, platform, command=command) for platform, name in places])
                agent.access = ability.access = Access.RED
                await agents.data_svc.store(agent)
                await agents.data_svc.store(ability)
                before = await state(agents)
                status, answer = await ask(agents, 'POST', ability_id='chosen', obfuscator=obfuscator, facts=[dict(trait=t, value=v) for t, v in facts])
                possible = bool(command and any(p == computer[0] and name in computer[1] for p, name in places) and (not needed or rights == needed) and
                                set(re.findall('#{(.*?)}', command)) <= {trait for trait, _ in facts} and obfuscator in usable)
                case = (computer, rights, places, needed, command, facts, obfuscator, status, answer)
                if status != (HTTPStatus.OK if possible else HTTPStatus.BAD_REQUEST):
                    wrong.append(case)
                elif possible:
                    given += 1
                    taken = await beacon(agents, 'red')
                    if not taken or [link['id'] for link in answer] != [instruction.id for instruction in taken]:
                        wrong.append(case)
                else:
                    reasons.add(answer['error'])
                    if not answer['error'] or await state(agents) != before:
                        wrong.append(case)
        assert tried >= 800 and given >= 40 and len(reasons) >= 8, (tried, given, reasons)
        assert not wrong, '%d of %d\n%s' % (len(wrong), tried, '\n'.join(map(str, wrong[:20])))

    @pytest.mark.parametrize('owner, status', [(Access.RED, HTTPStatus.OK), (Access.APP, HTTPStatus.OK), (Access.BLUE, HTTPStatus.BAD_REQUEST),
                                               (Access.HIDDEN, HTTPStatus.BAD_REQUEST)])
    async def test_an_ability_of_somebody_else(self, agents, owner, status):
        agents.data_svc.ram['abilities'][0].access = owner
        before = await state(agents)
        answered, answer = await ask(agents, 'POST', **BODIES['POST', '/links'])
        assert answered == status and (await state(agents) != before) == (status == HTTPStatus.OK)
        if status != HTTPStatus.OK:
            assert answer == await self._answer_for_no_ability(agents)

    @staticmethod
    async def _answer_for_no_ability(agents):
        return (await ask(agents, 'POST', ability_id='nothing', obfuscator='plain-text'))[1]

    @pytest.mark.parametrize('body, field', [
        (dict(obfuscator='plain-text'), 'ability_id'), (dict(ability_id=NAME), 'obfuscator'), (dict(BODIES['POST', '/links'], unknown='text'), 'unknown'),
        (dict(BODIES['POST', '/links'], facts='text'), 'facts')])
    async def test_a_field_that_is_missing_or_wrong_is_named(self, agents, body, field):
        before = await state(agents)
        status, answer = await ask(agents, 'POST', **body)
        assert status == HTTPStatus.UNPROCESSABLE_ENTITY and list(answer['json']) == [field] and await state(agents) == before


class TestChangeACommand:

    PATH = '/links/{link_id}'

    async def test_a_command_that_waits(self, agents):
        """The agent takes the new command."""
        link = agents.get('agents', 'red').links[0]
        status, answer = await ask(agents, 'PATCH', self.PATH, command='whoami')
        assert (status, answer) == (HTTPStatus.OK, json.loads(json.dumps(link.display)))
        assert (link.command, link.plaintext_command, link.status) == (encode('whoami'), encode('whoami'), STATES['EXECUTE'])
        assert (link.executor.command, link.ability.find_executor(link.executor.name, link.executor.platform).command) == ('whoami', 'whoami')
        instruction, = await beacon(agents, 'red')
        assert decode(instruction.command) == 'whoami'

    async def test_the_old_text_stands_nowhere(self, agents):
        """Each route that changes the command of a link, also one that is not below an agent or comes later. The answer has the old text in no
        place, and the ability and the executor, which others may use, keep it."""
        routes = [(route.method, route.resource.canonical) for route in v2_routes(agents) if route.method in ('PATCH', 'PUT')
                  for schema in getattr(route.handler, '__schemas__', []) if schema['location'] == 'json' and isinstance(schema['schema'], LinkSchema)]
        assert len(routes) >= 2
        for number, (method, path) in enumerate(routes):
            executor = Executor(name='sh', platform='linux', command='old text')
            ability = Ability(ability_id=NAME, name=NAME, executors=[executor, Executor(name='sh', platform='darwin', command='another')])
            link = give_link(agents, 'red', 'link-%s' % number, executor=executor, ability=ability, command=encode('old text'), plaintext_command=encode('old text'))
            agents.get('operations', 'red').chain.append(link)
            before = ability.display
            status, answer = await agents.request(method, path.format(paw='red', id='red', link_id=link.id), json=dict(command='whoami'))
            shown = json.dumps(answer)
            assert status == HTTPStatus.OK and shown.count('whoami') == 4 and 'old text' not in shown and encode('old text') not in shown, (method, path, answer)
            assert (ability.display, executor.command) == (before, 'old text')

    async def test_a_command_that_nobody_wants(self, agents):
        """The agent does not take it, and it is known who has decided that."""
        link = agents.get('agents', 'red').links[0]
        assert (await ask(agents, 'PATCH', self.PATH, status=STATES['DISCARD']))[0] == HTTPStatus.OK
        assert link.status == STATES['DISCARD'] and await beacon(agents, 'red') == []
        assert {name: link.decision[name] for name in ('state', 'set_by', 'set_by_type')} == dict(state='discarded', set_by='red', set_by_type='api_key')

    @pytest.mark.parametrize('name', STATES)
    async def test_every_status(self, agents, name):
        """Each one is taken over. A command that has ended or is discarded stays as it is."""
        link = agents.get('agents', 'red').links[0]
        assert (await ask(agents, 'PATCH', self.PATH, status=STATES[name]))[0] == HTTPStatus.OK and link.status == STATES[name]
        before, ended = await state(agents), name in ('DISCARD', 'ERROR', 'HIGH_VIZ', 'SUCCESS', 'TIMEOUT')
        status, answer = await ask(agents, 'PATCH', self.PATH, status=STATES['EXECUTE'], command='whoami')
        assert (status, 'error' in answer, await state(agents) == before) == (HTTPStatus.FORBIDDEN if ended else HTTPStatus.OK, ended, ended)

    @pytest.mark.parametrize('body, status', [
        (dict(status=99), HTTPStatus.BAD_REQUEST), (dict(status='text'), HTTPStatus.UNPROCESSABLE_ENTITY), (dict(command=''), HTTPStatus.BAD_REQUEST),
        (dict(command=['text']), HTTPStatus.UNPROCESSABLE_ENTITY), (dict(status=99, command='whoami'), HTTPStatus.BAD_REQUEST)])
    async def test_a_wrong_value(self, agents, body, status):
        before = await state(agents)
        assert (await agents.request('PATCH', (AGENT + self.PATH).format(paw='red', link_id=DIRECT % 'red'), json=body))[0] == status
        assert await state(agents) == before

    async def test_a_command_that_the_agent_has(self, agents):
        """Another text would not be what runs. Its status can still be changed, and so can the same text be sent again."""
        link = agents.get('agents', 'red').links[0]
        await beacon(agents, 'red')
        assert link.collect
        before = await state(agents)
        assert (await ask(agents, 'PATCH', self.PATH, command='whoami'))[0] == HTTPStatus.FORBIDDEN and await state(agents) == before
        assert (await ask(agents, 'PATCH', self.PATH, command='id red', status=STATES['DISCARD']))[0] == HTTPStatus.OK
        assert link.status == STATES['DISCARD']

    async def test_a_command_that_the_agent_gets_meanwhile(self, agents, monkeypatch):
        """The agent calls while the server looks up who has the command. It is not changed behind its back."""
        link, rest_svc = agents.get('agents', 'red').links[0], agents.services['rest_svc']
        look_up = rest_svc._get_authorized_link

        async def _look_up(*args):
            await beacon(agents, 'red')
            return await look_up(*args)
        monkeypatch.setattr(rest_svc, '_get_authorized_link', _look_up)
        assert (await ask(agents, 'PATCH', self.PATH, command='whoami'))[0] == HTTPStatus.FORBIDDEN
        assert link.collect and (link.command, link.status) == (encode('id red'), STATES['EXECUTE'])


class TestSeveralOwners:
    """The same command, or another one with its id, can be in an operation. Everybody who has it decides, as in the old API."""

    @pytest.mark.parametrize('same', [True, False], ids=['the same command', 'another one with its id'])
    @pytest.mark.parametrize('owner', [Access.RED, Access.BLUE])
    async def test_an_operation_has_it_too(self, agents, owner, same):
        link, operation = agents.get('agents', 'red').links[0], agents.get('operations', 'red')
        operation.access = owner
        operation.chain.append(link if same else agents.make_link(link.id, 'red'))
        before, expected = await state(agents), HTTPStatus.OK if owner == Access.RED else HTTPStatus.FORBIDDEN
        for method, path in sorted(route for route in routes_below_agents(agents) if '{link_id}' in route[1]):
            status, answer = await ask(agents, method, path, **BODIES.get((method, path), {}))
            assert status == expected, answer
            assert expected == HTTPStatus.OK or answer['error'] and await state(agents) == before

    async def test_only_the_command_of_the_agent_is_shown_and_changed(self, agents):
        """Whatever a request below an agent does, another command with the same id in an operation is neither in the answer nor changed."""
        link, operation = agents.get('agents', 'red').links[0], agents.get('operations', 'red')
        other = agents.make_link(link.id, 'red')
        other.access, other.command = Access.RED, encode('other command')
        operation.chain.append(other)
        before, routes = json.dumps(other.display), sorted(route for route in routes_below_agents(agents) if '{link_id}' in route[1])
        assert len(routes) >= 2
        for method, path in routes:
            status, answer = await ask(agents, method, path, **BODIES.get((method, path), {}))
            assert status == HTTPStatus.OK and 'other command' not in json.dumps(answer) and json.dumps(other.display) == before, (method, path)
        link.status = STATES['PAUSE']
        status, answer = await ask(agents, 'PATCH', '/links/{link_id}', command='whoami', status=STATES['EXECUTE'])
        assert (status, answer['command'], json.dumps(other.display)) == (HTTPStatus.OK, 'whoami', before)
        assert (link.command, link.plaintext_command, link.status) == (encode('whoami'), encode('whoami'), STATES['EXECUTE'])

    async def test_a_number_as_id(self, agents):
        """The commands of an old saved state can have one."""
        agents.get('agents', 'red').links[0].id = 654321
        assert (await ask(agents, 'GET', '/links/{link_id}/result', link_id='654321'))[0] == HTTPStatus.OK
