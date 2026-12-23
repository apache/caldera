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

"""The fact source that an operation starts with, and the one that it saves when it ends.

An operation saves what it learned in a fact source of its own. Everything else that is stored stays as it is, in memory and
on disk, also what has the name of the operation. An operation that was saved goes on after a restart, also without the values
that its objects can do without.

The kinds of stored objects are found in app/objects and an example of each is made from its schema. The values that an object
can do without are found in its schema and its constructor. A new kind or value is tested without a change here.
"""

import asyncio
import glob
import inspect
import os
import pickle
from importlib import import_module
from unittest.mock import AsyncMock

import marshmallow as ma
import marshmallow_enum as ma_enum
import pytest
import yaml

import app
from app.data_encoders.plain_text import PlainTextEncoder
from app.objects.c_data_encoder import DataEncoder
from app.objects.c_objective import Objective
from app.objects.c_operation import Operation
from app.objects.c_source import Source
from app.objects.interfaces.i_object import FirstClassObjectInterface
from app.objects.secondclass.c_fact import Fact
from app.objects.secondclass.c_goal import Goal
from app.objects.secondclass.c_link import Link
from app.objects.secondclass.c_relationship import Relationship
from app.service.app_svc import AppService
from app.service.data_svc import DataService
from app.service.file_svc import FileSvc
from app.service.knowledge_svc import KnowledgeService
from app.service.planning_svc import PlanningService
from app.service.rest_svc import RestService
from app.utility.base_object import BaseObject
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(app.__file__)))
Access = BaseWorld.Access
NAME = 'Lab-A'  # the name of each operation, and every text in the other stored objects
FOLDERS = ('data', os.path.join('plugins', NAME, 'data'))

ABSTRACT = {DataEncoder: PlainTextEncoder}  # an example of each class that has only abstract methods

LEFT_OUT = {
    'access': 'set on the object',
    'stopping_conditions': 'a planner takes them in another form than its schema gives',
}

NEEDED = {
    'Operation.adversary': 'an operation has one, if only an empty one',
    'Operation.planner': 'an operation has one',
    'Link.ability': 'a link is made from one',
    'Link.executor': 'a link is made from one',
}


def _example(schema):
    """What the schema loads: NAME for every text that may be anything."""
    def value(field):
        if isinstance(field, ma.fields.Nested):
            return _example(field.schema)
        if isinstance(field, ma.fields.List):
            return [value(field.inner)]
        if isinstance(field, ma_enum.EnumField):
            return next(iter(field.enum)).name
        for kind, example in ((ma.fields.Boolean, True), (ma.fields.Integer, 1), (ma.fields.Dict, {}),
                              (ma.fields.DateTime, '2021-01-01T00:00:00Z')):
            if isinstance(field, kind):
                return example
        for validator in field.validators:
            if isinstance(validator, ma.validate.OneOf):
                return next(iter(validator.choices))
        return field.metadata.get('example', NAME)

    return {field.data_key or name: value(field) for name, field in schema.fields.items()
            if not field.dump_only and name not in LEFT_OUT}


def _make(cls):
    """An example of the class."""
    schema = cls.load_schema or cls.schema
    made = schema.load(_example(schema))
    if cls not in ABSTRACT:
        return made
    example = ABSTRACT[cls]()
    vars(example).update((name, value) for name, value in made.items() if hasattr(example, name))
    return example


def _stored_classes():
    for path in sorted(glob.glob(os.path.join(ROOT, 'app', 'objects', 'c_*.py'))):
        module = import_module('app.objects.%s' % os.path.splitext(os.path.basename(path))[0])
        yield from (cls for _, cls in inspect.getmembers(module, inspect.isclass)
                    if issubclass(cls, FirstClassObjectInterface) and cls.__module__ == module.__name__)


def _operation(access=Access.RED, learned='learned'):
    """An operation that has run a link and has no agent left. It has a fact source, adversary and planner as the API gives them."""
    operation = Operation(name=NAME, access=access, adversary=_make(Operation).adversary, planner=_make(Operation).planner,
                          source=_make(Source))
    operation.planner.module = 'app.planners.atomic'
    operation.adversary.objective = 'default'  # an operation starts only with an objective that exists
    operation.set_start_details()
    link = _make(Link)
    link.finish = BaseWorld.get_current_timestamp()
    link.facts = [Fact('trait', learned)]
    link.relationships = [Relationship(source=Fact('trait', learned), edge='has')]
    operation.add_link(link)
    return operation


