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

"""Uses each update route of the v2 API as a client does that edits an object: read the object, change one value, send
the object back and read everything again.

The routes, the objects and their fields come from the app and its schemas, so a new route, object or field is tested
without a change here. The tables below hold what the app cannot tell:

- EXAMPLES: valid values for a field, where only the code checks them.
- SET_BY_SERVER: fields a request may contain, but whose value the server sets itself.
- ALSO_CHANGED: other fields that the server changes with a field.
- LEFT_OUT: fields that keep an object from being made or sent back, left out of the objects of the tests.
- KNOWN_ISSUES: cases that do not work yet. An entry has to go when its case works.
- EXEMPT_ROUTES: routes that are not tested.

A route that saves only some of the fields it accepts names them in its description.
"""

import asyncio
import copy
import functools
import json
import os
import pickle
import re
import shutil
from collections import namedtuple
from datetime import datetime
from enum import Enum
from http import HTTPStatus
from unittest import mock

import marshmallow as ma
import pytest
import yaml
from aiohttp import test_utils, web

import server
from app.api.v2 import make_app, request_size_middleware
from app.api.v2.handlers.base_object_api import BaseObjectApi
from app.api.v2.security import pass_option_middleware
from app.objects.c_adversary import StepField
from app.objects.c_operation import Operation
from app.objects.secondclass.c_link import Link
from app.service.app_svc import AppService
from app.service.contact_svc import ContactService
from app.service.data_svc import DataService
from app.service.event_svc import EventService
from app.service.file_svc import FileSvc
from app.service.knowledge_svc import KnowledgeService
from app.service.learning_svc import LearningService
from app.service.planning_svc import PlanningService
from app.service.rest_svc import RestService
from app.utility.base_object import BaseObject
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld
from tests.stopped_clock import stopped_clock


class ServerError(AssertionError):
    """The request is answered with a 5xx status and changes nothing."""


class NotStored(AssertionError):
    """The request is accepted, but the value is not stored."""


class OtherType(AssertionError):
    """The value is stored with another type than before."""


EXEMPT_ROUTES = {
    'PATCH /agents/{paw}/links/{link_id}': 'changes a command that an ability made, there is no object to send back',
    'GET /agents/{paw}/links/{link_id}/result': 'needs a command that an agent got without an operation',
    'PATCH /config/main': 'sets one property by name, there is no object to send back',
    'PATCH /plugins/{name}': 'turns a plugin on or off, there is no object to send back',
    'PUT /operations/{id}/links/{link_id}/detection': 'adds a mark to a link, there is no object to send back',
    'GET /contacts/{name}': 'answers only after an agent has reported through the contact',
    'GET /exfil_files/{name}': 'answers only after an agent has sent a file',
}

EXAMPLES = {
    'Link.cleanup': [0],  # an operation with limits refuses clean-up steps that somebody adds
    'Link.status': list(Link.states.fget(Link).values()),
    'Obfuscator.module': ['app.obfuscators.plain_text'],  # any other one refuses a step for the made-up shell of these agents
    'Operation.jitter': ['2/8', '3/9'],
}

SET_BY_SERVER = {
    'Ability.access.access': 'the access of the user who creates the ability',
    'Ability.plugin': 'the plugin whose folder has the file',
    'Adversary.plugin': 'the plugin whose folder has the file',
    'Planner.plugin': 'the plugin whose folder has the file',
    'Schedule.task.objective': 'comes with the profile when the operation starts',
    'Source.plugin': 'the plugin whose folder has the file',
    'Source.facts.origin_type': 'imported with the source',
    'Source.facts.source': 'the id of the source',
    'Source.relationships.source.origin_type': 'imported with the source',
    'Source.relationships.source.source': 'the id of the source',
    'Source.relationships.target.origin_type': 'imported with the source',
    'Source.relationships.target.source': 'the id of the source',
}

LEFT_OUT = {
    'Ability.access': 'an ability cannot be created with an access',
}

ALSO_CHANGED = {
    'Link.command': ('plaintext_command', 'executor.command', 'ability.executors'),
    'Link.status': ('finish',),  # if the status is a result
}

KNOWN_ISSUES = {
    r'PUT /(sources/{id}:(facts|rules|relationships)|adversaries/{adversary_id}:atomic_ordering) left out': (
        OtherType, 'the class has an empty tuple as default for these lists'),
}

SEEDED = 2
IN_THE_LIST = ' in the list'

Target = namedtuple('Target', 'route method path schema accepted by_criteria')
Case = namedtuple('Case', 'route path choice accepted kind')
Outcome = namedtuple('Outcome', 'status not_stored other_types problems')


