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

"""For the tests of /api/v2/changes: a server with objects of every team, and a page that keeps up with it."""

import asyncio
import copy
import json
from datetime import datetime, timezone
from pathlib import Path

import yaml
from aiohttp import test_utils, web

import server
from app.api.rest_api import RestApi
from app.api.v2 import make_app, request_size_middleware
from app.api.v2.security import pass_option_middleware
from app.objects.c_ability import Ability
from app.objects.c_adversary import DEFAULT_OBJECTIVE_ID, Adversary
from app.objects.c_agent import Agent
from app.objects.c_obfuscator import Obfuscator
from app.objects.c_objective import Objective
from app.objects.c_operation import Operation
from app.objects.c_planner import Planner
from app.objects.c_schedule import Schedule
from app.objects.c_source import Source
from app.objects.secondclass.c_executor import Executor
from app.objects.secondclass.c_fact import Fact
from app.objects.secondclass.c_goal import Goal
from app.objects.secondclass.c_link import Link
from app.objects.secondclass.c_relationship import Relationship
from app.objects.secondclass.c_rule import Rule, RuleAction
from app.service.app_svc import AppService
from app.service.auth_svc import HEADER_API_KEY, AuthService
from app.service.contact_svc import ContactService
from app.service.data_svc import DataService
from app.service.event_svc import EventService
from app.service.file_svc import FileSvc
from app.service.knowledge_svc import KnowledgeService
from app.service.learning_svc import LearningService
from app.service.planning_svc import PlanningService
from app.service.rest_svc import RestService
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld

NAME = 'example'  # the name and id of everything that has no team
KEYS = dict(red='example-red', blue='example-blue')  # the API key of each team, and the password of its user
USERS = {team: {team: KEYS[team]} for team in KEYS}


class WebServer(test_utils.TestServer):
    """Like the one that server.py starts, it does not end the work on a request when the caller has gone."""

    async def _make_runner(self, **options):
        return await super()._make_runner(**dict(options, handler_cancellation=False))


