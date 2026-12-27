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

"""Tests for saves of the rest service (persist_ability, persist_adversary, persist_source,
persist_objective) of an object that is already stored: the stored object must match the caller's access, or the
caller is refused before anything changes in memory or on disk. In-process callers pass their access as a list
(an operation saving its own source, the gameboard and compass plugins); that form keeps working."""
import glob
import os
import uuid
from unittest.mock import AsyncMock

import marshmallow as ma
import pytest
from aiohttp import web

from app.objects.c_agent import Agent
from app.objects.c_objective import Objective
from app.objects.c_operation import Operation
from app.objects.c_source import Source
from app.objects.secondclass.c_goal import Goal
from app.service.rest_svc import RestService
from app.utility.base_world import BaseWorld

A = BaseWorld.Access
RED = dict(access=(A.RED, A.APP))
BLUE = dict(access=(A.BLUE, A.APP))


def _ability(item_id, name):
    return dict(id=item_id, name=name, tactic='collection', technique=dict(attack_id='T1', name='t'),
                platforms=dict(linux=dict(sh=dict(command='echo %s' % name))))


def _adversary(item_id, name):
    return dict(id=item_id, name=name, description='d', atomic_ordering=[])


def _source(item_id, name):
    return dict(id=item_id, name=name, facts=[dict(trait='t', value=name)])


def _objective(item_id, name):
    return dict(id=item_id, name=name, description='d', goals=[])


# ram key -> (id field, persist method, item factory)
KINDS = {
    'abilities': ('ability_id', 'persist_ability', _ability),
    'adversaries': ('adversary_id', 'persist_adversary', _adversary),
    'sources': ('id', 'persist_source', _source),
    'objectives': ('id', 'persist_objective', _objective),
}


@pytest.fixture
async def rest(init_base_world, data_svc, file_svc):
    svc = RestService()
    svc.add_service('data_svc', data_svc)
    svc.add_service('file_svc', file_svc)
    if not await data_svc.locate('objectives', match=dict(name='default')):
        await data_svc.store(Objective(id=str(uuid.uuid4()), name='default', goals=[Goal()]))
    created = []
    yield svc, created
    for item_id in created:
        for path in glob.glob('data/**/%s.yml' % item_id, recursive=True):
            os.remove(path)
        for ram_key, (id_field, _, _) in KINDS.items():
            await data_svc.remove(ram_key, {id_field: item_id})


async def _save(svc, ram_key, access, *items):
    method = getattr(svc, KINDS[ram_key][1])
    return await method(access, dict(bulk=list(items)) if len(items) > 1 else items[0])


async def _stored(svc, ram_key, item_id):
    found = await svc.get_service('data_svc').locate(ram_key, match={KINDS[ram_key][0]: item_id})
    return found[0] if found else None


def _file(item_id):
    paths = glob.glob('data/**/%s.yml' % item_id, recursive=True)
    if not paths:
        return None
    with open(paths[0]) as f:
        return f.read()


@pytest.mark.parametrize('ram_key', list(KINDS))
async def test_save_of_a_stored_object_needs_matching_access(rest, ram_key):
    svc, created = rest
    factory = KINDS[ram_key][2]
    item_id = '%s-%s' % (ram_key, uuid.uuid4().hex[:8])
    created.append(item_id)
    await _save(svc, ram_key, BLUE, factory(item_id, 'blue-original'))
    stored, on_disk = await _stored(svc, ram_key, item_id), _file(item_id)
    assert stored.access == A.BLUE and on_disk

    # another access: 403, and the stored object and its file are unchanged
    with pytest.raises(web.HTTPForbidden):
        await _save(svc, ram_key, RED, factory(item_id, 'red-update'))
    assert await _stored(svc, ram_key, item_id) is stored
    assert (stored.name, stored.access) == ('blue-original', A.BLUE)
    assert _file(item_id) == on_disk

    # a bulk save naming it changes nothing, including the items before it
    new_id = '%s-%s' % (ram_key, uuid.uuid4().hex[:8])
    created.append(new_id)
    with pytest.raises(web.HTTPForbidden):
        await _save(svc, ram_key, RED, factory(new_id, 'red-new'), factory(item_id, 'red-update'))
    assert await _stored(svc, ram_key, new_id) is None and _file(new_id) is None
    assert _file(item_id) == on_disk

    # the owner updates it, with its access as a tuple (HTTP) or as a list (in-process callers)
    await _save(svc, ram_key, BLUE, factory(item_id, 'blue-update'))
    assert (await _stored(svc, ram_key, item_id)).name == 'blue-update'
    await _save(svc, ram_key, dict(access=[A.BLUE]), factory(item_id, 'blue-list-update'))
    updated = await _stored(svc, ram_key, item_id)
    assert (updated.name, updated.access) == ('blue-list-update', A.BLUE)

    # the trusted in-process path (access=None) is not checked
    await _save(svc, ram_key, None, factory(item_id, 'trusted-update'))
    assert (await _stored(svc, ram_key, item_id)).name == 'trusted-update'