def _plural(name):
    name = name.lower()
    return name[:-1] + 'ies' if name.endswith('y') else name + 's'


def _key(field):
    return field.data_key or field.name


def _is_enum(value):
    return isinstance(value, type) and issubclass(value, Enum)


def _with(values, path, value):
    """A copy of a nested dictionary with one value replaced, or left out if it is ma.missing."""
    values = copy.deepcopy(values)
    holder = values
    for key in path[:-1]:
        holder = holder.setdefault(key, {})
    if path and value is ma.missing:
        holder.pop(path[-1], None)
    elif path:
        holder[path[-1]] = value
    return values


def _as_text(value):
    """The value with its numbers and flags as text: number and flag fields accept both."""
    if isinstance(value, dict):
        return {k: _as_text(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_as_text(v) for v in value]
    return str(value).lower() if isinstance(value, (bool, int, float)) else value


def _differences(field, expected, actual, name='', read_only=False):
    """The names of the fields below `field` (a schema or a field) that have another value in `actual`."""
    if isinstance(field, ma.fields.Nested) and not field.many:
        field = field.schema
    if isinstance(field, ma.Schema) and isinstance(expected, dict) and isinstance(actual, dict):
        return [difference for f in field.fields.values() if _key(f) in expected and (read_only or not f.dump_only)
                for difference in _differences(f, expected[_key(f)], actual.get(_key(f)), (name + '.' + _key(f)).strip('.'))]
    if isinstance(expected, list) and isinstance(actual, list) and len(actual) == len(expected) and hasattr(field, 'inner'):
        return sorted({d for e, a in zip(expected, actual) for d in _differences(field.inner, e, a, name)})
    return [] if expected == actual or expected is None and not actual else [name]


class Api:
    """What the app says about itself: its routes, the objects behind them and valid values for their fields."""

    def __init__(self):
        self.routes = {'%s %s' % (route.method, route.resource.canonical): route.handler
                       for route in make_app(mock.MagicMock()).router.routes() if route.method != 'HEAD'}
        self.left_out = set(LEFT_OUT)
        self.classes, self._owners = {}, {}
        found = [BaseObject]
        for cls in found:
            found += [c for c in cls.__subclasses__() if c.__module__.startswith('app.')]
            if isinstance(cls.schema, ma.Schema):
                self.classes[cls.__name__] = cls
        self.collections = {}
        for route, handler in self.routes.items():
            api = getattr(handler, '__self__', None)
            if isinstance(api, BaseObjectApi) and route == 'GET /%s/{%s}' % (api.ram_key, api.id_property):
                self.collections[api.ram_key] = api
        self.targets = {route: self._target(route) for route in self.routes
                        if route.split()[0] in ('PATCH', 'PUT') and route not in EXEMPT_ROUTES and self.request_schema(route)}

    def request_schema(self, route):
        return next((s['schema'] for s in getattr(self.routes[route], '__schemas__', []) if s['location'] == 'json'), None)

    def _target(self, route):
        """What an update route accepts. A route without an id in its path takes criteria and updates."""
        schema = self.request_schema(route)
        by_criteria = set(schema.fields) == {'criteria', 'updates'}
        schema = schema.fields['updates'].schema if by_criteria else schema
        return Target(route, *route.split(), type(schema)(), schema.load_fields, by_criteria)

    def saved_fields(self, route):
        """The fields that a route saves: all that it accepts, unless its description says that only some are saved."""
        found = re.search(r'\bonly ([\w, ]+) are saved', self.routes[route].__apispec__['description'])
        return set(re.findall(r'\w+', found[1])) - {'and'} if found else {_key(f) for f in self.targets[route].accepted.values()}

    def cases(self):
        """One case for each field, each value of an enumeration and each way to send it:

        - changed: the whole object with another value,
        - as text: the same, with numbers and flags as text,
        - null: the whole object without a value for the field,
        - left out: the whole object without the field, as PUT allows,
        - alone: only the value, as PATCH allows,
        - in the list: the whole object with one value changed in each object of a list, and the rest of the list as it was.

        The fields of a nested object count one by one if the route accepts the object, a list counts as one field.
        """
        for target in self.targets.values():
            for name, field in target.schema.load_fields.items():
                accepted = target.accepted.get(name)
                nested = isinstance(accepted, ma.fields.Nested) and not accepted.many
                for f in accepted.schema.load_fields.values() if nested else [field]:
                    path = (_key(field), _key(f)) if nested else (_key(f),)
                    if accepted and f.allow_none:
                        yield Case(target.route, path, None, True, 'null')
                    if accepted and target.method == 'PUT':
                        yield Case(target.route, path, None, True, 'left out')
                    for item_path in self.item_paths(f) if accepted else ():
                        yield Case(target.route, path, None, True, '.'.join(item_path) + IN_THE_LIST)
                    for choice in self.choices(f) or [None]:
                        yield Case(target.route, path, choice, accepted is not None, 'changed')
                        if accepted and self._has_numbers(f):
                            yield Case(target.route, path, choice, True, 'as text')
                        if accepted and target.method == 'PATCH':
                            yield Case(target.route, path, choice, True, 'alone')

    @staticmethod
    def item_paths(field):
        """The fields of the objects in a list, also those of an object within such an object."""
        def paths(schema, parents):
            for f in schema.load_fields.values():
                nested = isinstance(f, ma.fields.Nested) and not f.many and type(f.schema) not in parents
                for path in paths(f.schema, (*parents, type(f.schema))) if nested else [()]:
                    yield (_key(f), *path)

        item = field.inner if isinstance(field, ma.fields.List) else field if getattr(field, 'many', False) else None
        return list(paths(item.schema, (type(item.schema),))) if isinstance(item, ma.fields.Nested) else []

    def change_items(self, field, item_path, items):
        """The objects of a list, each with another value at the path. An empty list gets an object."""
        inner = self.field((field.inner if isinstance(field, ma.fields.List) else field).schema, item_path)
        changed = []
        for item in items or self.example(field, 1):
            current = item
            for key in item_path:
                current = (current or {}).get(key)
            changed.append(_with(item, item_path, self.another_example(inner, current)))
        return changed

    def _has_numbers(self, field):
        if isinstance(field, ma.fields.List):
            return self._has_numbers(field.inner)
        if isinstance(field, ma.fields.Nested):
            return any(self._has_numbers(f) for f in field.schema.load_fields.values())
        return isinstance(field, (ma.fields.Number, ma.fields.Boolean))

    @staticmethod
    def field(schema, path):
        for key in path:
            field = next(f for f in schema.fields.values() if _key(f) == key)
            schema = getattr(field.inner if isinstance(field, ma.fields.List) else field, 'schema', None)
        return field

    def owner(self, schema):
        """The class of the objects that a schema describes."""
        if type(schema) not in self._owners:
            self._owners[type(schema)] = next((cls for cls in self.classes.values() if isinstance(schema, type(cls.schema))), None)
        return self._owners[type(schema)]

    def field_name(self, field):
        owner = self.owner(field.parent)
        return '%s.%s' % (owner.__name__, field.name) if owner else field.name

    def collection_of(self, schema):
        return next((name for name, api in self.collections.items() if self.owner(schema) is api.obj_class), None)

    def referred_collection(self, field):
        """The collection whose ids a text field holds, going by the names of both."""
        if isinstance(field, ma.fields.String):
            own = self.collection_of(field.parent)
            if own and field.name == self.collections[own].id_property:
                return own
            for name, api in self.collections.items():
                if name in (_plural(field.name), field.name.split('_')[-1]) or \
                        field.name == api.id_property not in ('id', 'name'):
                    return name

    def choices(self, field):
        """The values that a field allows: those of its check or its enumeration, or the one its class has for it
        (Operation.States for state)."""
        if self.field_name(field) in EXAMPLES:
            return EXAMPLES[self.field_name(field)]
        for validator in field.validators:
            if isinstance(validator, ma.validate.OneOf):
                return list(validator.choices)
        enums = [field.enum] if hasattr(field, 'enum') else []
        owner = self.owner(field.parent)
        enums += [getattr(owner, name) for name in dir(owner) if owner and name.lower() == _plural(field.name)]
        return next(([m.value if isinstance(m.value, str) else m.name for m in e] for e in enums if _is_enum(e)), None)

    def example(self, field, n):
        """A valid value for a field. The same number always gives the same value, which makes the objects with the same
        number refer to each other."""
        choices = self.choices(field)
        if choices:
            return choices[(n - 1) % len(choices)]
        if 'example' in field.metadata:
            return re.sub(r'\d', lambda digit: str((int(digit[0]) + n - 1) % 10), field.metadata['example'], count=1)
        if isinstance(field, ma.fields.Nested):
            value = self.examples(field.schema, min(n, SEEDED) if self.collection_of(field.schema) else n)
            return [value] if field.many else value
        if isinstance(field, ma.fields.List):
            return [self.example(field.inner, n)]
        if isinstance(field, ma.fields.Dict):
            return {'key-%d' % n: self.example(field.value_field, n) if field.value_field else 'value-%d' % n}
        if isinstance(field, ma.fields.Boolean):
            return n % 2 == 1
        if isinstance(field, ma.fields.Number):
            return 1000 * n  # as a number of seconds it keeps the agents alive during the tests
        if isinstance(field, ma.fields.DateTime):
            return datetime(2021, 1, n).strftime(field.format)
        if self.referred_collection(field):
            return '%s-%d' % (self.referred_collection(field), min(n, SEEDED))
        # a profile step (StepField) is an ability id or an object with one: its example is the text form
        if isinstance(field, (ma.fields.String, ma.fields.Function, StepField)):
            owner = self.owner(field.parent)
            return '%s-%d' % (_plural(owner.__name__) if owner and field.name in ('id', 'name') else field.name, n)
        raise NotImplementedError('%s: %s has no example yet' % (field.name, type(field).__name__))

    def examples(self, schema, n):
        return {_key(f): self.example(f, n) for f in schema.load_fields.values() if self.field_name(f) not in self.left_out}

    def another_example(self, field, current):
        return next(value for value in (self.example(field, n) for n in (3, 2, 1)) if value != current)


class Server:
    """The v2 API as server.py sets it up, in a data folder of its own, without contacts and without a login."""

    def __init__(self, api):
        self.api = api
        self.loop = asyncio.new_event_loop()
        self.run = self.loop.run_until_complete
        self.events, self.event_errors = [], []

    async def start(self):
        self.app_svc = AppService(web.Application(middlewares=[pass_option_middleware, request_size_middleware]))
        self.data_svc = DataService()
        self.knowledge_svc = KnowledgeService()
        for service in (ContactService, FileSvc, LearningService, PlanningService, RestService):
            service()
        EventService().fire_event = self._fire_event
        access = (BaseWorld.Access.RED, BaseWorld.Access.APP)
        self.app_svc.add_service('auth_svc', mock.Mock(is_request_authenticated=mock.AsyncMock(return_value=True),
                                                       get_requester=mock.AsyncMock(return_value=('red', 'account')),
                                                       get_permissions=mock.AsyncMock(return_value=access)))
        self.app_svc.register_subapp('/api/v2', make_app(self.app_svc.get_services()))
        server.init_swagger_documentation(self.app_svc.application)
        self.client = test_utils.TestClient(test_utils.TestServer(self.app_svc.application))
        await self.client.start_server()

    async def stop(self):
        await self.client.close()
        tasks = asyncio.all_tasks() - {asyncio.current_task()}
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def _fire_event(self, exchange=None, queue=None, timestamp=True, **callback_kwargs):
        """Events are sent as JSON."""
        self.events.append((exchange, queue))
        try:
            json.dumps(callback_kwargs)
        except TypeError as error:
            self.event_errors.append('event %s/%s: %s' % (exchange, queue, error))
            raise

    async def request(self, method, url, body=None):
        async with self.client.request(method, '/api/v2' + url, json=body) as response:
            text = await response.text()
            return response.status, json.loads(text) if response.content_type == 'application/json' else text

    async def seed(self):
        """Make two objects of each kind, through the API where it can make them, and keep a copy of everything."""
        for objects in self.data_svc.ram.values():
            objects.clear()
        for delete in (self.knowledge_svc.delete_fact, self.knowledge_svc.delete_relationship):
            await delete(criteria=None)
        shutil.rmtree('data', ignore_errors=True)
        for name in self.api.collections:
            os.makedirs(os.path.join('data', name))
        for n in range(1, SEEDED + 1):
            for name in self._seed_order():
                await self._seed_one(name, n)
            for target in self.api.targets.values():
                await self._seed_other(target, n)
        await self._load_knowledge()
        shutil.rmtree('seeded', ignore_errors=True)
        shutil.copytree('data', 'seeded')
        self._seeded = pickle.dumps((self.data_svc.ram, self.known_facts, self.known_relationships, self._config()))
        await self.reset()
        self.seeded_types, self.seeded_answers, self._picked = self.types(), await self.read_all(), {}

    async def reset(self):
        """Back to the objects of seed()."""
        shutil.rmtree('data')
        shutil.copytree('seeded', 'data')
        self.data_svc.ram, facts, relationships, config = pickle.loads(self._seeded)
        for name in config:
            BaseWorld.apply_config(name, config[name])
        for delete in (self.knowledge_svc.delete_fact, self.knowledge_svc.delete_relationship):
            await delete(criteria=None)
        for fact in facts:
            await self.knowledge_svc.add_fact(fact)
        for relationship in relationships:
            await self.knowledge_svc.add_relationship(relationship)
        await self._load_knowledge()
        self.event_errors.clear()

    async def _load_knowledge(self):
        self.known_facts = await self.knowledge_svc.get_facts(criteria=None)
        self.known_relationships = await self.knowledge_svc.get_relationships(criteria=None)

    @staticmethod
    def _config():
        return {name: BaseWorld.get_config(name=name) for name in ('main', 'agents')}

    def _seed_order(self):
        """The collections, each one after those its objects refer to."""
        def add(name):
            if name not in visited:
                visited.add(name)
                for other in self._referred_collections(self.api.collections[name].obj_class.schema):
                    add(other)
                order.append(name)

        order, visited = [], {None}
        for name in self.api.collections:
            add(name)
        return order

    def _referred_collections(self, schema, seen=()):
        for field in schema.fields.values():
            field = field.inner if isinstance(field, ma.fields.List) else field
            if isinstance(field, ma.fields.Nested):
                yield self.api.collection_of(field.schema)
                if type(field.schema) not in seen:
                    yield from self._referred_collections(field.schema, (*seen, type(field.schema)))
            else:
                yield self.api.referred_collection(field)

    async def _seed_one(self, name, n):
        if 'POST /' + name in self.api.routes:
            return await self._create('POST /' + name, n)
        obj_class = self.api.collections[name].obj_class
        schema = obj_class.load_schema or obj_class.schema
        path = os.path.join('data', name, '%s-%d.yml' % (name, n))
        with open(path, 'w') as f:
            yaml.safe_dump(self.api.examples(schema, n), f)
        reader = mock.Mock(load=schema.load, convert_file_data=obj_class.convert_file_data)
        await self.data_svc.load_yaml_file(reader, path, BaseWorld.Access.RED)

    async def _seed_other(self, target, n):
        """Objects outside the collections are made at the path of their list or next to it, a configuration is set."""
        if not self.api.owner(target.schema):
            await self._request_ok(target.method, target.path, self.api.examples(target.schema, 1))
        elif not self.api.collection_of(target.schema):
            parent = target.path if target.by_criteria else target.path.rsplit('/', 2)[0]
            routes = [route for route in self.api.routes if route.startswith('POST ' + parent) and
                      isinstance(self.api.request_schema(route), type(target.schema))]
            assert routes, '%s: no route makes its objects' % target.route
            await self._create(routes[0], n)

    async def _create(self, route, n):
        await self._request_ok('POST', await self.url(route.split()[1], n),
                               self.api.examples(type(self.api.request_schema(route))(), n))

    async def _request_ok(self, method, url, body):
        status, answer = await self.request(method, url, body)
        assert status == HTTPStatus.OK, '%s %s with %s answers %s %s' % (method, url, body, status, answer)

    async def url(self, path, n=1):
        """The path with the ids of seeded objects."""
        url = ''
        for part in path[1:].split('/'):
            url += '/' + (await self._id(url, part[1:-1], n) if part.startswith('{') else part)
        return url

    async def _id(self, parent, parameter, n):
        """An id for a parameter of a path: of the collection before it or in its name, else of the first item there."""
        names = [name for name, api in self.api.collections.items() if parent == '/' + name or
                 parameter == api.id_property not in ('id', 'name') or _plural(parameter.rsplit('_', 1)[0]) == name]
        if names:
            return '%s-%d' % (names[0], n)
        listed = [route for route in self.api.routes if re.fullmatch(re.sub(r'{\w+}', '[^/]+', route), 'GET ' + parent)]
        if listed:
            return (await self.request('GET', parent))[1][0][parameter.split('_')[-1]]
        fixed = [route.split('/')[-1] for route in self.api.targets if ' %s/' % parent in route]
        assert fixed, '%s/{%s}: no value is known, the route may need an entry in EXEMPT_ROUTES' % (parent, parameter)
        return fixed[0]

    def objects(self):
        """All stored objects and where each is kept: [(object, [places])]."""
        found = {}

        def visit(value, place):
            if isinstance(value, BaseObject):
                found.setdefault(id(value), (value, []))[1].append(place)

        self._walk(visit)
        return found.values()

    def types(self):
        """The types of everything that is stored: {place: {type names}}."""
        types = {}
        self._walk(lambda value, place: types.setdefault(place, set()).add(type(value).__name__))
        return types

    def _walk(self, visit):
        def walk(value, place, parents=()):
            visit(value, place)
            if isinstance(value, BaseObject) and not any(value is parent for parent in parents):
                for name, attribute in vars(value).items():
                    walk(attribute, '%s.%s' % (place, name), (*parents, value))
            elif isinstance(value, dict):
                for key, item in value.items():
                    walk(item, '%s[%s]' % (place, key), parents)
            elif isinstance(value, (list, tuple, set)):
                for item in value:
                    walk(item, place + '[]', parents)

        for name, api in self.api.collections.items():
            walk({getattr(obj, api.id_property): obj for obj in self.data_svc.ram[name]}, name)
        walk(self.known_facts, 'facts')
        walk(self.known_relationships, 'relationships')
        walk(self._config(), 'config')

    @staticmethod
    def shown(obj):
        display = obj.flat_display if hasattr(obj, 'flat_display') else obj.display
        return json.loads(json.dumps(display, default=str))

    @staticmethod
    def _criteria_fields(target):
        return [name for name, field in target.schema.load_fields.items() if isinstance(field, ma.fields.String)]

    async def pick(self, target):
        """The url and criteria of the object to update. Of those found by criteria it is the one kept in most places."""
        if not target.by_criteria:
            return await self.url(target.path), None
        obj, places = max((o for o in self.objects() if type(o[0]) is self.api.owner(target.schema)), key=lambda o: len(o[1]))
        assert len(places) > 1, '%s: no object is kept in more than one place' % target.path
        shown = self.shown(obj)
        return target.path, {name: shown[name] for name in self._criteria_fields(target)}

    async def read(self, target, url, criteria):
        """The object as a GET request shows it, and the same with what is stored but not shown."""
        status, shown = await self.request('GET', url, criteria)
        assert status == HTTPStatus.OK, 'reading it answers %s %s' % (status, shown)
        if criteria:
            assert len(shown['found']) == 1, 'reading it finds %d objects' % len(shown['found'])
            shown = shown['found'][0]
        stored = [o for o, _ in self.objects() if type(o) is self.api.owner(target.schema) and self.shown(o) == shown]
        return shown, {**(json.loads(target.schema.dumps(stored[0])) if stored else {}), **shown}

    async def read_all(self):
        """The answers of all GET routes: {path: (status, answer)}."""
        answers = {}
        for route in self.api.routes:
            method, path = route.split()
            if method == 'GET' and route not in EXEMPT_ROUTES:
                target = self.api.targets.get('PATCH ' + path)
                answers[path] = await (self._read_known(target) if target else self.request('GET', await self.url(path)))
        return answers

    async def _read_known(self, target):
        """A list that needs criteria: ask for each stored object."""
        found = []
        for obj in (*self.known_facts, *self.known_relationships):
            if type(obj) is self.api.owner(target.schema):
                criteria = {name: getattr(obj, name) for name in self._criteria_fields(target)}
                status, answer = await self.request('GET', target.path, criteria)
                if status != HTTPStatus.OK:
                    return status, answer
                found += [answer['found']] if answer['found'] else []
        return HTTPStatus.OK, found

    async def update(self, route, path=(), value=None, sent=None, alone=False):
        """Send a whole object with one value changed or left out, or only that value, and read everything again."""
        target = self.api.targets[route]
        if route not in self._picked:
            url, criteria = await self.pick(target)
            self._picked[route] = (url, criteria, *await self.read(target, url, criteria))
        url, criteria, shown, before = self._picked[route]
        if callable(value):  # a change of the current value
            value = sent = value(before[path[0]] if len(path) == 1 else before[path[0]][path[1]])
        body = _with({} if alone else shown, path, sent)
        status, answer = await self._send(target, url, criteria, body)
        if status == HTTPStatus.UNPROCESSABLE_ENTITY and set(body) - set(target.accepted):
            # some routes refuse an object with fields they do not accept
            body = {key: item for key, item in body.items() if key in target.accepted}
            status, answer = await self._send(target, url, criteria, body)
        accepted = status < 400
        not_stored, problems = [], list(self.event_errors)
        await self._load_knowledge()
        try:
            if accepted and criteria and path and path[0] in criteria:
                criteria = _with(criteria, path, value)
            shown, after = await self.read(target, url, criteria)
        except Exception as error:
            problems.append(str(error))
        else:
            wanted = _with(before, path, value) if accepted else before
            name = '.'.join(path)
            for difference in _differences(target.schema, wanted, after, read_only=not path):
                own = accepted and path and (difference + '.').startswith(name + '.')
                (not_stored if own else problems).append(difference if own else '%s changed' % difference)
            if accepted:
                answered = answer['updated'][0] if criteria else answer
                problems += ['the answer has another %s' % difference
                             for difference in _differences(target.schema, answered, shown, read_only=True)]
        problems += self._changed_answers(target, url, await self.read_all())
        return Outcome((status, answer), not_stored, list(self._changed_types()), problems)

    async def _send(self, target, url, criteria, body):
        return await self.request(target.method, url, dict(criteria=criteria, updates=body) if criteria else body)

    def _changed_types(self):
        types = self.types()
        for place, before in self.seeded_types.items():
            after = types.get(place, set()) - before - {'NoneType'}
            if after and before != {'NoneType'}:
                yield '%s: %s, was %s' % (place, sorted(after), sorted(before))

    def _changed_answers(self, target, url, answers):
        """What an update may not do to other objects: change them, hide them or make a route fail."""
        for path, (status, answer) in answers.items():
            before = self.seeded_answers[path][1]
            if status != HTTPStatus.OK:
                yield 'GET %s answers %s %s' % (path, status, answer)
            elif isinstance(before, list) and '{' not in path and len(before) != len(answer):
                yield 'GET %s shows %d objects, was %d' % (path, len(answer), len(before))
            elif url.rsplit('/', 1)[0] == path:
                others = [[item for item in items if url.split('/')[-1] not in item.values()] for items in (before, answer)]
                if any(_differences(target.schema, *pair) for pair in zip(*others)):
                    yield 'GET %s shows a change in another object' % path


API = Api()
CASES = {'%s:%s%s %s' % (case.route, '.'.join(case.path), '' if case.choice is None else '=%s' % case.choice, case.kind): case
         for case in API.cases()}


def _known_issue(case_id):
    return [pytest.mark.xfail(raises=error, reason=reason, strict=True)
            for pattern, (error, reason) in KNOWN_ISSUES.items() if re.fullmatch(pattern, case_id) and
            not (error is NotStored and case_id.endswith(' left out'))]


async def _keep_running(operation, services):
    """In place of the planner, whose module is an example too. An operation that has ended takes no command."""
    await asyncio.Event().wait()


@pytest.fixture(scope='module')
def seeded_server(tmp_path_factory, minutes_stand_still):
    services, config, folder = dict(BaseService._services), dict(BaseWorld._app_configuration), os.getcwd()
    for name, file_name in dict(main='default.yml', agents='agents.yml', payloads='payloads.yml').items():
        path = os.path.join(os.path.dirname(server.__file__), 'conf', file_name)
        BaseWorld.apply_config(name, BaseWorld.strip_yml(path)[0])
    os.chdir(tmp_path_factory.mktemp('round_trip'))
    api_server = Server(API)
    try:
        with mock.patch.object(Operation, 'cede_control_to_planner', _keep_running):
            api_server.run(api_server.start())
            api_server.run(api_server.seed())
            with stopped_clock():
                yield api_server
    finally:
        api_server.run(api_server.stop())
        api_server.loop.close()
        os.chdir(folder)
        BaseWorld._app_configuration = config
        BaseService._services.clear()
        BaseService._services.update(services)


@pytest.fixture
def update(seeded_server):
    def _update(*args, **kwargs):
        seeded_server.run(seeded_server.reset())
        return seeded_server.run(seeded_server.update(*args, **kwargs))
    return _update


def _check(outcome, not_stored=(), also_changed=()):
    """Raise the most specific error for what is wrong with an outcome."""
    status, answer = outcome.status
    problems = [p for p in outcome.problems if not (p.endswith(' changed') and p.startswith(tuple(also_changed)))]
    difference = sorted(set(outcome.not_stored) ^ set(not_stored)) if status < 400 else []
    message = '\n'.join([*problems, *outcome.other_types, *('%s is %sstored' % (d, 'not ' * (d not in not_stored)) for d in difference)])
    assert not problems, message
    if status >= 500:
        raise ServerError('answers %s %s\n%s' % (status, answer, message))
    if outcome.other_types:
        raise OtherType(message)
    if difference:
        raise NotStored(message)


class TestUpdateRoundTrip:
    def test_every_update_route_has_cases(self):
        """A route without cases needs a request schema, or an entry in EXEMPT_ROUTES."""
        routes = {route for route in API.routes if route.split()[0] in ('PATCH', 'PUT')}
        assert {case.route for case in CASES.values()} == routes - set(EXEMPT_ROUTES)

    def test_no_fewer_fields_in_lists(self):
        """126 were found when the test was written. A lower number needs a reason, for example a field that is gone."""
        assert len([case for case in CASES.values() if case.kind.endswith(IN_THE_LIST)]) >= 126

    def test_tables_match_the_app(self):
        """An entry has to go when there is nothing left it is about."""
        assert set(EXEMPT_ROUTES) <= set(API.routes)
        for name in (*EXAMPLES, *SET_BY_SERVER, *ALSO_CHANGED, *LEFT_OUT):
            owner, *path = name.split('.')
            assert API.field(API.classes[owner].schema, path), name
        for route, target in API.targets.items():
            assert API.saved_fields(route) <= {_key(f) for f in target.accepted.values()}, route
        for pattern in KNOWN_ISSUES:
            assert any(re.fullmatch(pattern, case_id) for case_id in CASES), pattern

    def test_every_read_route_answers(self, seeded_server):
        for path, (status, answer) in seeded_server.seeded_answers.items():
            assert status == HTTPStatus.OK, '%s: %s' % (path, answer)

    def test_an_operation_shares_the_facts_of_its_source(self, seeded_server):
        """Else a fact that is damaged by an update would not show in an operation."""
        places = [places for obj, places in seeded_server.objects() if type(obj).__name__ == 'Fact']
        assert any({'facts[]', 'operations[operations-1].source.facts[]'} <= set(p) for p in places)

    def test_every_object_is_named_and_shown_the_same_after_a_restart(self, seeded_server):
        def shown(obj):
            return getattr(obj, 'unique', None), obj.schema and seeded_server.shown(obj)

        objects = [obj for obj, _ in seeded_server.objects()]
        assert [shown(obj) for obj in pickle.loads(pickle.dumps(objects))] == [shown(obj) for obj in objects]
        assert len({type(obj) for obj in objects}) >= 21

    @pytest.mark.parametrize('route', API.targets)
    def test_send_the_object_back_unchanged(self, update, route):
        outcome = update(route)
        assert outcome.status[0] == HTTPStatus.OK, outcome.status
        _check(outcome)

    @pytest.mark.parametrize('route', [route for route, target in API.targets.items() if target.by_criteria])
    def test_find_an_object_by_what_it_shows(self, seeded_server, route):
        seeded_server.run(seeded_server.reset())
        target = API.targets[route]
        url, criteria = seeded_server.run(seeded_server.pick(target))
        shown, _ = seeded_server.run(seeded_server.read(target, url, criteria))
        for criteria in (shown, *({name: value} for name, value in shown.items())):
            status, answer = seeded_server.run(seeded_server.request('GET', url, criteria))
            assert status == HTTPStatus.OK and shown in answer['found'], '%s finds %s' % (criteria, answer)

    @pytest.mark.parametrize('case_id', [pytest.param(case_id, marks=_known_issue(case_id)) for case_id in CASES])
    def test_change_one_value(self, seeded_server, update, case_id):
        case = CASES[case_id]
        schema = API.targets[case.route].schema
        field = API.field(schema, case.path)
        value = ma.missing if case.kind == 'left out' else case.choice
        if value is None and case.kind != 'null':
            value = API.another_example(field, API.example(field, 1))
        item_path = ()
        if case.kind.endswith(IN_THE_LIST):
            item_path = tuple(case.kind[:-len(IN_THE_LIST)].split('.'))
            value = functools.partial(API.change_items, field, item_path)
        outcome = update(case.route, case.path, value, _as_text(value) if case.kind == 'as text' else value, case.kind == 'alone')
        if not case.accepted:
            return _check(outcome, not_stored=outcome.not_stored)
        name = '%s.%s' % (getattr(API.owner(schema), '__name__', ''), '.'.join((*case.path, *item_path)))
        not_stored = [n.split('.', 1)[1] for n in SET_BY_SERVER if (n + '.').startswith(name + '.')]
        if isinstance(field, ma.fields.Nested) and API.collection_of(field.schema):  # the server takes the stored one with that id
            inner = API.owner(field.schema).__name__ + '.'
            set_by_server = {'.'.join((*case.path, n.removeprefix(inner))) for n in SET_BY_SERVER if n.startswith(inner)}
            not_stored += set_by_server.intersection(outcome.not_stored)  # some can have the value that was sent
        if case.path[0] not in API.saved_fields(case.route) and value != API.example(field, 1):
            not_stored = ['.'.join(case.path)]
        own = API.collection_of(schema)
        if own and field.name == API.collections[own].id_property and len(case.path) == 1:
            not_stored = case.path  # the id in the url decides
        if case.kind in ('null', 'left out'):
            not_stored = set(not_stored) & set(outcome.not_stored)
        _check(outcome, not_stored, ALSO_CHANGED.get(name, ()))
        if case.choice is None and case.kind in ('changed', 'alone'):
            assert outcome.status[0] == HTTPStatus.OK, 'EXAMPLES needs a valid value: %s %s' % outcome.status

    @pytest.mark.parametrize('name', [pytest.param(name, marks=pytest.mark.xfail(reason=reason, strict=True))
                                      for name, reason in LEFT_OUT.items()])
    def test_left_out_field(self, seeded_server, update, name):
        """What works with the field has to be tested with it."""
        API.left_out.remove(name)
        try:
            seeded_server.run(seeded_server.seed())
            for route in API.targets:
                _check(update(route))
        finally:
            API.left_out.add(name)
            seeded_server.run(seeded_server.seed())
