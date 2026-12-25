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
import collections
import copy
import functools
import inspect
import itertools
import json
import pathlib
import textwrap
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import marshmallow as ma
import pytest
import yaml
from aiohttp import web

from app.api.rest_api import RestApi
from app.api.v2 import make_app
from app.api.v2.handlers.base_object_api import BaseObjectApi
from app.api.v2.managers.base_api_manager import BaseApiManager
from app.objects.c_ability import Ability
from app.objects.c_adversary import Adversary
from app.objects.c_agent import Agent
from app.objects.c_obfuscator import Obfuscator
from app.objects.c_objective import Objective
from app.objects.c_operation import Operation
from app.objects.c_planner import Planner
from app.objects.c_source import Source
from app.objects.secondclass.c_executor import Executor
from app.objects.secondclass.c_fact import Fact
from app.objects.secondclass.c_link import Link
from app.service.app_svc import AppService
from app.service.contact_svc import ContactService
from app.service.event_svc import EventService
from app.service.file_svc import FileSvc
from app.service.knowledge_svc import KnowledgeService
from app.service.planning_svc import PlanningService
from app.service.rest_svc import RestService
from app.utility.base_object import BaseObject
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld
from tests.stopped_clock import half_a_day_later, stopped_clock
from tests.wrong_kinds import KINDS

# The ids and names of the test objects that others name.
OBJECTIVE, ABILITY, ADVERSARY, AGENT, LINK, OPERATION = 'rt-objective', 'rt-ability', 'rt-adversary', 'rt-agent', 'rt-link', 'rt-operation'
TASK = 'rt-task'  # an ability without requirements, which an agent can run at once
PLANNER, SOURCE, OBFUSCATOR, TACTIC = 'planner', 'facts', 'plain-text', 'discovery'


def make_fact(name):
    return dict(trait=name, value='value of ' + name, score=2, links=['link', 'other link'], relationships=['edge', 'other edge'], limit_count=3,
                collected_by=[name, 'other'], technique_id='T3')


def make_parsers(name):
    """Two parsers that show to which executor they belong."""
    return {'app.parsers.basic': [dict(source=name), dict(source=name, edge='has', target='b', custom_parser_vals=dict(a='1', b='2'))],
            'app.parsers.other': [dict(source=name)]}


def make_executor(name):
    """What a request sends for an executor: a new value for each field, which shows to which executor it belongs."""
    return dict(command='new ' + name, cleanup='new cleanup ' + name, timeout=100 + len(name), code='new code ' + name, language='new ' + name,
                build_target='new target ' + name, payloads=['new ' + name, 'other'], uploads=['new ' + name, 'other'],
                variations=[dict(description=variation, command='new %s %s' % (variation, name)) for variation in ('a', 'b')])


def show_executor(platform, name, sent, parsers):
    """An executor as the API shows it after a request has sent it. A field that was not sent has its default."""
    return {**Executor.schema.dump(Executor(name=name, platform=platform)), **sent,
            'cleanup': [sent['cleanup']] if 'cleanup' in sent else [], 'parsers': parsers}


# One valid file for each kind of object that the old API saves, in the order in which they need each other. What a save loses is only
# seen in a value that the example has: test_tables_match_the_app says what an example needs.
FILES = dict(
    objectives=(Objective, dict(id=OBJECTIVE, name='own', description='test', limits=dict(max_steps=3, max_minutes=60),
                                goals=[dict(target=target, value='b', count=2, operator='>=') for target in ('a', 'c')])),
    abilities=(Ability, dict(id=ABILITY, name='step', description='test', tactic=TACTIC, privilege='Elevated', repeatable=True, singleton=True,
                             delete_payload=False, buckets=['one', 'two'], additional_info=dict(a='1', b='2'),
                             technique=dict(attack_id='T1', name='test'),
                             requirements=[{'app.requirements.other': [dict(source='a')]},
                                           {'app.requirements.basic': [dict(source='c'), dict(source='a', edge='has', target='b')],
                                            'app.requirements.third': [dict(source='a')]}],
                             platforms=dict(
                                 linux=dict(sh=dict(command='run', parsers=make_parsers('linux sh')),
                                            bash=dict(command='run', parsers=make_parsers('linux bash'))),
                                 darwin=dict(sh=dict(command='run', cleanup='clean', timeout=30, code='code', language='go', build_target='target',
                                                     payloads=['a', 'b'], uploads=['a', 'b'], parsers=make_parsers('darwin sh'),
                                                     variations=[dict(description=name, command='run ' + name) for name in ('a', 'b')]))))),
    adversaries=(Adversary, dict(id=ADVERSARY, name='profile', description='test', tags=['tag', 'other tag'], objective=OBJECTIVE,
                                 atomic_ordering=[ABILITY, dict(ability_id=ABILITY, metadata=dict(
                                     step_id='second', group='a', executor_facts=dict(
                                         linux=[dict(trait=trait, value='b') for trait in ('a', 'c')], darwin=[dict(trait='a', value='b')])))])),
    planners=(Planner, dict(id='rt-planner', name=PLANNER, description='test', module='app.planners.atomic', params=dict(a='1', b='2'),
                            stopping_conditions=[dict(trait='a', value='b'), dict(trait='c', value='d')],
                            ignore_enforcement_modules=['one', 'two'], allow_repeatable_abilities=True,
                            supports_steps=True)),
    sources=(Source, dict(id='rt-source', name=SOURCE, facts=[dict(trait='a', value='b'), make_fact('c')],
                          rules=[dict(action='DENY', trait=trait, match='b') for trait in ('a', 'c')],
                          adjustments={ABILITY: dict(a=[dict(value='b', offset=offset) for offset in (1, 2)], c=[dict(value='d', offset=1)]),
                                       'other-ability': dict(a=[dict(value='b', offset=1)])},
                          relationships=[dict(source=dict(trait='a', value='b'), edge='has', target=dict(trait='c', value='d')),
                                         dict(source=make_fact('c'), edge='has', target=make_fact('a'), score=2, origin='rt-source')])),
)
# The fields for which the examples cannot have a value.
SET_WHEN_IT_IS_LOADED = 'The server sets it when it loads the file.'
NO_EXAMPLE = {
    'abilities.access': SET_WHEN_IT_IS_LOADED,
    **{kind + '.plugin': SET_WHEN_IT_IS_LOADED for kind in ('abilities', 'adversaries', 'planners', 'sources')},
    'abilities.executors.additional_info': 'Only a file of the v2 API has it. The executors of a request replace it.',
    **{'planners.stopping_conditions.' + name: 'A condition is only a trait and a value.'
       for name in ('source', 'origin_type', 'links', 'relationships', 'collected_by', 'technique_id')},
}
DEFAULT_OBJECTIVE = 'rt-default'
# Each test with this mark runs twice: the stored objects have files in the form that shipped files and this API use, and in the one
# that the v2 API writes.
BOTH_FORMS = pytest.mark.parametrize('legacy_api', ['older', 'v2'], indirect=True)
ID_KEYS = dict(abilities='ability_id', adversaries='adversary_id', agents='paw')
CHANGES = dict(planners=('stopping_conditions', [dict(trait='c', value='d')]), agents=('sleep_max', 9))  # The others: a new name.
STARTS_WORK = {'operations'}  # Sending one starts a new operation.
# Facts and relationships get the first two each time they are loaded. The third one says something about the abilities of a profile.
SET_BY_THE_SERVER = {'created', 'unique', 'has_repeatable_abilities'}
WITHOUT_ORDER = {'tags'}  # They are stored as a set.
WRONG_VALUES = ({'wrong': 1}, ['wrong'], None)
# Values that nobody knows, or that say more than they seem to: a number can also be too large, or the result of a command.
UNKNOWN_TEXT, UNKNOWN_NUMBERS = 'unknown text', (7777, float('inf'))
RESULTS = [status for status in Link.states.fget(None).values() if Link(status=status).is_finished()]


