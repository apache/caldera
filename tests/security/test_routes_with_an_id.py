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

"""Asks each v2 route that reads for the objects of every owner, by id and as a list. A team gets its own objects and the
shared ones, and cannot change those of the other team. It changes and deletes its own ones, and only these. And asks each
route that can choose the fields of its answer for every choice: a team never gets more than without one. And asks each
list for the order of every field.

The routes come from the app and the kinds of objects from the data service, so a new one is tested without a change here.
"""

import base64
import copy
import inspect
import itertools
import json
import pkgutil
import re
from http import HTTPStatus
from importlib import import_module
from unittest import mock

import pytest

import app.objects
from app.api.v2 import make_app
from app.objects.c_ability import Ability
from app.objects.c_adversary import Adversary
from app.objects.c_obfuscator import Obfuscator
from app.objects.c_operation import Operation
from app.objects.c_planner import Planner
from app.objects.c_source import Source
from app.objects.interfaces.i_object import FirstClassObjectInterface
from app.objects.secondclass.c_executor import Executor
from app.objects.secondclass.c_fact import Fact
from app.objects.secondclass.c_link import Link
from app.objects.secondclass.c_relationship import Relationship
from app.objects.secondclass.c_variation import Variation
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld
from tests.stopped_clock import stopped_clock
from tests.wrong_kinds import EXAMPLES, STORED, make_example

Access = BaseWorld.Access
KEYS = {Access.RED: {'KEY': 'ADMIN123'}, Access.BLUE: {'KEY': 'BLUEADMIN123'}}
OWNERS = (Access.RED, Access.BLUE, Access.HIDDEN, Access.APP)
REFUSED = (HTTPStatus.FORBIDDEN, HTTPStatus.NOT_FOUND, HTTPStatus.UNPROCESSABLE_ENTITY)  # the last one: a body with required fields
PARAMETER = r'{(\w+)(?::(?:[^{}]|{[^{}]*})*)?}'
ALL_ROUTES = {(route.method, route.resource.canonical) for route in make_app(mock.MagicMock()).router.routes()}
ROUTES = sorted(path for method, path in ALL_ROUTES if method == 'GET')
CHANGES = sorted((method, path) for method, path in ALL_ROUTES if method in ('PUT', 'PATCH', 'DELETE') and re.search(PARAMETER, path))
WITH_ID = sorted((method, path) for method, path in ALL_ROUTES if method not in ('GET', 'HEAD') and re.search(PARAMETER, path))
NO_OWNER = {'payloads', 'plugins'}  # Files and parts of the server: test_payloads_api.py and test_plugins_api.py ask for them.
FILTERS = ('include', 'exclude')


def _filter_routes(filters=FILTERS):
    """The routes that take the names of fields to show or to leave out, each with the fields of its objects."""
    return {(route.method, route.resource.canonical): set(route.handler.__self__.schema().fields)
            for route in make_app(mock.MagicMock()).router.routes() if route.method != 'HEAD'
            for schema in getattr(route.handler, '__schemas__', []) if schema['location'] == 'querystring'
            if set(filters) <= set(schema['schema'].fields)}


def _values(part, path=()):
    """Every value in an answer with its place, and how long each list is."""
    if isinstance(part, dict):
        return {value for name, item in part.items() for value in _values(item, (*path, name))}
    if isinstance(part, list):
        return {(path, 'length', len(part))}.union(*(_values(item, path) for item in part))
    return {(path, 'value', repr(part))}


def _store(ram, owner):
    """One object of each kind for an owner, with the id `id-of-<owner>` and a text of the owner -> {kind: the kinds}."""
    for module in pkgutil.iter_modules(app.objects.__path__):
        import_module('app.objects.%s' % module.name)
    object_id, text = 'id-of-%s' % owner.name, 'text of %s' % owner.name
    executor = Executor('sh', 'linux', command=text, variations=[Variation(text, text)])
    # The operation of a team has a link for the paw of the agent of each team.
    links = [Link(command=base64.b64encode(text.encode()).decode(), paw='id-of-%s' % agent.name, host='host-of-%s' % agent.name,
                  id=object_id if agent == owner else '%s-%s' % (object_id, agent.name), executor=executor,
                  ability=Ability(ability_id=object_id, name=text)) for agent in (KEYS if owner in KEYS else [owner])]
    # And each operation has a link of a deleted agent on the host of every owner.
    links += [Link(command='', paw='deleted', host='host-of-%s' % host.name, id='%s-on-%s' % (object_id, host.name), executor=executor,
                   ability=Ability(ability_id=object_id, name=text)) for host in OWNERS]
    for cls in FirstClassObjectInterface.__subclasses__():
        if not cls.__module__.startswith('app.objects.'):
            continue
        parameters = inspect.signature(cls).parameters
        named = '%d %s' % (OWNERS.index(owner), text)  # So the objects have another order by name than by id.
        values = dict(name=named, description=named, username=text, host='host-of-%s' % owner.name, host_ip_addrs=[text],
                      executors=[executor] if cls.__name__ == 'Ability' else ['sh'])
        id_name = next(name for name in ('id', '%s_id' % cls.__name__.lower(), 'paw', 'name') if name in parameters)
        values[id_name] = object_id
        values.update({name: None for name, parameter in parameters.items() if name not in values and
                       parameter.default is parameter.empty and parameter.kind is not parameter.VAR_KEYWORD})
        made = type(cls.__name__, (cls,), dict.fromkeys(cls.__abstractmethods__)) if inspect.isabstract(cls) else cls
        obj = made(**{name: value for name, value in values.items() if name in parameters})
        obj.access = owner
        if cls.__name__ == 'Operation':
            obj.adversary, obj.planner, obj.chain = Adversary(name=text), Planner('planner', text), links
            obj.set_start_details()
            obj.finish = obj.get_current_timestamp()
        obj.store(ram)


