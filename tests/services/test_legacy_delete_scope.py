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

"""Tests for legacy deletes (RestService.delete_agent, delete_ability, delete_adversary, delete_operation) made with
a caller's access: the data must name an id, the delete removes only the objects with that id, and only when each
of them matches the caller's access. access=None (the trusted in-process path, e.g. the training plugin deleting
an operation by name) keeps a plain search on the data."""
import os
import uuid

import pytest

from app.objects.c_ability import Ability
from app.objects.c_adversary import Adversary
from app.objects.c_agent import Agent
from app.objects.c_operation import Operation
from app.objects.c_source import Source
from app.objects.secondclass.c_executor import Executor
from app.objects.secondclass.c_fact import Fact, WILDCARD_STRING
from app.objects.secondclass.c_link import Link
from app.objects.secondclass.c_relationship import Relationship
from app.service.rest_svc import RestService
from app.utility.base_world import BaseWorld

A = BaseWorld.Access
RED = dict(access=(A.RED, A.APP))
BLUE = dict(access=(A.BLUE, A.APP))
APP_GROUP = dict(access=(A.APP, A.APP))   # an access that names APP twice


def _agent(object_id, name):
    return Agent(paw=object_id, host=name, sleep_min=1, sleep_max=2, watchdog=0)


def _ability(object_id, tactic):
    # ability names are made unique when stored, so the shared field here is the tactic
    return Ability(ability_id=object_id, name='n-' + object_id, tactic=tactic,
                   executors=[Executor(name='sh', platform='linux', command='whoami')])


def _adversary(object_id, name):
    return Adversary(adversary_id=object_id, name=name, description='', atomic_ordering=[])


def _operation(object_id, name):
    return Operation(id=object_id, name=name, agents=[], adversary=None, state='finished')


# ram key -> (id field, a field the data may name instead of the id, RestService method, factory)
KINDS = {
    'agents': ('paw', 'host', 'delete_agent', _agent),
    'abilities': ('ability_id', 'tactic', 'delete_ability', _ability),
    'adversaries': ('adversary_id', 'name', 'delete_adversary', _adversary),
    'operations': ('id', 'name', 'delete_operation', _operation),
}


@pytest.fixture
async def rest(init_base_world, data_svc, file_svc, knowledge_svc):
    svc = RestService()
    svc.add_service('data_svc', data_svc)
    svc.add_service('knowledge_svc', knowledge_svc)
    svc.add_service('file_svc', file_svc)
    yield svc


async def _store(data_svc, ram_key, access, label=None):
    object_id = '%s-%s' % (ram_key, uuid.uuid4().hex[:8])
    obj = KINDS[ram_key][3](object_id, label or 'n-' + object_id)
    obj.access = access
    await data_svc.store(obj)
    return object_id


async def _present(data_svc, ram_key, object_ids):
    id_field = KINDS[ram_key][0]
    return {i for i in object_ids if await data_svc.locate(ram_key, match={id_field: i})}


async def _delete(rest, ram_key, data, access):
    return await getattr(rest, KINDS[ram_key][2])(data, access)


async def _cleanup(data_svc, ram_key, object_ids):
    for i in object_ids:
        await data_svc.remove(ram_key, {KINDS[ram_key][0]: i})


@pytest.mark.parametrize('ram_key', list(KINDS))
async def test_delete_removes_only_the_named_object(rest, data_svc, ram_key):
    id_field = KINDS[ram_key][0]
    stored = {acc: await _store(data_svc, ram_key, acc) for acc in (A.APP, A.RED, A.BLUE)}
    try:
        # an id that names nothing removes nothing, whatever the caller's groups
        for access in (APP_GROUP, RED, BLUE):
            assert await _delete(rest, ram_key, {id_field: 'does-not-exist'}, access) == 'Delete action completed'
            assert await _present(data_svc, ram_key, stored.values()) == set(stored.values())
        # an id with another access is not removed
        await _delete(rest, ram_key, {id_field: stored[A.BLUE]}, RED)
        await _delete(rest, ram_key, {id_field: stored[A.RED]}, APP_GROUP)
        assert await _present(data_svc, ram_key, stored.values()) == set(stored.values())
        # the owner removes its own object, and only that one
        await _delete(rest, ram_key, {id_field: stored[A.RED]}, RED)
        assert await _present(data_svc, ram_key, stored.values()) == {stored[A.APP], stored[A.BLUE]}
        await _delete(rest, ram_key, {id_field: stored[A.APP]}, APP_GROUP)
        assert await _present(data_svc, ram_key, stored.values()) == {stored[A.BLUE]}
    finally:
        await _cleanup(data_svc, ram_key, stored.values())


@pytest.mark.parametrize('ram_key', list(KINDS))
async def test_delete_with_access_needs_an_id(rest, data_svc, ram_key):
    _, other_field, _, _ = KINDS[ram_key]
    label = 'shared-%s' % uuid.uuid4().hex[:8]
    own = [await _store(data_svc, ram_key, A.RED, label=label) for _ in range(2)]
    try:
        for data in ({other_field: label}, {}, {'access': 'red'}):
            await _delete(rest, ram_key, data, RED)
            assert await _present(data_svc, ram_key, own) == set(own)
        # the trusted in-process path still deletes by any field
        await _delete(rest, ram_key, {other_field: label}, None)
        assert await _present(data_svc, ram_key, own) == set()
    finally:
        await _cleanup(data_svc, ram_key, own)