def _get_paths(value, path=()):
    """Get the path of every value inside an object, at any depth. Only the last entry of a list is looked into: they are alike, and
    code that stops after the first one is seen there."""
    items = value.items() if isinstance(value, dict) else enumerate(value) if isinstance(value, list) else ()
    for key, inner in items:
        yield (*path, key)
        if isinstance(value, dict) or key == len(value) - 1:
            yield from _get_paths(inner, (*path, key))


def _get_missing_examples(schema, shown, place):
    """The fields, at any depth of an object, that have no value. If a save lost one of them, nobody would see it. Of the objects in
    a list, one with such a value is enough."""
    missing = set()
    for name, field in schema.load_fields.items():
        inner = field.inner if isinstance(field, ma.fields.List) else field
        value, where = shown.get(field.data_key or name), '%s.%s' % (place, name)
        if value in (None, '', [], {}):
            missing.add(where)
        elif isinstance(inner, ma.fields.Nested):
            missing |= set.intersection(*(_get_missing_examples(inner.schema, part, where) for part in (value if inner is not field else [value])))
    return missing


def _get_sizes(value, place):
    """How many entries each list and mapping inside the content of a file has, at any depth. Code that only takes the first one of
    several is not seen with one. Of a list the last entry is looked into, as _get_paths() does. Of those under the keys of one mapping
    the longest counts. A dictionary is a mapping if it holds nothing but lists and dictionaries, like the platforms of an ability."""
    sizes = {}
    if isinstance(value, (list, dict)):
        sizes[place] = len(value)
        inner = value if isinstance(value, dict) else dict(enumerate(value[-1:]))
        alike = isinstance(value, list) or all(isinstance(part, (list, dict)) for part in inner.values())
        for key, part in inner.items():
            for where, size in _get_sizes(part, '%s.%s' % (place, '*' if alike else key)).items():
                sizes[where] = max(size, sizes.get(where, 0))
    return sizes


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
    ability = Ability(ability_id=TASK, name='task', tactic=TACTIC, executors=[Executor(name='sh', platform='linux', command='run')])
    link = Link(id=LINK, paw=AGENT, command='cnVu', ability=ability, executor=next(ability.executors))
    link.access = ability.access = BaseWorld.Access.RED
    return link


def get_valid_requests(method):
    """One valid request for each thing that a request can be about, with every field that the API reads."""
    link = make_link()
    operation = dict(name='new', group='', adversary_id=ADVERSARY, planner=PLANNER, source=SOURCE, obfuscator=OBFUSCATOR, jitter='2/8',
                     state='running', autonomous=1, auto_close=0, visibility=50, use_learning_parsers=0)
    return dict(
        PUT=dict({kind: content for kind, (_, content) in FILES.items()},
                 agents=dict(paw=AGENT, sleep_max=9),
                 chain=dict(link_id=link.id, status=link.states['DISCARD'], command='cnVu'),
                 operations=operation,
                 schedule=dict(schedule=dict(hour=1, minute=1), operation=operation),
                 link=Link.load_schema.dump(link),
                 manual_command=dict(operation=OPERATION, agent=link.paw, executor='sh', command='run')),
        POST=dict(operation_report=dict(op_id=OPERATION, format='full-report', agent_output=True),
                  result=dict(link_id=link.id),
                  contact=dict(contact='HTTP'),
                  link=dict(op_id=OPERATION, paw=link.paw),
                  operation=dict(op_id=OPERATION, state='paused', autonomous=1, obfuscator=OBFUSCATOR),
                  task=dict(paw=link.paw, ability_id=TASK, obfuscator=OBFUSCATOR, facts=[Fact.schema.dump(Fact(trait='a', value='b'))]),
                  agent_configuration=dict(ability_id=ABILITY),
                  exfil_files=dict(operation_id=OPERATION)),
        DELETE=dict(agents=dict(paw=link.paw), operations=dict(id=OPERATION), abilities=dict(ability_id=ABILITY),
                    adversaries=dict(adversary_id=ADVERSARY)))[method]