@pytest.fixture
async def ask(api_v2_client, monkeypatch):
    ram, knowledge_svc = BaseService.get_service('data_svc').ram, BaseService.get_service('knowledge_svc')
    monkeypatch.setattr(BaseService.get_service('event_svc'), 'fire_event', mock.AsyncMock())  # nobody listens here
    for owner in OWNERS:
        _store(ram, owner)
        object_id = 'id-of-%s' % owner.name
        fact = Fact('trait', 'text of %s' % owner.name, source=object_id)
        relationship = Relationship(source=fact, edge='edge', target=fact, origin=object_id)
        fact.access = relationship.access = owner
        await knowledge_svc.add_fact(fact)
        await knowledge_svc.add_relationship(relationship)
    assert len(ram) >= 11 and all(len(objects) >= len(OWNERS) for objects in ram.values())

    async def ask(team, route, owner, method='GET', body=None, **filters):
        path = re.sub(PARAMETER, 'id-of-%s' % owner.name, route)
        response = await api_v2_client.request(method, '/api/v2' + path, headers=KEYS[team], json=body or {}, params=filters)
        return response.status, await response.text()

    with stopped_clock():  # the answers are compared with each other
        yield ask


async def test_a_team_gets_what_it_can_use(ask):
    shown = set()
    for team in KEYS:
        for route in ROUTES:
            for asked in OWNERS:
                status, answer = await ask(team, route, asked)
                assert status < 500, (team, route, asked)
                for owner in OWNERS:
                    if 'text of %s' % owner.name in answer:
                        assert owner in (team, Access.APP), (team, route, asked, owner)
                        shown.add((route, team, owner))
    # these show what belongs to the own team and to everyone
    assert len({route for route, _, _ in shown}) >= 26 and len(ROUTES) >= 39
    assert len(shown) == len({route for route, _, _ in shown}) * 4


async def test_the_choice_of_fields_shows_nothing_more(ask):
    """Whoever leaves out a field gets the rest as it is without that choice. So nothing in an answer may depend on a field
    that the caller can take away."""
    routes, chosen = _filter_routes(), set()
    for (method, route), fields in routes.items():
        for team in KEYS:
            for owner in KEYS if re.search(PARAMETER, route) else [team]:
                status, answer = await ask(team, route, owner, method)
                assert status < 500, (method, route, owner)
                whole = json.loads(answer)
                shown = whole if isinstance(whole, dict) else whole[0] if whole else {}
                for field in sorted(fields.union(shown)):
                    for name in FILTERS:
                        filtered_status, filtered = await ask(team, route, owner, method, **{name: field})
                        more = _values(json.loads(filtered)) - _values(whole)
                        assert (filtered_status, more) == (status, set()), (team, method, route, owner, name, field)
                        if len(filtered) < len(answer):
                            chosen.add((method, route, name))
    # 11 routes take the choice and do not follow it.
    assert len(routes) >= 32 and len(chosen) >= 21 * len(FILTERS), (len(routes), chosen)


async def test_a_list_has_the_order_asked_for(ask):
    """By each field that is a text. The objects have another order by name than by id."""
    routes, ordered = _filter_routes((*FILTERS, 'sort')), set()
    for method, route in routes:
        whole = json.loads((await ask(Access.RED, route, Access.RED, method))[1])
        fields = whole[0] if whole and isinstance(whole, list) else ()
        for field in [name for name in fields if all(isinstance(item[name], str) for item in whole)]:
            answer = json.loads((await ask(Access.RED, route, Access.RED, method, sort=field))[1])
            if answer != whole:
                assert [item[field] for item in answer] == sorted(item[field] for item in whole), (method, route, field)
                ordered.add((method, route))
    # The other lists take the choice and do not follow it: facts, relationships and the links of an operation.
    assert len(routes) >= 17 and len(ordered) >= 11, (len(routes), ordered)


