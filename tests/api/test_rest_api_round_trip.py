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

import ast
import functools
import inspect
import json
import pathlib
import textwrap
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import yaml
from aiohttp import web

from app.api.rest_api import RestApi
from app.objects.c_ability import Ability
from app.objects.c_adversary import Adversary
from app.objects.c_agent import Agent
from app.objects.c_obfuscator import Obfuscator
from app.objects.c_objective import Objective
from app.objects.c_operation import Operation
from app.objects.c_planner import Planner
from app.objects.c_source import Source
from app.objects.secondclass.c_executor import Executor
from app.objects.secondclass.c_link import Link
from app.service.app_svc import AppService
from app.service.contact_svc import ContactService
from app.service.event_svc import EventService
from app.service.file_svc import FileSvc
from app.service.knowledge_svc import KnowledgeService
from app.service.planning_svc import PlanningService
from app.service.rest_svc import RestService
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld
from tests.wrong_kinds import KINDS

# One valid file for each kind of object that the old API saves, in the order in which they need each other.
FILES = dict(
    objectives=(Objective, dict(id='rt-objective', name='own', description='test', limits=dict(max_steps=3),
                                goals=[dict(target='a', value='b', count=1, operator='==')])),
    abilities=(Ability, dict(id='rt-ability', name='step', description='test', tactic='discovery',
                             technique=dict(attack_id='T1', name='test'),
                             platforms=dict(linux=dict(sh=dict(command='run', cleanup='clean', timeout=30))))),
    adversaries=(Adversary, dict(id='rt-adversary', name='profile', description='test', tags=['tag'], objective='rt-objective',
                                 atomic_ordering=['rt-ability'])),
    planners=(Planner, dict(id='rt-planner', name='planner', description='test', module='app.planners.atomic', params={},
                            stopping_conditions=[], ignore_enforcement_modules=[])),
    sources=(Source, dict(id='rt-source', name='facts', facts=[dict(trait='a', value='b')], rules=[dict(action='DENY', trait='a')],
                          relationships=[dict(source=dict(trait='a', value='b'), edge='has', target=dict(trait='c', value='d'))],
                          adjustments=dict(ability=dict(a=[dict(value='b', offset=1)])))),
)
ID_KEYS = dict(abilities='ability_id', adversaries='adversary_id', agents='paw')
CHANGES = dict(planners=('stopping_conditions', [dict(trait='c', value='d')]), agents=('sleep_max', 9))  # The others: a new name.
STARTS_WORK = {'operations'}  # Sending one starts a new operation.
SET_BY_THE_SERVER = {'created', 'unique'}  # Facts and relationships get these each time they are loaded.
WRONG_VALUES = ({'wrong': 1}, ['wrong'], None)


def _get_paths(value, path=()):
    """Get the path of every value inside an object, at any depth."""
    items = value.items() if isinstance(value, dict) else enumerate(value) if isinstance(value, list) else ()
    for key, inner in items:
        yield (*path, key)
        yield from _get_paths(inner, (*path, key))


def _replace(value, path, new):
    value = json.loads(json.dumps(value))
    parent = value
    for key in path[:-1]:
        parent = parent[key]
    parent[path[-1]] = new
    return value


def _leave_out(value, path):
    value = json.loads(json.dumps(value))
    del functools.reduce(lambda part, key: part[key], path[:-1], value)[path[-1]]
    return value


def make_link():
    """A command of the test operation for the test agent."""
    ability = Ability(ability_id='rt-ability', name='step', tactic='discovery', executors=[Executor(name='sh', platform='linux', command='run')])
    link = Link(id='rt-link', paw='rt-agent', command='cnVu', ability=ability, executor=next(ability.executors))
    link.access = BaseWorld.Access.RED
    return link