METHODS = ('PUT', 'POST', 'DELETE')
FEWEST = dict(PUT=(11, 292), POST=(8, 40), DELETE=(4, 16))  # things that a request can be about, and requests, on the day this was written
FEWEST_VALUES = dict(PUT=171, POST=31, DELETE=4)  # places for a value in the valid requests, on the day this was written
FEWEST_NUMBERS = dict(PUT=110, POST=15, DELETE=0)  # numbers that were put in them that day


def _covers(shown, sent):
    """Check that everything that was sent is shown again. The server may add fields."""
    if isinstance(sent, dict):
        return isinstance(shown, dict) and all(
            key in shown and _covers(*(sorted(part[key]) if key in WITHOUT_ORDER else part[key] for part in (shown, sent)))
            for key in sent if key not in SET_BY_THE_SERVER)
    if isinstance(sent, list):
        return isinstance(shown, list) and len(shown) == len(sent) and all(map(_covers, shown, sent))
    return shown == sent


class LegacyApi:
    """The old API with its own data folder, without a server."""

    def __init__(self, data_svc, form):
        self.data_svc, self.form = data_svc, form
        self.files, self.objects = {}, {}  # what the first reset() has made: {the path of a file: its content}, and what is stored
        self.loaded = {}  # what load_alone() has read: {(the path of a file, its content, the names of the objects beside it): its object}
        self.older_in_memory = set()  # the kinds of which get_lost_objects() found an object with older values than its file
        self.api = RestApi.__new__(RestApi)
        self.api.log, self.api.rest_svc = data_svc.log, RestService()
        self.api.auth_svc = AsyncMock(get_permissions=AsyncMock(return_value=[BaseWorld.Access.RED]),
                                      get_requester=AsyncMock(return_value=('red', 'account')))
        self.api.app_svc = AppService(None)
        self.api.app_svc.save_state = AsyncMock()  # The state is none of the files that these tests look at.
        routes = make_app(collections.defaultdict(MagicMock, BaseService.get_services())).router.routes()
        handlers = [getattr(route.handler, '__self__', None) for route in routes]
        self.v2_handlers = {handler.ram_key: handler for handler in handlers if isinstance(handler, BaseObjectApi)}

    @staticmethod
    def get_actions(method):
        """What a request to the old API can be about, read from its code."""
        tree = ast.parse(textwrap.dedent(inspect.getsource(RestApi)))
        return [entry.arg for node in ast.walk(tree) if isinstance(node, ast.keyword) and node.arg == method for entry in node.value.keywords]

    async def add_work(self):
        """An operation with a command for the test agent, and what a new operation needs."""
        await self.data_svc.store(Obfuscator(name=OBFUSCATOR, description='test', module='app.obfuscators.plain_text'))
        source, agent = self.data_svc.ram['sources'][0], self.data_svc.ram['agents'][0]
        operation = Operation(id=OPERATION, name='old', agents=[agent], adversary=self.data_svc.ram['adversaries'][0], source=source,
                              planner=self.data_svc.ram['planners'][0], access=BaseWorld.Access.RED)
        operation.set_start_details()
        link = make_link()
        operation.add_link(link)
        await self.data_svc.store(link.ability)
        await self.data_svc.store(operation)

    def get_objects(self):
        with stopped_clock():
            return {kind: [obj.display for obj in objects] for kind, objects in self.data_svc.ram.items()}

    def get_wrong_states(self):
        """The objects of any kind, also inside others, whose state is none of those that they can have, and the commands with a result
        but without its time: an operation goes on waiting for these."""
        objects, seen, found = [*itertools.chain(*self.data_svc.ram.values())], set(), []
        while objects:
            obj = objects.pop()
            if id(obj) not in seen:
                seen.add(id(obj))
                for value in vars(obj).values():
                    objects += [inner for inner in (value if isinstance(value, (list, set)) else [value]) if isinstance(inner, BaseObject)]
                state = getattr(obj, 'status', getattr(obj, 'state', None))
                if hasattr(obj, 'states') and state not in obj.states.values():
                    found.append('%s has the state %r' % (type(obj).__name__, state))
                elif isinstance(obj, Link) and obj.is_finished() and not (obj.finish or obj.can_ignore()):
                    found.append('Link has the result %r without a time' % state)
        return found

    @property
    def saved_kinds(self):
        """The kinds of objects that a PUT to the old API takes."""
        return [kind for kind in self.data_svc.ram if kind in self.get_actions('PUT')]

    async def reset(self):
        for path in {*pathlib.Path('data').rglob('*.yml'), *self.files}:
            if path not in self.files:
                path.unlink()
            elif not path.exists() or path.read_text() != self.files[path]:
                path.write_text(self.files[path])
        if not self.objects:
            await self.data_svc.store(Objective(id=DEFAULT_OBJECTIVE, name='default'))
            self.files = {path: path.read_text() for path in [await self.add_file(kind, content) for kind, (_, content) in FILES.items()]}
            assert await self.get_lost_objects() == [] and not self.older_in_memory
            await self.data_svc._verify_adversary_profiles()  # like the start of the server
            agent = Agent(paw=AGENT, sleep_min=1, sleep_max=2, watchdog=0, executors=['sh'], platform='linux')
            agent.access = BaseWorld.Access.RED
            await self.data_svc.store(agent)
            self.objects = copy.deepcopy(self.data_svc.ram)
        for kind, objects in copy.deepcopy(self.objects).items():
            self.data_svc.ram[kind][:] = objects

    async def add_file(self, kind, content, **v2_values):
        """Store an object and its file, in the form that these tests are about. The v2 API can write other values than the ones that
        it has read."""
        path = pathlib.Path('data', kind, content['tactic'] if kind == 'abilities' else '', content['id'] + '.yml')
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(yaml.dump([content] if kind == 'abilities' else content, sort_keys=False))
        await self._load_file(self.data_svc, kind, path)
        if self.form == 'v2':
            handler = self.v2_handlers[kind]
            await handler._api_manager.find_and_update_on_disk_object(v2_values, {handler.id_property: content['id']}, kind, handler.id_property,
                                                                      handler.obj_class)
        return path

    @staticmethod
    async def _load_file(data_svc, kind, path):
        """Load a file as the start of the server does. The loader of the abilities only logs what is wrong."""
        if kind == 'abilities':
            await data_svc.load_ability_file(str(path), BaseWorld.Access.RED)
        else:
            await data_svc.load_yaml_file(FILES[kind][0], str(path), BaseWorld.Access.RED)

    async def load_alone(self, kind, path, beside=()):
        """Get the object in a file, like at the next start of the server, or None. Nothing is stored. The objects beside it only
        matter for its name: a second ability with the same one gets a number."""
        case = path, path.read_text(), *(obj.name for obj in beside)
        if case not in self.loaded:
            reader = copy.copy(self.data_svc)
            reader.ram = {**{name: [] for name in self.data_svc.ram}, kind: [*beside]}
            try:
                await self._load_file(reader, kind, path)
            except Exception:
                self.data_svc.log.exception(path)
            self.loaded[case] = next(iter(reader.ram[kind][len(beside):]), None)
        return self.loaded[case]

    async def get_lost_objects(self):
        """The test objects without a file, and the files whose object is not in memory or cannot be read again, like at the next
        start of the server. Reading them changes nothing in memory."""
        paths = {(kind, path.stem): path for kind in FILES for path in pathlib.Path('data', kind).rglob('*.yml')}
        lost = ['%s %s: no file' % (kind, content['id']) for kind, (_, content) in FILES.items() if (kind, content['id']) not in paths]
        for (kind, object_id), path in paths.items():
            id_property = self.v2_handlers[kind].id_property
            stored = [obj for obj in self.data_svc.ram[kind] if getattr(obj, id_property) == object_id]
            loaded = await self.load_alone(kind, path, [obj for obj in self.data_svc.ram[kind] if obj not in stored])
            if len(stored) != 1 or getattr(loaded, id_property, None) != object_id:
                lost.append('%s: %d in memory, %s in the file' % (path, len(stored), loaded and getattr(loaded, id_property)))
            elif not _covers(loaded.display, stored[0].display):
                self.older_in_memory.add(kind)
        return lost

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
        """Get the test object as the old API shows it, with the id under the name that a PUT takes. None if there is none."""
        key, object_id = ID_KEYS.get(kind, 'id'), AGENT if kind == 'agents' else FILES[kind][1]['id']
        shown = next((obj for obj in (await self.send('POST', kind, {}))[1] if obj[key] == object_id), None)
        if shown is None:
            return None
        return shown if kind == 'agents' else dict(shown, id=shown[key])

    def dump(self, kind):
        """Get everything that a file of the test object can have, also what the API does not show."""
        object_class = FILES[kind][0]
        schema = object_class.load_schema or object_class.schema
        return next(data for data in map(schema.dump, self.data_svc.ram[kind]) if data['name'] != 'default')

    async def get_state(self):
        """Everything that a refused request must leave alone: the files, and what the API answers for each kind."""
        files = {str(path): path.read_bytes() for path in sorted(pathlib.Path('data').rglob('*')) if path.is_file()}
        return files, {kind: await self.send('POST', kind, {}) for kind in FILES}