def _write(path, text='x'):
    with open(path, 'w') as f:
        f.write(text)


@pytest.mark.parametrize('access', [RED, None], ids=['caller-access', 'trusted'])
async def test_delete_operation_removes_only_its_own_files_and_source(rest, data_svc, access):
    """An operation's results are the files named by its own link ids; a source with the operation's id is the
    operation's only when it has the operation's access."""
    created_facts_dir = not os.path.isdir('data/facts')
    os.makedirs('data/facts', exist_ok=True)
    os.makedirs('data/results', exist_ok=True)
    ability = _ability('ab-%s' % uuid.uuid4().hex[:8], 'collection')
    other_link_id = str(uuid.uuid4())
    op_id = other_link_id.split('-')[0][-1]           # a one-character id found in the other result's name
    own_link = Link(command='', paw='p', ability=ability, executor=next(iter(ability.executors)),
                    id=str(uuid.uuid4()))
    op = Operation(id=op_id, name='op-%s' % uuid.uuid4().hex[:8], agents=[], adversary=None, access=A.RED)
    op.add_link(own_link)
    await data_svc.store(op)
    other_source = Source(id=op_id, name='blue-source', facts=[])
    other_source.access = A.BLUE
    await data_svc.store(other_source)
    files = dict(own_result='data/results/%s' % own_link.id, other_result='data/results/%s' % other_link_id,
                 own_facts='data/facts/%s.yml' % op_id, other_facts='data/facts/x%sx.yml' % op_id)
    for path in files.values():
        _write(path)
    try:
        await rest.delete_operation(dict(id=op_id), access)
        assert not await data_svc.locate('operations', match=dict(id=op_id))
        assert {k for k, path in files.items() if os.path.exists(path)} == {'other_result', 'other_facts'}
        assert await data_svc.locate('sources', match=dict(id=op_id)) == [other_source]
    finally:
        for path in files.values():
            if os.path.exists(path):
                os.remove(path)
        if created_facts_dir and not os.listdir('data/facts'):
            os.rmdir('data/facts')
        await data_svc.remove('operations', dict(id=op_id))
        await data_svc.remove('sources', dict(id=op_id))


async def test_delete_removes_the_file_of_its_own_type(rest, data_svc):
    """An ability and an adversary may share an id; deleting one removes its own file, not the other's."""
    os.makedirs('data/abilities/collection', exist_ok=True)
    for ram_key, other_key in (('abilities', 'adversaries'), ('adversaries', 'abilities')):
        shared = 'shared-%s' % uuid.uuid4().hex[:8]
        paths = dict(abilities='data/abilities/collection/%s.yml' % shared,
                     adversaries='data/adversaries/%s.yml' % shared)
        own = KINDS[ram_key][3](shared, 'collection' if ram_key == 'abilities' else 'own')
        own.access = A.RED
        other = KINDS[other_key][3](shared, 'collection' if other_key == 'abilities' else 'other')
        other.access = A.BLUE
        for obj in (own, other):
            await data_svc.store(obj)
        for path in paths.values():
            _write(path, '[]\n')
        try:
            await _delete(rest, ram_key, {KINDS[ram_key][0]: shared}, RED)
            assert not await _present(data_svc, ram_key, [shared])
            assert await _present(data_svc, other_key, [shared]) == {shared}
            assert (os.path.exists(paths[ram_key]), os.path.exists(paths[other_key])) == (False, True), ram_key
        finally:
            for path in paths.values():
                if os.path.exists(path):
                    os.remove(path)
            await _cleanup(data_svc, ram_key, [shared])
            await _cleanup(data_svc, other_key, [shared])


@pytest.mark.parametrize('own_source', [False, True], ids=['no-source', 'source-with-its-id'])
@pytest.mark.parametrize('access', [RED, None], ids=['caller-access', 'trusted'])
async def test_delete_operation_removes_only_its_own_facts(rest, data_svc, knowledge_svc, fire_event_mock, access, own_source):
    """Its facts and relationships are those with its id and its team, or with no team as earlier versions saved them.
    What was added without an operation, or belongs to another team or operation, stays."""
    op_id = await _store(data_svc, 'operations', A.RED)
    if own_source:
        source = Source(id=op_id, name='own', facts=[])
        source.access = A.RED
        await data_svc.store(source)
    items = {}
    for name, source, team in (('without a team', op_id, A.APP), ('of the team', op_id, A.RED), ('of the other team', op_id, A.BLUE),
                               ('of no operation', WILDCARD_STRING, A.RED), ('of another operation', 'another', A.RED)):
        fact = Fact(trait=name, value='value', source=source)
        relationship = Relationship(source=fact, edge=name, origin=source)
        fact.access = relationship.access = team
        await knowledge_svc.add_fact(fact)
        await knowledge_svc.add_relationship(relationship)
        items[name] = fact, relationship
    try:
        await rest.delete_operation(dict(id=op_id), access)
        kept = {'of the other team', 'of no operation', 'of another operation'}
        assert {fact.trait for fact in await knowledge_svc.get_facts(None)} & set(items) == kept
        assert {relationship.edge for relationship in await knowledge_svc.get_relationships(None)} & set(items) == kept
    finally:
        for fact, relationship in items.values():
            await knowledge_svc.delete_fact(dict(_knowledge_id=fact._knowledge_id))
            await knowledge_svc.delete_relationship(dict(_knowledge_id=relationship._knowledge_id))