def get_valid_requests(method):
    """One valid request for each thing that a request can be about, with every field that the API reads."""
    link = make_link()
    operation = dict(name='new', group='', adversary_id='rt-adversary', planner='planner', source='facts', obfuscator='plain-text', jitter='2/8',
                     state='running', autonomous=1, auto_close=0, visibility=50, use_learning_parsers=0)
    return dict(
        PUT=dict({kind: content for kind, (_, content) in FILES.items()},
                 agents=dict(paw='rt-agent', sleep_max=9),
                 chain=dict(link_id=link.id, status=link.states['DISCARD'], command='cnVu'),
                 operations=operation,
                 schedule=dict(schedule=dict(hour=1, minute=1), operation=operation),
                 link=Link.load_schema.dump(link),
                 manual_command=dict(operation='rt-operation', agent=link.paw, executor='sh', command='run')),
        POST=dict(operation_report=dict(op_id='rt-operation', format='full-report', agent_output=True),
                  result=dict(link_id=link.id),
                  contact=dict(contact='HTTP'),
                  link=dict(op_id='rt-operation', paw=link.paw),
                  operation=dict(op_id='rt-operation', state='paused', autonomous=1, obfuscator='plain-text'),
                  task=dict(paw=link.paw, ability_id='rt-ability', obfuscator='plain-text'),
                  agent_configuration=dict(ability_id='rt-ability'),
                  exfil_files=dict(operation_id='rt-operation')),
        DELETE=dict(agents=dict(paw=link.paw), operations=dict(id='rt-operation'), abilities=dict(ability_id='rt-ability'),
                    adversaries=dict(adversary_id='rt-adversary')))[method]


METHODS = ('PUT', 'POST', 'DELETE')
FEWEST = dict(PUT=(11, 185), POST=(8, 40), DELETE=(4, 16))  # things that a request can be about, and requests, on the day this was written


def _covers(shown, sent):
    """Check that everything that was sent is shown again. The server may add fields."""
    if isinstance(sent, dict):
        return isinstance(shown, dict) and all(key in shown and _covers(shown[key], value) for key, value in sent.items()
                                               if key not in SET_BY_THE_SERVER)
    if isinstance(sent, list):
        return isinstance(shown, list) and len(shown) == len(sent) and all(map(_covers, shown, sent))
    return shown == sent


class LegacyApi:
    """The old API with its own data folder, without a server."""

    def __init__(self, data_svc):
        self.data_svc = data_svc
        self.api = RestApi.__new__(RestApi)
        self.api.log, self.api.rest_svc = data_svc.log, RestService()
        self.api.auth_svc = AsyncMock(get_permissions=AsyncMock(return_value=[BaseWorld.Access.RED]),
                                      get_requester=AsyncMock(return_value=('red', 'account')))
        self.api.app_svc = AppService(None)
        self.api.app_svc.save_state = AsyncMock()  # The state is none of the files that these tests look at.

    @staticmethod
    def get_actions(method):
        """What a request to the old API can be about, read from its code."""
        tree = ast.parse(textwrap.dedent(inspect.getsource(RestApi)))
        return [entry.arg for node in ast.walk(tree) if isinstance(node, ast.keyword) and node.arg == method for entry in node.value.keywords]

    async def add_work(self):
        """An operation with a command for the test agent, and what a new operation needs."""
        await self.data_svc.store(Obfuscator(name='plain-text', description='test', module='app.obfuscators.plain_text'))
        source, agent = self.data_svc.ram['sources'][0], self.data_svc.ram['agents'][0]
        operation = Operation(id='rt-operation', name='old', agents=[agent], adversary=self.data_svc.ram['adversaries'][0], source=source,
                              planner=self.data_svc.ram['planners'][0], access=BaseWorld.Access.RED)
        operation.set_start_details()
        operation.add_link(make_link())
        await self.data_svc.store(operation)

    def get_objects(self):
        return {kind: [obj.display for obj in objects] for kind, objects in self.data_svc.ram.items()}

    @property
    def saved_kinds(self):
        """The kinds of objects that a PUT to the old API takes."""
        return [kind for kind in self.data_svc.ram if kind in self.get_actions('PUT')]

    async def reset(self):
        for objects in self.data_svc.ram.values():
            objects.clear()
        for path in pathlib.Path('data').rglob('*.yml'):
            path.unlink()
        await self.data_svc.store(Objective(id='rt-default', name='default'))
        for kind, (_, content) in FILES.items():
            folder = pathlib.Path('data', kind, content['tactic'] if kind == 'abilities' else '')
            folder.mkdir(parents=True, exist_ok=True)
            (folder / (content['id'] + '.yml')).write_text(yaml.dump([content] if kind == 'abilities' else content))
        agent = Agent(paw='rt-agent', sleep_min=1, sleep_max=2, watchdog=0, executors=['sh'], platform='linux')
        agent.access = BaseWorld.Access.RED
        await self.data_svc.store(agent)
        assert await self.get_unreadable_files() == []

    async def get_unreadable_files(self):
        """Read all files again, like the next start of the server."""
        unreadable = []
        for kind, (object_class, _) in FILES.items():
            for path in pathlib.Path('data', kind).rglob('*.yml'):
                try:
                    if kind == 'abilities':
                        await self.data_svc.load_ability_file(str(path), BaseWorld.Access.RED)
                    else:
                        await self.data_svc.load_yaml_file(object_class, str(path), BaseWorld.Access.RED)
                except Exception:
                    unreadable.append(str(path))
        return unreadable

    async def send(self, method, kind, data):
        """Returns the status and the answer."""
        return await self.send_text(method, json.dumps(dict(data, index=kind)))

    async def send_text(self, method, text):
        try:
            response = await self.api.rest_core(SimpleNamespace(method=method, json=AsyncMock(side_effect=lambda: json.loads(text))))
        except web.HTTPException as e:
            response = e
        return response.status, json.loads(response.text) if response.content_type == 'application/json' else response.text

    async def show(self, kind):
        """Get the test object as the old API shows it, with the id under the name that a PUT takes."""
        key = ID_KEYS.get(kind, 'id')
        shown = next(obj for obj in (await self.send('POST', kind, {}))[1] if obj[key].startswith('rt-') and obj[key] != 'rt-default')
        return shown if kind == 'agents' else dict(shown, id=shown[key])

    async def get_state(self):
        """Everything that a refused request must leave alone: the files, and what the API answers for each kind."""
        files = {str(path): path.read_bytes() for path in sorted(pathlib.Path('data').rglob('*')) if path.is_file()}
        return files, {kind: await self.send('POST', kind, {}) for kind in FILES}