@pytest.fixture
async def legacy_api(data_svc, monkeypatch, tmp_path, request):
    before = dict(BaseWorld._app_configuration)
    for name, file_name in (('main', 'default'), ('agents', 'agents')):
        BaseWorld.apply_config(name, BaseWorld.strip_yml('conf/%s.yml' % file_name)[0])
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(BaseService, '_services', dict(BaseService._services))
    monkeypatch.setattr(Operation, 'run', AsyncMock())  # these tests are about the request, not about the work it starts
    for service in (FileSvc, KnowledgeService, PlanningService, ContactService):
        service()  # It registers itself, and reads the configuration when it is made.
    EventService().fire_event = AsyncMock()
    api = LegacyApi(data_svc, getattr(request, 'param', 'older'))
    await api.reset()
    yield api
    for objects in data_svc.ram.values():
        objects.clear()
    BaseWorld._app_configuration.clear()
    BaseWorld._app_configuration.update(before)


class TestLegacyApiRoundTrip:

    # Known faults, older than these tests. A test fails once one of them is repaired, so that the entry goes away.
    CANNOT_SEND_BACK = {'abilities': 'It shows executors and reads platforms.',
                        'agents': 'It only takes the fields that can be changed, not the whole agent.'}
    WRITES_BEFORE_IT_CHECKS = set()
    SHOWS_OLDER_VALUES = set()
    # A text or a mapping in the place of these lists of an ability is saved.
    TAKEN_AS_A_LIST = {('abilities', name) for name in ('buckets', 'payloads', 'uploads', 'variations')}

    async def test_tables_match_the_app(self, legacy_api):
        """The examples show each loss: every field at any depth has a value, every list and mapping has two entries, and each of these
        values is another one than the server sets without it."""
        assert set(legacy_api.saved_kinds) == set(FILES) | {'agents'} | STARTS_WORK
        missing, short, same, values, path = set(), [], [], 0, pathlib.Path('alone.yml')

        async def load(kind, content):
            path.write_text(yaml.dump([content] if kind == 'abilities' else content))
            loaded = await legacy_api.load_alone(kind, path)
            return loaded and schema.dump(loaded)

        for kind, (object_class, content) in FILES.items():
            schema = object_class.load_schema or object_class.schema
            example = await load(kind, content)
            missing |= _get_missing_examples(schema, example, kind)
            short += [place for place, size in _get_sizes(content, kind).items() if size < 2]
            for place in _get_paths(content):
                values += 1
                if _covers(await load(kind, _leave_out(content, place)), example):
                    same.append('.'.join(map(str, (kind, *place))))
        assert missing == set(NO_EXAMPLE), 'Give each field an example in FILES, or a reason in NO_EXAMPLE.'
        assert not short, 'Give each of these two entries in FILES: %s' % short
        assert not same, 'Give these another value, the server sets the same one if they are lost: %s' % same
        assert values >= 220, 'Fewer than on the day this test was written: %d' % values

    @BOTH_FORMS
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
                if status != 200 or await legacy_api.get_lost_objects() or not _covers(await legacy_api.show(kind), sent):
                    failed.add(kind)
        assert failed == set(self.CANNOT_SEND_BACK)
        assert not legacy_api.older_in_memory

    @staticmethod
    def _get_longer_lists(entries):
        """Give a list one more entry: one that it has with another text, in one of its fields if it is an object, or else the same.
        It is put behind the others and before them, because some lists, like the tags, are shown in an order of their own."""
        others = []
        for entry in reversed(entries):  # not only the last one: a step with an id of its own cannot be there twice
            texts = [key for key, value in entry.items() if isinstance(value, str)] if isinstance(entry, dict) else []
            others += [dict(entry, **{key: entry[key] + '2'}) for key in texts] + ([entry + '2'] if isinstance(entry, str) else []) + [entry]
        return [longer for other in others for longer in ([*entries, other], [other, *entries])]

    async def test_every_entry_of_a_list_is_kept(self, legacy_api):
        """In every list of a file. The server has the longer list at once, and after its next start."""
        lost, places = set(), 0
        for kind in set(FILES) - set(self.CANNOT_SEND_BACK):
            await legacy_api.reset()
            shown = await legacy_api.show(kind)
            for path in _get_paths(FILES[kind][1]):
                if path[0] not in shown or len(path) > 1 and type(shown[path[0]]) is not type(FILES[kind][1][path[0]]):
                    continue  # not shown, or shown in another form than in the file: then only the whole list is changed
                try:
                    entries = functools.reduce(lambda value, key: value[key], path, shown)
                except LookupError:
                    continue  # the values of a step are shown at another place than in the file
                if not isinstance(entries, list) or not entries:
                    continue
                places += 1
                for longer in self._get_longer_lists(entries):
                    sent = _replace(shown, path, longer)
                    kept = (await legacy_api.send('PUT', kind, sent))[0] == 200 and _covers(await legacy_api.show(kind), sent)
                    legacy_api.older_in_memory.clear()
                    kept = kept and not await legacy_api.get_lost_objects() and not legacy_api.older_in_memory
                    await legacy_api.reset()
                    if kept:
                        break
                else:
                    lost.add((kind, path))
        assert lost == set()
        assert places >= 7, 'Fewer places than on the day this test was written.'

    async def test_object_whose_file_is_gone_can_be_changed(self, legacy_api):
        """Its new file has everything that the object had, and it is where the v2 API looks for it."""
        manager = BaseApiManager(legacy_api.data_svc, legacy_api.data_svc.get_service('file_svc'))
        for kind in set(FILES) - set(self.CANNOT_SEND_BACK):
            await legacy_api.reset()
            field, value = CHANGES.get(kind, ('name', 'new name'))
            sent = {**await legacy_api.show(kind), field: value}
            path = pathlib.Path(await manager._get_existing_object_file_path(sent['id'], kind))
            expected = {**legacy_api.dump(kind), field: value}
            path.unlink()
            assert (await legacy_api.send('PUT', kind, sent))[0] == 200, kind
            assert str(path) == await manager._get_existing_object_file_path(sent['id'], kind) and path.exists()
            assert _covers(await legacy_api.show(kind), sent), kind
            assert await legacy_api.get_lost_objects() == [] and not legacy_api.older_in_memory, kind
            assert _covers(legacy_api.dump(kind), expected), kind

    @BOTH_FORMS
    async def test_refused_request_changes_nothing(self, legacy_api):
        """Put a wrong value in every place of every object. If the request is refused, files and objects stay as they were, and
        whatever the answer is, every object is still there, also in its file, and shown."""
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
                        broken = await legacy_api.get_lost_objects()
                        broken += [other for other, (shown, _) in after[1].items() if shown != 200]
                        if status != 200 or broken:
                            failed.setdefault(kind, []).append((path, status, broken))
                        await legacy_api.reset()
                        before = await legacy_api.get_state()
        assert places >= 302, 'Fewer places than on the day this test was written.'
        assert set(failed) == self.WRITES_BEFORE_IT_CHECKS, {kind: found[:3] for kind, found in failed.items()}
        assert legacy_api.older_in_memory == self.SHOWS_OLDER_VALUES

    async def test_file_with_a_wrong_field_is_not_saved_again(self, legacy_api):
        """A planner is the only object of which one field is changed in the file it has. If another field there cannot be read,
        the request is refused, and the file and the object stay as they were."""
        refused = set()
        for field in FILES['planners'][1]:
            await legacy_api.reset()
            path = pathlib.Path('data/planners/rt-planner.yml')
            path.write_text(yaml.dump(dict(FILES['planners'][1], **{field: [dict(wrong=1)]})))
            before = await legacy_api.get_state()
            status, _ = await legacy_api.send('PUT', 'planners', dict(name='planner', stopping_conditions=[dict(trait='c', value='d')]))
            if status == 200:
                assert await legacy_api.get_lost_objects() == [], field
            else:
                assert await legacy_api.get_state() == before, field
                refused.add(field)
        assert refused == set(FILES['planners'][1]) - {'stopping_conditions'}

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
                        changed.add((kind, path[-1]))
                        await legacy_api.reset()
        assert places >= 42, 'Fewer places than on the day this test was written.'
        assert changed == self.TAKEN_AS_A_LIST

    @pytest.mark.parametrize('steps', ['abc', {'abc': 1}, '', {}, 5, None])
    async def test_steps_that_are_no_list_are_refused(self, legacy_api, steps):
        body = dict(await legacy_api.show('adversaries'), atomic_ordering=steps)
        for data in (body, dict(body, id=''), dict(bulk=[dict(body, atomic_ordering=[], name='new name'), body])):
            before = await legacy_api.get_state()
            assert await legacy_api.send('PUT', 'adversaries', data) == (400, {'atomic_ordering': ['Not a valid list.']})
            assert await legacy_api.get_state() == before

    @BOTH_FORMS
    async def test_a_value_of_the_wrong_kind_is_refused_by_name(self, legacy_api):
        """Put each kind of value in every place of every object, and in the place of an object in a list. A refused request gets
        400 and the name of the field, and it changes nothing. After an accepted one every object is still there."""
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
                    lost = await legacy_api.get_lost_objects()
                    if lost:
                        faults.setdefault(kind, []).append('%s = %s: %s, and lost: %s' % ('.'.join(map(str, path)), json.dumps(value), status, lost))
                    await legacy_api.reset()
                    before = await legacy_api.get_state()
        assert places >= 1837, 'Fewer than on the day this test was written.'
        assert set(faults) == self.WRITES_BEFORE_IT_CHECKS, '\n'.join(
            'PUT %s %s' % (kind, fault) for kind, found in faults.items() if kind not in self.WRITES_BEFORE_IT_CHECKS for fault in found)
        assert legacy_api.older_in_memory == self.SHOWS_OLDER_VALUES

    @BOTH_FORMS
    async def test_a_saved_ability_has_what_was_sent_and_keeps_the_rest(self, legacy_api):
        """Save it with none, each and all of the fields that a request need not have, and with the technique in each of its forms."""
        kind, (_, content) = 'abilities', FILES['abilities']
        before = await legacy_api.show(kind)

        def replace_executors(make):
            """What is sent, and what is shown for it."""
            sent = {platform: {name: make('%s %s' % (platform, name)) for name in executors} for platform, executors in content['platforms'].items()}
            return dict(platforms=sent), dict(executors=[
                show_executor(shown['platform'], shown['name'], sent[shown['platform']][shown['name']], shown['parsers']) for shown in before['executors']])

        names = dict(technique_id='T2', technique_name='other')
        # each choice: what is sent, and what is shown for it
        techniques = [({}, {}), (dict(technique=dict(attack_id='T2', name='other')), names), (names, names)]
        techniques += [({name: value}, {name: value}) for name, value in names.items()]
        others = [({name: value}, {name: value}) for name, value in dict(
            name='new name', description='new', privilege='User', repeatable=False, singleton=False, delete_payload=True, buckets=['new'],
            additional_info=dict(new='1')).items()]
        others += [(dict(requirements=[dict(new=[dict(source='a')])]), dict(requirements=[dict(module='new', relationship_match=[dict(source='a')])]))]
        others += [replace_executors(make_executor)]
        nothing, everything = ({}, {}), tuple({name: value for choice in others for name, value in choice[part].items()} for part in (0, 1))
        platforms, executors = replace_executors(lambda name: dict(command='new ' + name))
        needed = dict(id=content['id'], tactic=content['tactic'], **platforms)
        assert {*needed, 'technique', *everything[0]} == set(content), 'Give each field a new value.'
        stored = {name: value for part in content['platforms'].values() for executor in part.values() for name, value in executor.items()}
        assert {name for name, value in make_executor('').items() if value != stored[name]} == {*stored} - {'parsers'}, 'Give each field a new value.'
        faults, saves = [], 0
        for technique, other in itertools.product(techniques, (nothing, *others, everything)):
            sent, expected = ({**technique[part], **other[part]} for part in (0, 1))
            body = {**needed, **sent}
            in_bulk = dict(bulk=[body, dict(body, id='rt-other', name='other ability')])
            for data in (body, in_bulk) if other in (nothing, everything) else (body,):
                saves += 1
                await legacy_api.reset()
                status, answer = await legacy_api.send('PUT', kind, data)
                shown, lost = await legacy_api.show(kind) or {}, await legacy_api.get_lost_objects()
                wanted = {**before, **executors, **expected}
                if status != 200 or shown != wanted or lost or legacy_api.older_in_memory:
                    wrong = {name: shown.get(name) for name, value in wanted.items() if shown.get(name) != value}
                    faults.append('%s: %s %s, wrong: %s, lost: %s' % (sent, status, '' if shown else answer, wrong, lost))
        assert saves >= 70, 'Fewer than on the day this test was written: %d' % saves
        assert not faults, '%d of %d\n%s' % (len(faults), saves, '\n'.join(faults))

    @BOTH_FORMS
    async def test_an_executor_keeps_its_parsers_however_the_keys_are_joined(self, legacy_api):
        """One entry of an ability can name several platforms or executors. Write the same four executors in each way, in the file and
        in the request: with the platforms joined, with the executors joined, and with the platforms in capital letters. Each executor
        has what was sent for it, and the parsers of the file."""
        def write(way, make):
            join_platforms, join_executors, change_case = way
            platforms, executors = [change_case('linux'), change_case('darwin')], ['sh', 'bash']
            return {platform: {executor: make(platform + ' ' + executor) for executor in ([','.join(executors)] if join_executors else executors)}
                    for platform in ([','.join(platforms)] if join_platforms else platforms)}

        def split(platform, executor):
            return itertools.product(platform.lower().split(','), executor.split(','))

        async def get_executors():
            return (await legacy_api.show('abilities'))['executors']

        (_, content), faults = FILES['abilities'], []
        ways = list(itertools.product((False, True), (False, True), (str, str.upper)))
        for stored, sent in itertools.product(ways, ways):
            await legacy_api.reset()
            platforms = write(stored, lambda name: dict(command='run', parsers=make_parsers(name)))
            v2_executors = [dict(platform=platform, name=name, command='run', parsers=[
                dict(module=module, parserconfigs=settings) for module, settings in executor['parsers'].items()])
                for platform, executors in platforms.items() for name, executor in executors.items()]
            path = await legacy_api.add_file('abilities', dict(content, platforms=platforms), executors=v2_executors)
            before = await get_executors()
            assert len(before) == (len(v2_executors) if legacy_api.form == 'v2' else 4)  # Only the v2 API leaves joined names as they are.
            parsers = {names: executor['parsers'] for executor in before for names in split(executor['platform'], executor['name'])}
            assert len(parsers) == 4 and all(len(own) == 2 for own in parsers.values())
            platforms = {**write(sent, make_executor), 'windows': dict(sh=make_executor('windows sh'))}
            status, answer = await legacy_api.send('PUT', 'abilities', dict(id=content['id'], tactic=content['tactic'], platforms=platforms))
            shown = {(executor['platform'], executor['name']): executor for executor in await get_executors()}
            wanted = {names: show_executor(*names, executor, parsers.get(names, [])) for platform, executors in platforms.items()
                      for name, executor in executors.items() for names in split(platform, name)}
            if status != 200 or shown != wanted or await legacy_api.get_lost_objects() or '&id' in path.read_text():  # &id: parts that share a value
                faults.append('%s after %s: %s %s' % (sent, stored, status, answer))
        assert not faults, '%d of %d\n%s' % (len(faults), len(ways) ** 2, '\n'.join(faults))

    @BOTH_FORMS
    async def test_a_value_under_both_of_its_names_is_refused(self, legacy_api):
        """Each of these alone could be loaded."""
        (_, body), before = FILES['abilities'], await legacy_api.get_state()
        for name, value in dict(executors=[], technique_id='T1', technique_name='test').items():
            for data in (dict(body, **{name: value}), dict(bulk=[dict(body, name='new name'), dict(body, **{name: value})])):
                status, answer = await legacy_api.send('PUT', 'abilities', data)
                assert (status, list(answer)) == (400, [name])
                assert await legacy_api.get_state() == before

    @pytest.mark.parametrize('part, wrong', [('requirements', KINDS['list']),
                                             ('platforms', dict(linux=dict(sh=dict(command='run', parsers=dict(basic=[dict(edge='has')])))))])
    async def test_what_is_kept_from_a_file_is_checked_too(self, legacy_api, part, wrong):
        """A file that cannot be read stays as it is until a request replaces the part that is wrong: the requirements, or an executor
        with a parser that has no source."""
        content = dict(FILES['abilities'][1], platforms=dict(linux=dict(sh=dict(command='run'))))
        next(pathlib.Path('data', 'abilities').rglob('*.yml')).write_text(yaml.dump([{**content, part: wrong}]))
        before = await legacy_api.get_state()
        status, answer = await legacy_api.send('PUT', 'abilities', _leave_out(content, ('requirements',)))
        assert (status, list(answer)) == (400, [part])
        assert await legacy_api.get_state() == before
        assert (await legacy_api.send('PUT', 'abilities', dict(content, platforms=dict(linux=dict(bash=dict(command='run'))))))[0] == 200
        assert await legacy_api.get_lost_objects() == []

    async def test_a_file_with_names_that_are_no_text_can_be_saved_again(self, legacy_api):
        """A request that replaces the executors of a file is saved, whatever the names of the platforms and executors in the file are."""
        (_, body), executor = FILES['abilities'], dict(command='run', parsers=[dict(module='app.parsers.basic', parserconfigs=[dict(source='a')])])
        rest, path = _leave_out(body, ('platforms',)), next(pathlib.Path('data', 'abilities').rglob('*.yml'))
        for wrong in (value for kind, value in KINDS.items() if kind != 'text'):
            files = [dict(rest, executors=[dict(executor, platform=platform, name=name)]) for platform, name in ((wrong, 'sh'), ('linux', wrong))]
            if not isinstance(wrong, (list, dict)):  # They cannot be keys.
                files += [dict(rest, platforms=platforms) for platforms in ({wrong: dict(sh=dict(command='run'))}, dict(linux={wrong: dict(command='run')}))]
            for content in files:
                path.write_text(yaml.dump([content]))
                assert (await legacy_api.send('PUT', 'abilities', copy.deepcopy(body)))[0] == 200, content
                assert await legacy_api.get_lost_objects() == [], content

    async def test_a_flag_of_an_ability_is_true_or_false(self, legacy_api):
        """Any other value is refused by the name of the flag. One in the file is no reason to refuse a request without this flag."""
        (_, body) = FILES['abilities']
        flags = [name for name, field in Ability.schema.fields.items() if isinstance(field, ma.fields.Boolean)]
        path = next(pathlib.Path('data', 'abilities').rglob('*.yml'))
        assert len(flags) >= 3, 'Fewer than on the day this test was written.'
        for flag in flags:
            for wrong in ('maybe', '', [], 5):
                before = await legacy_api.get_state()
                assert await legacy_api.send('PUT', 'abilities', {**body, flag: wrong}) == (400, {flag: ['Not a valid boolean.']})
                assert await legacy_api.get_state() == before
                path.write_text(yaml.dump([{**body, flag: wrong}]))
                assert (await legacy_api.send('PUT', 'abilities', _leave_out({**body, flag: None}, (flag,))))[0] == 200
                assert flag not in yaml.safe_load(path.read_text())[0]
                await legacy_api.reset()
            for text, value in (('false', False), ('true', True)):
                status, answer = await legacy_api.send('PUT', 'abilities', {**body, flag: text})
                assert (status, answer[0][flag]) == (200, value)
            await legacy_api.reset()

    @BOTH_FORMS
    async def test_an_ability_can_be_twice_in_a_bulk_save(self, legacy_api):
        """The second one changes what the first one saved, whether the ability is new or not."""
        (_, body) = FILES['abilities']
        for object_id in (ABILITY, 'rt-new'):
            first = dict(body, id=object_id, name='new name of ' + object_id)
            second = {name: first[name] for name in ('id', 'tactic', 'platforms')}
            status, answer = await legacy_api.send('PUT', 'abilities', dict(bulk=[first, dict(second, description='new')]))
            assert (status, answer[1]['name'], answer[1]['description']) == (200, first['name'], 'new')
            assert await legacy_api.get_lost_objects() == []

    @pytest.mark.parametrize('method', METHODS)
    async def test_a_body_that_is_no_request_is_refused(self, legacy_api, method):
        """Any JSON that does not say what it is about, and a text that is no JSON."""
        before = await legacy_api.get_state()
        bodies = [*KINDS.values(), [], {}, *(dict(index=value) for kind, value in KINDS.items() if kind != 'text')]
        for text in ('', '{', *map(json.dumps, bodies)):
            status, answer = await legacy_api.send_text(method, text)
            assert status == 400 and answer, text
        assert await legacy_api.get_state() == before

    async def test_what_is_compared_is_the_same_later(self, legacy_api):
        """The tests compare what is stored before and after a request. How long they take makes no difference."""
        await legacy_api.add_work()
        before = await legacy_api.get_state(), legacy_api.get_objects()
        with half_a_day_later():
            assert (await legacy_api.get_state(), legacy_api.get_objects()) == before

    @BOTH_FORMS
    @pytest.mark.parametrize('method', METHODS)
    async def test_a_request_without_its_fields_is_refused(self, legacy_api, method):
        """Everything that a request can be about, with no field and with one that nobody knows. And a valid request without one of
        its fields, at any depth, for each of them. A refused request changes nothing, and no save loses an object."""
        actions, faults, places = legacy_api.get_actions(method), [], 0
        for action in actions:
            valid = get_valid_requests(method)[action]
            await legacy_api.reset()
            await legacy_api.add_work()
            status, answer = await legacy_api.send(method, action, valid)
            assert status == 200, '%s %s needs another valid request: %s' % (method, action, answer)
            saves = method != 'DELETE' and action not in self.WRITES_BEFORE_IT_CHECKS
            if saves:
                faults += ['%s %s, a valid request: %s' % (method, action, lost) for lost in await legacy_api.get_lost_objects()]
            bodies = [_leave_out(valid, path) for path in _get_paths(valid) if isinstance(path[-1], str)]
            for data in ({}, dict(wrong='text'), dict(bulk=[5]), *bodies):
                places += 1
                await legacy_api.reset()
                await legacy_api.add_work()
                before = await legacy_api.get_state(), legacy_api.get_objects()
                status, answer = await legacy_api.send(method, action, data)
                changed = (await legacy_api.get_state(), legacy_api.get_objects()) != before
                if changed and saves:
                    faults += ['%s %s %s: %s, and lost: %s' % (method, action, data, status, lost) for lost in await legacy_api.get_lost_objects()]
                if status >= 500 or status >= 400 and changed:
                    faults.append('%s %s %s: %s %s%s' % (method, action, data, status, answer, ', and it changed something' if changed else ''))
        assert len(actions) >= FEWEST[method][0] and places >= FEWEST[method][1], 'Fewer than on the day this test was written: %d, %d' % (len(actions), places)
        assert not faults, '\n'.join(faults)
        assert legacy_api.older_in_memory == (self.SHOWS_OLDER_VALUES if method == 'PUT' else set())

    @pytest.mark.parametrize('method', METHODS)
    async def test_a_value_that_nobody_knows_is_refused_or_finds_nothing(self, legacy_api, method):
        """Put a text in the place of every value of a valid request for everything that a request can be about, and numbers in the
        place of every number. It is never an error of the server, a refused request changes nothing, and nothing gets a state that
        there is not."""
        actions, faults, places = legacy_api.get_actions(method), [], collections.Counter()
        for action in actions:
            valid = get_valid_requests(method)[action]
            for path in _get_paths(valid):
                kind = type(functools.reduce(lambda part, key: part[key], path, valid))
                for value in (UNKNOWN_TEXT, *((*UNKNOWN_NUMBERS, *RESULTS) if kind is int else ())):
                    places[type(value)] += 1
                    await legacy_api.reset()
                    await legacy_api.add_work()
                    before = await legacy_api.get_state(), legacy_api.get_objects()
                    status, answer = await legacy_api.send(method, action, _replace(valid, path, value))
                    wrong = legacy_api.get_wrong_states()  # not every such object can be shown
                    changed = status >= 400 and (wrong or (await legacy_api.get_state(), legacy_api.get_objects()) != before)
                    if (status >= 500 or changed or wrong) and action not in self.WRITES_BEFORE_IT_CHECKS:
                        faults.append('%s %s %s = %r: %s %.80s%s %s' % (method, action, '.'.join(map(str, path)), value, status, answer,
                                                                        ', and it changed something' if changed else '', wrong))
        assert len(actions) >= FEWEST[method][0] and places[str] >= FEWEST_VALUES[method] and places[int] >= FEWEST_NUMBERS[method], \
            'Fewer than on the day this was written: %s' % places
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

    @pytest.mark.parametrize('payloads, fewest', [(False, 1309), (True, 55)])
    async def test_files_with_values_of_the_wrong_kind_do_not_stop_the_start(self, legacy_api, monkeypatch, payloads, fewest):
        """Read a folder with such files as the start of the server does. Every file beside them is still read. The payloads of an
        ability are tested alone."""
        monkeypatch.setitem(BaseWorld._app_configuration, 'payloads', {})
        written = 0
        for kind, (_, content) in FILES.items():
            folder = pathlib.Path('data', kind, TACTIC if kind == 'abilities' else '')
            wrong = [value for name, value in KINDS.items() if name != 'object']
            wrong += [_replace(content, path, value) for path in _get_paths(content) for value in KINDS.values()
                      if path != ('id',) and ('payloads' in path) == payloads]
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
        assert written >= fewest, 'Fewer than on the day this test was written: %d' % written
        await legacy_api.data_svc.reload_data()
        for kind in FILES:
            names = [obj.name for obj in legacy_api.data_svc.ram[kind]]
            assert 'a' in names and 'z' in names, kind