def _values(source):
    return [fact.value for fact in source.facts]


class Server:
    """The services that an operation uses, in the current folder."""

    def __init__(self, file_svc):
        self.file_svc = file_svc
        self.start()

    def start(self):
        self.data_svc = self.file_svc.data_svc = DataService()
        self.data_svc.add_service('file_svc', self.file_svc)
        AppService(None)
        RestService()
        PlanningService()
        self.knowledge_svc = KnowledgeService()
        self.data_svc.add_service('event_svc', AsyncMock())
        self.services = self.data_svc.get_services()

    async def restart(self):
        await self.data_svc.save_state()
        await self.knowledge_svc.save_state()
        saved = pickle.loads((await self.file_svc.read_file('object_store', 'data'))[1])
        made_at_start = {kind: objects for kind, objects in self.data_svc.ram.items() if kind not in saved}
        self.start()
        await self.data_svc.restore_state()
        await self.knowledge_svc.restore_state()
        self.data_svc.ram.update(made_at_start)

    async def add_one_of_each(self, access, folder):
        """Stores an object of each kind, with a file in the folder. -> The kinds."""
        kinds = set()
        for cls in _stored_classes():
            obj = _make(cls)
            obj.access = access
            obj = await self.data_svc.store(obj)
            (kind,) = (kind for kind, objects in self.data_svc.ram.items() if any(obj is other for other in objects))
            kinds.add(kind)
            os.makedirs(os.path.join(folder, kind), exist_ok=True)
            with open(os.path.join(folder, kind, '%s.yml' % NAME), 'w') as f:
                yaml.dump(_example(cls.schema), f)
        return kinds

    async def operation(self, operation_id):
        return (await self.data_svc.locate('operations', dict(id=operation_id)))[0]

    def stored(self):
        """Everything that is stored, in memory and on disk, as text."""
        found = {(kind, obj.unique): yaml.dump(vars(obj)) for kind, objects in self.data_svc.ram.items() for obj in objects}
        for folder in FOLDERS:
            for path in glob.glob(os.path.join(folder, '*', '*.yml')):
                with open(path) as f:
                    found[path] = f.read()
        return found


@pytest.fixture(scope='module')
def file_svc():
    """The file service, with the shipped settings and folders in the current one."""
    registry, config = dict(BaseService._services), dict(BaseWorld._app_configuration)
    for name, file in (('main', 'default'), ('agents', 'agents'), ('payloads', 'payloads')):
        BaseWorld.apply_config(name, BaseWorld.strip_yml(os.path.join(ROOT, 'conf', '%s.yml' % file))[0])
    BaseWorld.get_config().update(exfil_dir='exfil', reports_dir='reports')
    yield FileSvc()
    BaseWorld._app_configuration = config
    BaseService._services.clear()
    BaseService._services.update(registry)