class Server:
    """Both APIs and the login, with everything that one operation of each team needs, in the current folder."""

    root = Path(__file__).resolve().parents[3]

    async def start(self):
        app = web.Application(middlewares=[pass_option_middleware, request_size_middleware])
        AppService(app)
        for service in (AuthService, ContactService, DataService, EventService, FileSvc, KnowledgeService, LearningService,
                        PlanningService, RestService):
            service()
        self.services = BaseService.get_services()
        self.data_svc, self.auth_svc = self.services['data_svc'], self.services['auth_svc']
        await self.auth_svc.apply(app, BaseWorld.get_config('users'))
        await self.auth_svc.set_login_handlers(self.services)
        await RestApi(self.services).enable()
        self.services['app_svc'].register_subapp('/api/v2', make_app(self.services))
        server.init_swagger_documentation(app)
        self.client = test_utils.TestClient(WebServer(app))
        await self.client.start_server()

    async def stop(self):
        await self.client.close()

    async def store_objects(self):
        executor = Executor(name='sh', platform='linux', command='id')
        ability = Ability(ability_id=NAME, name=NAME, tactic='discovery', technique_id='T0', technique_name=NAME, executors=[executor])
        adversary, seed = Adversary(adversary_id=NAME, name=NAME, atomic_ordering=[NAME]), Fact(trait=NAME, value='seed', source=NAME)
        source = Source(id=NAME, name=NAME, facts=[seed], rules=[Rule(RuleAction.DENY, trait=NAME)], relationships=[Relationship(source=seed, edge=NAME)])
        planner = Planner(planner_id=NAME, name=NAME, module='app.planners.atomic', params={}, description=NAME)
        parts = dict(adversary=adversary, planner=planner, source=source)
        objective = Objective(id=NAME, name=NAME, goals=[Goal()])
        for obj in (ability, adversary, planner, source, objective,
                    Objective(id=DEFAULT_OBJECTIVE_ID, name='default'), Schedule('0 0 1 1 *', Operation(name='task', group='', **parts), id=NAME),
                    Obfuscator(name='plain-text', description='', module='app.obfuscators.plain_text')):
            obj.access = BaseWorld.Access.APP
            await self.data_svc.store(obj)
        for folder, obj in (('abilities/discovery', ability), ('adversaries', adversary), ('objectives', objective), ('planners', planner), ('sources', source)):
            path = Path('data', folder, NAME + '.yml')
            path.parent.mkdir(exist_ok=True)
            shown = json.loads(json.dumps(obj.display))
            path.write_text(yaml.safe_dump([dict(shown, id=shown.pop('ability_id'))] if obj is ability else shown))
        for team in KEYS:
            await self.add_operation(team, parts, ability, executor)
        fact, link = Fact(trait=NAME, value=NAME, source=NAME), self.get('operations', 'red').chain[0]
        for add, found, obj in (('add_fact', link.facts, fact), ('add_relationship', link.relationships, Relationship(source=fact, edge=NAME))):
            obj.access = BaseWorld.Access.RED
            found.append(obj)
            await getattr(self.services['knowledge_svc'], add)(obj)

    async def add_operation(self, team, parts, ability, executor, access=None):
        """Everything of the operation has the name of the team."""
        agent = Agent(paw=team, group=team, host=team, platform='linux', executors=['sh'])
        operation = Operation(id=team, name=team, group=team, agents=[agent], **parts)
        operation.objective = Objective(id=team, name=team, goals=[Goal()])
        operation.set_start_details()
        operation.steps_at_start = await operation._describe_steps(self.data_svc)
        agent.access = operation.access = access or BaseWorld.Access[team.upper()]
        operation.add_link(self.make_link(team, team, ability=ability, executor=executor))
        operation.chain[0].collect = datetime.now(timezone.utc)
        operation.potential_links = [self.make_link('potential-' + team, team, ability=ability, executor=executor)]
        for obj in (agent, operation):
            await self.data_svc.store(obj)

    @staticmethod
    def make_link(link_id, team, ability=None, executor=None):
        executor = executor or Executor(name='sh', platform='linux', command='id')
        ability = ability or Ability(ability_id=NAME, name=NAME, tactic='discovery', executors=[executor])
        link = Link(id=link_id, paw=team, host=team, command=BaseWorld.encode_string('id ' + team), ability=ability, executor=executor)
        link.facts, link.used = [Fact(trait=team, value=link_id)], [Fact(trait=team, value=team)]
        link.relationships = [Relationship(source=link.facts[0], edge=team)]
        return link

    def get(self, kind, name):
        return next(obj for obj in self.data_svc.ram[kind] if name in (getattr(obj, 'paw', None), getattr(obj, 'id', None)))

    async def request(self, method, path, team='red', **options):
        """-> The status and the answer."""
        headers = {HEADER_API_KEY: KEYS[team]} if team else {}
        async with self.client.request(method, path, headers=headers, **options) as response:
            return response.status, await (response.json() if response.content_type == 'application/json' else response.text())