@pytest.fixture
async def legacy_api(data_svc, monkeypatch, tmp_path):
    before = dict(BaseWorld._app_configuration)
    for name, file_name in (('main', 'default'), ('agents', 'agents')):
        BaseWorld.apply_config(name, BaseWorld.strip_yml('conf/%s.yml' % file_name)[0])
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(BaseService, '_services', dict(BaseService._services))
    monkeypatch.setattr(Operation, 'run', AsyncMock())  # these tests are about the request, not about the work it starts
    for service in (FileSvc, KnowledgeService, PlanningService, ContactService):
        service()  # It registers itself, and reads the configuration when it is made.
    EventService().fire_event = AsyncMock()
    api = LegacyApi(data_svc)
    await api.reset()
    yield api
    for objects in data_svc.ram.values():
        objects.clear()
    BaseWorld._app_configuration.clear()
    BaseWorld._app_configuration.update(before)


class TestLegacyApiRoundTrip:

    # Known faults, older than these tests. A test fails once one of them is repaired, so that the entry goes away.
    CANNOT_SEND_BACK = {'abilities': 'It shows executors and reads platforms.',
                        'agents': 'It only takes the fields that can be changed, not the whole agent.',
                        'planners': 'It writes stopping conditions in a form that no file of a planner may have.'}
    WRITES_BEFORE_IT_CHECKS = {'abilities', 'planners'}
    ANSWERS_WITH_AN_ERROR = {'task'}  # The agent gets its commands, but the answer cannot be made: it holds objects.

    async def test_tables_match_the_app(self, legacy_api):
        assert set(legacy_api.saved_kinds) == set(FILES) | {'agents'} | STARTS_WORK
        for kind, (object_class, content) in FILES.items():
            shown = await legacy_api.show(kind)
            assert [value for value in shown.values() if value], kind
            fields = {name for name, field in object_class.schema.fields.items() if not field.dump_only}
            if kind not in ('abilities', 'planners'):  # These two are saved in another form than they are shown.
                missing = fields - set(content) - {ID_KEYS.get(kind), 'plugin'}
                assert not missing, 'Give these fields an example in FILES: %s' % missing

    async def test_what_is_shown_can_be_changed_and_sent_back(self, legacy_api):
        """Nothing that a client did not change may be lost, also after the next start of the server."""
        failed = set()
        for kind in set(legacy_api.saved_kinds) - STARTS_WORK:
            await legacy_api.reset()
            field, value = CHANGES.get(kind, ('name', 'new name'))
            shown = await legacy_api.show(kind)
            for changes in ({}, {field: value}):
                sent = {**shown, **changes}
                status, _ = await legacy_api.send('PUT', kind, sent)
                if status != 200 or await legacy_api.get_unreadable_files() or not _covers(await legacy_api.show(kind), sent):
                    failed.add(kind)
        assert failed == set(self.CANNOT_SEND_BACK)

    async def test_refused_request_changes_nothing(self, legacy_api):
        """Put a wrong value in every place of every object. If the request is refused, files and objects stay as they were, and
        whatever the answer is, every file can be read again and every object shown."""
        failed, places = {}, 0
        for kind, (_, content) in FILES.items():
            await legacy_api.reset()
            before = await legacy_api.get_state()
            body = content if kind == 'abilities' else await legacy_api.show(kind)  # An ability is not shown in the form it is sent in.
            for path in _get_paths(body):
                places += 1
                wrong_bodies = [_replace(body, path, wrong) for wrong in WRONG_VALUES]
                for data in (*wrong_bodies, dict(bulk=[dict(body, name='new name'), wrong_bodies[0]])):
                    status, _ = await legacy_api.send('PUT', kind, data)
                    after = await legacy_api.get_state()
                    if after != before:
                        broken = await legacy_api.get_unreadable_files()
                        broken += [other for other, (shown, _) in after[1].items() if shown != 200]
                        if status != 200 or broken:
                            failed.setdefault(kind, []).append((path, status, broken))
                        await legacy_api.reset()
                        before = await legacy_api.get_state()
        assert places >= 148, 'Fewer places than on the day this test was written.'
        assert set(failed) == self.WRITES_BEFORE_IT_CHECKS, {kind: found[:3] for kind, found in failed.items()}

    async def test_a_list_is_only_taken_as_a_list(self, legacy_api):
        """A text or a mapping in the place of a list never changes what is stored. Read as a list, it would be saved letter by
        letter or key by key. Parts that are only shown, like the details of a step, may be anything."""
        changed, places = set(), 0
        for kind, (_, content) in FILES.items():
            await legacy_api.reset()
            body = content if kind == 'abilities' else await legacy_api.show(kind)
            for path in _get_paths(body):
                if not isinstance(functools.reduce(lambda value, key: value[key], path, body), list):
                    continue
                places += 1
                for wrong in ('abc', {'abc': 1}, '', {}, 5):
                    if (path, wrong) == (('adjustments',), {}):
                        continue  # the form of a source file, without an entry
                    before = (await legacy_api.get_state())[1]
                    await legacy_api.send('PUT', kind, _replace(body, path, wrong))
                    if (await legacy_api.get_state())[1] != before:
                        changed.add((kind, path))
                        await legacy_api.reset()
        assert places >= 25, 'Fewer places than on the day this test was written.'
        assert changed == set()

    @pytest.mark.parametrize('steps', ['abc', {'abc': 1}, '', {}, 5, None])
    async def test_steps_that_are_no_list_are_refused(self, legacy_api, steps):
        body = dict(await legacy_api.show('adversaries'), atomic_ordering=steps)
        for data in (body, dict(body, id=''), dict(bulk=[dict(body, atomic_ordering=[], name='new name'), body])):
            before = await legacy_api.get_state()
            assert await legacy_api.send('PUT', 'adversaries', data) == (400, {'atomic_ordering': ['Not a valid list.']})
            assert await legacy_api.get_state() == before

    async def test_a_value_of_the_wrong_kind_is_refused_by_name(self, legacy_api):
        """Put each kind of value in every place of every object, and in the place of an object in a list. A refused request gets
        400 and the name of the field, and it changes nothing."""
        faults, places = {}, 0
        for kind, (_, content) in FILES.items():
            await legacy_api.reset()
            before = await legacy_api.get_state()
            body = content if kind == 'abilities' else await legacy_api.show(kind)  # An ability is not shown in the form it is sent in.
            requests = [(path, value, _replace(body, path, value)) for path in _get_paths(body) for value in KINDS.values()]
            requests += [(('bulk',), value, dict(bulk=[dict(body, name='new name'), value])) for name, value in KINDS.items() if name != 'object']
            places += len(requests)
            for path, value, data in requests:
                status, answer = await legacy_api.send('PUT', kind, data)
                after = await legacy_api.get_state()
                named = path[0] in ('id', 'bulk') or str(path[0]) in str(answer)  # The refusal of an id is a sentence without its name.
                if status >= 500 or status >= 400 and (after != before or not named):
                    faults.setdefault(kind, []).append('%s = %s: %s %s%s' % ('.'.join(map(str, path)), json.dumps(value), status, answer,
                                                                             '' if after == before else ', and it changed something'))
                if after != before:
                    await legacy_api.reset()
                    before = await legacy_api.get_state()
        assert places >= 919, 'Fewer than on the day this test was written.'
        assert set(faults) == self.WRITES_BEFORE_IT_CHECKS, '\n'.join(
            'PUT %s %s' % (kind, fault) for kind, found in faults.items() if kind not in self.WRITES_BEFORE_IT_CHECKS for fault in found)

    @pytest.mark.parametrize('method', METHODS)
    async def test_a_body_that_is_no_request_is_refused(self, legacy_api, method):
        """Any JSON that does not say what it is about, and a text that is no JSON."""
        before = await legacy_api.get_state()
        bodies = [*KINDS.values(), [], {}, *(dict(index=value) for kind, value in KINDS.items() if kind != 'text')]
        for text in ('', '{', *map(json.dumps, bodies)):
            status, answer = await legacy_api.send_text(method, text)
            assert status == 400 and answer, text
        assert await legacy_api.get_state() == before

    @pytest.mark.parametrize('method', METHODS)
    async def test_a_request_without_its_fields_is_refused(self, legacy_api, method):
        """Everything that a request can be about, with no field and with one that nobody knows. And a valid request without one of
        its fields, at any depth, for each of them. A refused request changes nothing."""
        actions, faults, places = legacy_api.get_actions(method), [], 0
        for action in actions:
            valid = get_valid_requests(method)[action]
            await legacy_api.reset()
            await legacy_api.add_work()
            status, answer = await legacy_api.send(method, action, valid)
            assert status == (400 if action in self.ANSWERS_WITH_AN_ERROR else 200), '%s %s needs another valid request: %s' % (method, action, answer)
            bodies = [_leave_out(valid, path) for path in _get_paths(valid) if isinstance(path[-1], str)]
            for data in ({}, dict(wrong='text'), dict(bulk=[5]), *bodies):
                places += 1
                await legacy_api.reset()
                await legacy_api.add_work()
                before = await legacy_api.get_state(), legacy_api.get_objects()
                status, answer = await legacy_api.send(method, action, data)
                changed = (await legacy_api.get_state(), legacy_api.get_objects()) != before
                if status >= 500 or status >= 400 and changed:
                    faults.append('%s %s %s: %s %s%s' % (method, action, data, status, answer, ', and it changed something' if changed else ''))
        assert len(actions) >= FEWEST[method][0] and places >= FEWEST[method][1], 'Fewer than on the day this test was written: %d, %d' % (len(actions), places)
        assert not faults, '\n'.join(faults)

    @pytest.mark.parametrize('kind', sorted(set(FILES) - {'planners'}))  # The old API takes one planner at a time.
    async def test_a_bulk_save_takes_only_a_list_of_objects(self, legacy_api, kind):
        body = dict(FILES[kind][1], name='new name')
        before = await legacy_api.get_state()
        for name, value in KINDS.items():
            if name not in ('null', 'list'):
                assert await legacy_api.send('PUT', kind, dict(bulk=value)) == (400, dict(bulk=['Not a valid list.']))
            if name != 'object':
                assert await legacy_api.send('PUT', kind, dict(bulk=[body, value])) == (400, dict(bulk={'1': ['Invalid input type.']}))
            assert await legacy_api.get_state() == before

    async def test_files_with_values_of_the_wrong_kind_do_not_stop_the_start(self, legacy_api, monkeypatch):
        """Read a folder with such files as the start of the server does. Every file beside them is still read."""
        monkeypatch.setitem(BaseWorld._app_configuration, 'payloads', {})
        written = 0
        for kind, (_, content) in FILES.items():
            folder = pathlib.Path('data', kind, 'discovery' if kind == 'abilities' else '')
            wrong = [value for name, value in KINDS.items() if name != 'object']
            wrong += [_replace(content, path, value) for path in _get_paths(content) for value in KINDS.values() if path != ('id',)]
            if kind == 'adversaries':  # the older name of the steps
                wrong += [dict(id=content['id'], name='old', phases=value) for v in KINDS.values() for value in (v, {1: v})]
            for value in wrong:
                written += 1
                if isinstance(value, dict):
                    value['id'] = 'wrong-%d' % written
                (folder / ('wrong-%d.yml' % written)).write_text(yaml.dump([value] if kind == 'abilities' else value))
            for name in ('a', 'z'):
                good = dict(content, id=name, name=name)
                (folder / (name + '.yml')).write_text(yaml.dump([good] if kind == 'abilities' else good))
        await legacy_api.data_svc.reload_data()
        assert written >= 355, 'Fewer than on the day this test was written.'
        for kind in FILES:
            names = [obj.name for obj in legacy_api.data_svc.ram[kind]]
            assert 'a' in names and 'z' in names, kind