async def test_a_change_for_the_other_team_is_refused(ask):
    """The answer names the reason, it is no error of the server, and nothing changes."""
    def stored():
        return {kind: [(obj.unique, obj.access, obj.schema and str(obj.display)) for obj in objects]
                for kind, objects in BaseService.get_service('data_svc').ram.items()}

    before = stored()
    for team, other in (KEYS, reversed(KEYS)):
        for method, route in CHANGES:
            status, answer = await ask(team, route, other, method)
            assert status in REFUSED, (team, method, route, status, answer)
    assert stored() == before
    assert len(CHANGES) >= 20


@pytest.fixture
def work(ask, monkeypatch, tmp_path):
    """The agent of each team is in the operation of its team and has a command that no operation has. The files are in a
    folder of their own."""
    monkeypatch.chdir(tmp_path)
    ram = BaseService.get_service('data_svc').ram
    obfuscator = Obfuscator(EXAMPLES['OperationSchema', 'obfuscator'], '', 'app.obfuscators.plain_text')
    obfuscator.access = Access.APP
    obfuscator.store(ram)
    for kind in ram:
        (tmp_path / 'data' / kind).mkdir(parents=True)
    for team in KEYS:
        [agent], [operation], [schedule] = ([obj for obj in ram[kind] if obj.access == team] for kind in ('agents', 'operations', 'schedules'))
        operation.agents, agent.platform = [agent], EXAMPLES['ExecutorSchema', 'platform']
        parts = dict(source=Source('name'), planner=Planner('name', module='module', description='text'), group='', autonomous=0)
        schedule.task = Operation('name', Adversary(name='name'), **parts)
        for name, value in parts.items():
            setattr(operation, name, value)
        agent.links = [copy.copy(link) for link in operation.chain if link.id == 'id-of-%s' % team.name]
        assert len(agent.links) == 1


async def test_a_team_changes_and_deletes_what_is_its_own(ask, work):
    """Each team asks every route that changes the object with an id, with a valid body: for the object of the other
    team and for a hidden one, which is refused, and then for its own, which is done. Nothing changes that belongs to somebody else."""
    def stored():
        return {(kind, obj.unique): (obj.access, str(obj.display)) for kind, objects in BaseService.get_service('data_svc').ram.items()
                for obj in objects if obj.schema}

    def body(method, route, owner):
        text = re.sub(r'"(\w+)": "\1"', r'"\1": "%s-of-%s"' % (method, owner.name), json.dumps(examples.get((method, route), {})))
        return json.loads(text.replace(STORED, 'id-of-%s' % owner.name))

    examples = {(route.method, route.resource.canonical): make_example(schema['schema'])
                for route in make_app(mock.MagicMock()).router.routes()
                for schema in getattr(route.handler, '__schemas__', []) if schema['location'] == 'json'}
    # A link is changed before its result is judged. Sources are deleted before operations: an operation takes its own with it.
    order = ('POST', 'PATCH', 'PUT', 'DELETE')
    routes = sorted((item for item in reversed(WITH_ID) if item[1].split('/')[1] not in NO_OWNER), key=lambda item: order.index(item[0]))
    asks = [(team, owner) for team, owner in itertools.product(KEYS, OWNERS) if owner not in (team, Access.APP)] + [(team, team) for team in KEYS]
    unchanged = set()
    for (method, route), (team, owner) in itertools.product(routes, asks):
        before = stored()
        status, answer = await ask(team, route, owner, method, body(method, route, owner))
        after = stored()
        changed = {key: value[0] for key, value in before.items() if after.get(key) != value}
        if owner != team:
            assert status in (HTTPStatus.FORBIDDEN, HTTPStatus.NOT_FOUND) and after == before, (team, method, route, owner, status, answer)
            continue
        assert status == (HTTPStatus.NO_CONTENT if method == 'DELETE' else HTTPStatus.OK), (team, method, route, answer)
        assert set(changed.values()) <= {team}, (team, method, route, changed)
        assert method != 'DELETE' or [key[0] for key in changed if key not in after] == [route.split('/')[1]], (team, route, changed)
        unchanged.update([(method, route)] if not changed else [])
    assert {method for method, _ in unchanged} <= {'POST'} and len(unchanged) <= 2, 'only a report of an operation is asked for without a change'
    assert len(routes) >= 28 and NO_OWNER < {route.split('/')[1] for _, route in WITH_ID}