@pytest.fixture
async def server(file_svc, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    os.makedirs(os.path.join('data', 'sources'))
    server = Server(file_svc)
    await server.data_svc.store(Objective(id='default', name='default', goals=[Goal()]))
    return server


def _parts(value):
    """The objects that an object is made of, with itself."""
    if isinstance(value, BaseObject):
        yield value
        value = vars(value)
    if isinstance(value, dict):
        value = list(value.values())
    if isinstance(value, (list, tuple, set)):
        for part in value:
            yield from _parts(part)


def _can_be_none(obj):
    """The attributes that can be None in a saved object: its schema allows it, or its constructor leaves them so."""
    parameters = [p for p in inspect.signature(type(obj)).parameters.values() if p.kind is p.POSITIONAL_OR_KEYWORD]
    new = type(obj)(**{p.name: getattr(obj, p.name) for p in parameters if p.default is p.empty})
    names = {p.name for p in parameters if p.default is None and getattr(new, p.name, NAME) is None}
    fields = obj.schema.fields.items() if obj.schema else ()
    return names | {name for name, field in fields if field.allow_none and hasattr(obj, name)}


OPTIONAL = sorted({'%s.%s' % (type(part).__name__, name) for part in _parts(_operation()) for name in _can_be_none(part)})


class TestSavedSource:

    async def test_a_source_with_the_name_of_an_operation_stays_as_it_is(self, server):
        data = dict(id='typed', name=NAME, facts=[dict(trait='trait', value='typed')],
                    rules=[dict(action='DENY', trait='trait', match='typed')])
        await server.services['rest_svc'].persist_source(dict(access=[Access.RED]), data)
        before = server.stored()

        await _operation(Access.RED).close(server.services)

        after = server.stored()
        assert {place: after.get(place) for place in before} == before
        typed, saved = await server.data_svc.locate('sources')
        assert (typed.id, _values(typed), [rule.match for rule in typed.rules]) == ('typed', ['typed'], ['typed'])
        assert (saved.name, saved.access, _values(saved)) == (NAME, Access.RED, ['learned'])

    @pytest.mark.parametrize('access', list(Access))
    async def test_each_operation_has_one(self, server, access):
        first, second = _operation(access, 'first'), _operation(access, 'second')
        for operation in (first, second):
            await server.data_svc.store(operation)
            await operation.run(server.services)
        saved = {source.id: _values(source) for source in await server.data_svc.locate('sources')}
        assert list(saved.values()) == [['first'], ['second']]

        await first.close(server.services)
        await server.restart()
        second = await server.operation(second.id)
        second.chain[0].facts.append(Fact('trait', 'later'))
        await second.close(server.services)

        again = {source.id: _values(source) for source in await server.data_svc.locate('sources')}
        assert list(again) == list(saved)
        assert list(again.values()) == [['first'], ['second', 'later']]

    async def test_a_deleted_one_is_saved_again(self, server):
        operation = _operation()
        await operation.close(server.services)
        (saved,) = await server.data_svc.locate('sources')
        await server.data_svc.remove('sources', dict(id=saved.id))
        os.remove(os.path.join('data', 'sources', '%s.yml' % saved.id))

        await operation.close(server.services)

        (again,) = await server.data_svc.locate('sources')
        assert _values(again) == ['learned']

    @pytest.mark.parametrize('folder', FOLDERS)
    @pytest.mark.parametrize('access', list(Access))
    async def test_an_operation_that_ends_changes_nothing_else(self, server, access, folder):
        kinds = await server.add_one_of_each(access, folder)
        assert kinds == set(server.data_svc.ram) and len(kinds) >= 11
        before = server.stored()
        assert len(before) > 2 * len(kinds)  # in memory and on disk
        for _ in range(2):  # the second operation also finds what the first one has saved
            operation = _operation(access)
            await server.data_svc.store(operation)
            for end in ('the first end', 'the end after a restart'):
                await operation.run(server.services)
                assert operation.finish, end
                after = server.stored()
                assert {place: after.get(place) for place in before} == before, end
                await server.restart()
                operation = await server.operation(operation.id)
            before = after


class TestSavedOperation:

    async def test_a_relationship_without_a_target_stays_as_it_is(self, server):
        operation = _operation()
        alone = Relationship(source=Fact('trait'))
        alone.target = None  # as the releases before 5.4.0 have saved it
        operation.source.facts = [Fact('trait', 'seeded')]
        operation.source.relationships = [alone, Relationship(source=Fact('trait'), edge='has', target=Fact('trait'))]
        await server.data_svc.store(operation)
        await server.restart()

        operation = await server.operation(operation.id)
        await operation.run(server.services)

        assert operation.finish
        found = await server.knowledge_svc.get_relationships(criteria=dict(origin=operation.source.id))
        assert [(r.source.value, r.target and r.target.value) for r in found] == [('seeded', None), ('seeded', 'seeded')]

    def test_optional_values_are_found(self):
        assert len(OPTIONAL) >= 40
        assert set(NEEDED) < set(OPTIONAL)

    @pytest.mark.parametrize('optional', [
        pytest.param(name, marks=pytest.mark.xfail(strict=True, reason=NEEDED[name]) if name in NEEDED else ()) for name in OPTIONAL])
    async def test_it_goes_on_without_an_optional_value(self, server, optional):
        operation = _operation()
        cls, name = optional.split('.')
        for part in list(_parts(operation)):
            if type(part).__name__ == cls:
                setattr(part, name, None)
        await server.data_svc.store(operation)
        await server.restart()

        operation = await server.operation(operation.id)
        await asyncio.wait_for(operation.run(server.services), 30)

        assert operation.finish
        assert os.path.exists(os.path.join('exfil', 'reports', 'event_logs', 'operation_%s.json' % operation.id))
        assert operation.display and await operation.report(server.file_svc, server.data_svc)