class Page:
    """Loads everything once and then only what has changed, as a page of the web interface does."""

    # What an answer has apart, only for the operation of the page -> where that has it, and its id
    PARTS = dict(adversaries=('adversary', 'adversary_id'), sources=('source', 'id'))

    def __init__(self, server, team='red', operation=None):
        self.server, self.team, self.operation = server, team, operation
        self.cursor, self.answers, self.loaded, self.ids = None, [], 0, {}
        self.changed_at, self.is_below_old = None, False  # whether to ask again for what is worked out from the operation, as its report

    async def ask(self, **fields):
        status, answer = await self.server.request('POST', '/api/v2/changes', self.team, json=dict(
            dict(since=self.cursor, operation=self.operation), **fields))
        assert status == 200, answer
        self.answers.append(copy.deepcopy(answer))
        return answer

    async def read(self):
        """What the page has to show, from the other routes."""
        shown = dict(links={}, host_group={})
        for kind, name in (('operations', 'id'), ('agents', 'paw')):
            status, objects = await self.server.request('GET', '/api/v2/' + kind, self.team)
            assert status == 200, objects
            shown[kind] = {obj[name]: self._take(kind, obj) for obj in objects}
            for obj in objects:
                if kind == 'operations' and obj['id'] == self.operation:
                    shown['links'] = {link['id']: link for link in obj['chain']}
                    shown['host_group'] = {agent['paw']: self._take('agents', agent) for agent in obj['host_group']}
        return shown

    def _take(self, kind, shown):
        """What the page keeps of an object: not the parts that it gets by themselves, and the progress and the whole profile and
        fact source only of its operation. Of the facts in them not the score and the finders, which no page shows there."""
        def shorten(holders):
            return [dict(holder, facts=[{name: value for name, value in fact.items() if name not in Fact.UNNOTED} for fact in holder['facts']])
                    if 'facts' in holder else holder for holder in holders]

        left_out = {'chain', 'host_group', 'links_total', 'changed_at'} if kind == 'operations' else {'links'}
        parts = {}
        if kind == 'operations' and shown['id'] != self.operation:
            left_out.add('progress')
            parts = {part: {key: shown[part][key] for key in (name, 'name')} for part, name in self.PARTS.values() if shown[part]}
        elif kind == 'operations':
            parts = dict(source=shown['source'] and shorten([shown['source']])[0],
                         progress=dict(shown['progress'], goals=shorten(shown['progress'].get('goals', []))))
        return dict({name: value for name, value in shown.items() if name not in left_out}, **parts)

    async def load(self):
        """The first question after that gets an answer at once."""
        self.loaded += 1
        self.cursor = (await self.ask(since=None))['cursor']
        self.shown, self.ids = await self.read(), {}
        await self.follow()

    async def follow(self):
        """Take over all changes that there are, up to the first answer that says there are no more."""
        while True:
            answer = await self.ask()
            self.cursor = answer['cursor']
            if answer['reset']:
                return await self.load()
            self._take_over(answer)
            if not answer['more']:
                return self._put_in_order() or await self.load()

    def _take_over(self, answer):
        for operation in answer['operations']:
            if operation['id'] == self.operation:
                self.is_below_old |= operation['changed_at'] != self.changed_at or bool(answer['links'] or answer['host_group'])
                self.links_total, self.changed_at = operation['links_total'], operation['changed_at']
                known = self.shown['operations'].get(self.operation, {})
                operation['progress'] = dict(known.get('progress', {}), **operation['progress'])
                for kind, (part, name) in self.PARTS.items():
                    if operation[part]:
                        operation[part] = next((whole for whole in (*answer[kind], known.get(part) or {}) if whole.get(name) == operation[part][name]), None)
            self.shown['operations'][operation['id']] = self._take('operations', operation)
        for kind, name in (('agents', 'paw'), ('host_group', 'paw'), ('links', 'id')):
            self.shown[kind].update({obj[name]: obj for obj in answer[kind]})
        if 'ids' in answer:
            self.ids = answer['ids']

    def _put_in_order(self):
        """-> False if the page does not have something that is there now."""
        for kind, names in self.ids.items():
            if not set(names) <= self.shown[kind].keys():
                return False
            self.shown[kind] = {name: self.shown[kind][name] for name in names}
        if self.operation in self.shown['operations']:
            has_parts = all(self.shown['operations'][self.operation][part] is not None for part, _ in self.PARTS.values())
            return has_parts and self.links_total == len(self.shown['links'])
        self.shown.update(links={}, host_group={})
        return True


async def until(condition, seconds=20):
    """Wait until something that other tasks do is done."""
    async with asyncio.timeout(seconds):
        while not condition():
            await asyncio.sleep(0.01)