async def test_every_save_is_in_the_table():
    assert {method for _, method, _ in KINDS.values()} == {name for name in dir(RestService) if name.startswith('persist_')}


@pytest.mark.parametrize('ram_key', list(KINDS))
async def test_access_is_checked_before_anything_else(rest, ram_key):
    """A caller without access gets the same answer whatever it sends, so the answer tells nothing about the stored object."""
    svc, created = rest
    item_id = '%s-%s' % (ram_key, uuid.uuid4().hex[:8])
    created.append(item_id)
    item = KINDS[ram_key][2](item_id, 'blue-original')
    await _save(svc, ram_key, BLUE, item)
    stored, on_disk = await _stored(svc, ram_key, item_id), _file(item_id)
    if ram_key == 'objectives':
        stored.limits = None  # They could not be read, so the owner has to send new ones.
        with pytest.raises(ma.ValidationError):
            await _save(svc, ram_key, BLUE, KINDS[ram_key][2](item_id, 'blue-update'))
    fields = {*item, *stored.schema.fields} - {'id'}
    assert len(fields) >= 5
    for sent in (dict(id=item_id), *(dict(KINDS[ram_key][2](item_id, 'red'), **{field: wrong}) for field in fields for wrong in (5, None, 'x', [5]))):
        with pytest.raises(web.HTTPForbidden):
            await _save(svc, ram_key, RED, sent)
    assert await _stored(svc, ram_key, item_id) is stored
    assert (stored.name, _file(item_id)) == ('blue-original', on_disk)


async def test_operation_saves_its_own_source(rest, data_svc):
    svc, created = rest
    services = dict(data_svc=data_svc, rest_svc=svc, file_svc=svc.get_service('file_svc'),
                    event_svc=AsyncMock())
    name = 'op-%s' % uuid.uuid4().hex[:8]
    other = '%s-other' % name
    created.append(other)
    await svc.persist_source(BLUE, _source(other, name))     # another team's source with the operation's name
    other_file = _file(other)

    op = Operation(name=name, agents=[], adversary=None, access=A.RED)
    await op._save_new_source(services)
    own = [s for s in await data_svc.locate('sources', match=dict(name=name)) if s.id != other]
    created.extend(s.id for s in own)
    assert len(own) == 1 and own[0].access == A.RED
    blue = await _stored(svc, 'sources', other)
    assert (blue.access, [f.value for f in blue.facts]) == (A.BLUE, [name])
    assert _file(other) == other_file

    # a later save of the same operation updates its own source
    await op._save_new_source(services)
    again = [s for s in await data_svc.locate('sources', match=dict(name=name)) if s.id != other]
    assert [s.id for s in again] == [own[0].id]



async def test_operation_keeps_the_source_it_was_started_with(rest, data_svc):
    """An operation may have the same name as the source it was started with. That source must not be overwritten."""
    svc, created = rest
    name = 'lab-%s' % uuid.uuid4().hex[:8]
    created.append(name)
    await svc.persist_source(RED, _source(name, name))
    seed, seed_file = await _stored(svc, 'sources', name), _file(name)
    before = seed.display

    op = Operation(name=name, agents=[], adversary=None, access=A.RED, source=seed)
    await op._save_new_source(dict(data_svc=data_svc, rest_svc=svc))
    saved = [s.id for s in await data_svc.locate('sources', match=dict(name=name)) if s.id != name]
    created.extend(saved)
    assert len(saved) == 1
    assert (await _stored(svc, 'sources', name)).display == before
    assert _file(name) == seed_file


@pytest.mark.parametrize('kind', ['operations', 'agents'])
async def test_new_source_with_the_id_of_another_object(rest, data_svc, kind):
    """Facts name an operation, agent or fact source by its id, so a new fact source needs another one."""
    svc, created = rest
    item_id = '%s-%s' % (kind, uuid.uuid4().hex[:8])
    created.append(item_id)
    obj = Operation(id=item_id, name='o', access=A.BLUE) if kind == 'operations' else Agent(paw=item_id, group='blue')
    await data_svc.store(obj)
    other_id = 'sources-%s' % uuid.uuid4().hex[:8]
    created.append(other_id)
    try:
        with pytest.raises(web.HTTPBadRequest):
            await _save(svc, 'sources', RED, _source(other_id, 'red-new'), _source(item_id, 'red-new'))
        for source_id in (other_id, item_id):
            assert await _stored(svc, 'sources', source_id) is None and _file(source_id) is None
        # one of a saved state can still be changed
        await data_svc.store(Source(id=item_id, name='saved', facts=[]))
        await _save(svc, 'sources', RED, _source(item_id, 'changed'))
        assert (await _stored(svc, 'sources', item_id)).name == 'changed'
    finally:
        data_svc.ram[kind].remove(obj)
