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

"""Tests for the ids of legacy saves and deletes (PUT and DELETE /api/rest for abilities, adversaries, sources and
objectives).
An object's id is also its file name, so a legacy save accepts letters, digits, '-' and '_' only and answers 400
for any other id before anything is written. Saves and deletes use only the files of the object's own type."""
import os
import uuid
from http import HTTPStatus

import pytest
from aiohttp import web

from app.objects.c_adversary import Adversary
from app.objects.c_objective import Objective
from app.objects.c_operation import Operation
from app.objects.c_source import Source
from app.objects.secondclass.c_goal import Goal
from app.service.rest_svc import RestService
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld
from app.utility.config_util import MAX_NAME_BYTES

A = BaseWorld.Access
RED = dict(access=(A.RED, A.APP))


def _adversary(item_id):
    return dict(id=item_id, name='n', description='d', atomic_ordering=[])


def _source(item_id):
    return dict(id=item_id, name='n', facts=[])


def _objective(item_id):
    return dict(id=item_id, name='n', description='d', goals=[])


def _ability(item_id, tactic='collection'):
    return dict(id=item_id, name='n', tactic=tactic, technique=dict(attack_id='T1', name='t'),
                platforms=dict(linux=dict(sh=dict(command='whoami'))))


# ram key -> (persist method, item factory, id field in memory)
KINDS = {
    'adversaries': ('persist_adversary', _adversary, 'adversary_id'),
    'sources': ('persist_source', _source, 'id'),
    'objectives': ('persist_objective', _objective, 'id'),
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
    for path in created:
        if os.path.exists(path):
            os.remove(path)


def _refused_ids(stem):
    return ['%s.yml' % stem, '%s x' % stem, '%s\n' % stem, '%sä' % stem, 5, True, ['x'], stem.ljust(MAX_NAME_BYTES, 'x')]


@pytest.mark.parametrize('ram_key', list(KINDS))
@pytest.mark.parametrize('access', [RED, dict(access=[A.RED])])   # HTTP form and in-process form
async def test_save_refuses_an_id_with_other_characters(rest, ram_key, access):
    svc, created = rest
    method, factory, id_field = KINDS[ram_key]
    stem = 'zz_%s' % uuid.uuid4().hex[:8]
    before = sorted(os.listdir(os.path.join('data', ram_key)))
    for refused in _refused_ids(stem):
        with pytest.raises(web.HTTPBadRequest):
            await getattr(svc, method)(access, factory(refused))
        assert not await svc.get_service('data_svc').locate(ram_key, match={id_field: refused})
    assert sorted(os.listdir(os.path.join('data', ram_key))) == before

    # a bulk save with one refused id writes none of its items, including an accepted one before it
    good = '%s-%s' % (ram_key, uuid.uuid4().hex[:8])
    good_file = os.path.join('data', ram_key, '%s.yml' % good)
    created.append(good_file)
    with pytest.raises(web.HTTPBadRequest):
        await getattr(svc, method)(access, dict(bulk=[factory(good), factory('%s.x' % stem)]))
    assert not os.path.exists(good_file)
    assert not await svc.get_service('data_svc').locate(ram_key, match={id_field: good})

    # an accepted id and no id still save
    await getattr(svc, method)(access, factory(good))
    assert os.path.exists(good_file)
    before = {getattr(o, id_field) for o in await svc.get_service('data_svc').locate(ram_key)}
    await getattr(svc, method)(access, factory(''))
    new = {getattr(o, id_field) for o in await svc.get_service('data_svc').locate(ram_key)} - before
    assert len(new) == 1
    created.append(os.path.join('data', ram_key, '%s.yml' % new.pop()))
    assert os.path.exists(created[-1])


@pytest.mark.parametrize('ram_key', list(KINDS))
async def test_save_refuses_the_id_of_a_stored_object_that_no_file_can_have(rest, ram_key):
    svc, _ = rest
    method, factory, id_field = KINDS[ram_key]
    cls = dict(adversaries=Adversary, sources=Source, objectives=Objective)[ram_key]
    stored = await svc.get_service('data_svc').store(cls(**{id_field: 'x' * MAX_NAME_BYTES}, name='stored'))
    with pytest.raises(web.HTTPBadRequest):
        await getattr(svc, method)(RED, factory('x' * MAX_NAME_BYTES))
    assert stored.name == 'stored'


@pytest.mark.parametrize('ram_key', list(KINDS))
async def test_save_uses_only_its_own_types_files(rest, ram_key):
    # a file of another type with the same name is not this type's object: a new file is made instead
    svc, created = rest
    method, factory, _ = KINDS[ram_key]
    item_id = 'zz-%s' % uuid.uuid4().hex[:8]
    others = [k for k in KINDS if k != ram_key]
    for other in others:
        path = os.path.join('data', other, '%s.yml' % item_id)
        created.append(path)
        with open(path, 'w') as f:
            f.write('keep: me\n')
    own = os.path.join('data', ram_key, '%s.yml' % item_id)
    created.append(own)
    await getattr(svc, method)(RED, factory(item_id))
    assert os.path.exists(own)
    for other in others:
        with open(os.path.join('data', other, '%s.yml' % item_id)) as f:
            assert f.read() == 'keep: me\n'


def _listing(folder):
    return sorted(os.listdir(folder)) if os.path.isdir(folder) else []


async def test_ability_save_refuses_an_id_with_other_characters(rest):
    """An ability's id is also its file name: a save of an id with other characters answers 400 and writes no file,
    as for adversaries, sources and objectives. The same id without them still saves."""
    svc, created = rest
    data_svc = svc.get_service('data_svc')
    stem = 'zz_%s' % uuid.uuid4().hex[:8]
    folder = os.path.join('data', 'abilities', 'collection')
    accepted = os.path.join(folder, '%s.yml' % stem)
    created.extend([os.path.join(folder, '%s\n.yml' % stem), accepted])
    before = _listing(folder)
    for refused in _refused_ids(stem):
        with pytest.raises(web.HTTPBadRequest):
            await svc.persist_ability(RED, _ability(refused))
        assert not await data_svc.locate('abilities', match=dict(ability_id=refused))
    with pytest.raises(web.HTTPBadRequest):
        await svc.persist_ability(RED, dict(bulk=[_ability(stem), _ability('%s.x' % stem)]))
    assert _listing(folder) == before
    assert not await data_svc.locate('abilities', match=dict(ability_id=stem))

    await svc.persist_ability(RED, _ability(stem))
    assert os.path.exists(accepted)
    assert await data_svc.locate('abilities', match=dict(ability_id=stem))
    await data_svc.remove('abilities', dict(ability_id=stem))


async def test_legacy_put_of_an_ability_with_another_id_answers_400(api_v2_client):
    stem = 'zz_%s' % uuid.uuid4().hex[:8]
    for refused in ('%s.yml' % stem, '%s\n' % stem):
        resp = await api_v2_client.put('/api/rest', headers={'KEY': 'ADMIN123'},
                                       json=dict(index='abilities', **_ability(refused)))
        assert resp.status == HTTPStatus.BAD_REQUEST
        assert not await BaseService.get_service('data_svc').locate('abilities', match=dict(ability_id=refused))


async def test_ability_save_refuses_a_tactic_that_ends_in_a_newline(rest):
    """An ability's tactic is also the name of its folder: a save of a tactic that ends in a newline gives no ability
    and makes no folder or file."""
    svc, _ = rest
    data_svc = svc.get_service('data_svc')
    stem = 'zz_%s' % uuid.uuid4().hex[:8]
    folder = os.path.join('data', 'abilities', 'collection\n')
    path = os.path.join(folder, '%s.yml' % stem)
    try:
        assert await svc.persist_ability(RED, _ability(stem, tactic='collection\n')) == [[]]
        assert not os.path.exists(folder)
        assert not await data_svc.locate('abilities', match=dict(ability_id=stem))
    finally:
        if os.path.exists(path):
            os.remove(path)
        if os.path.isdir(folder) and not os.listdir(folder):
            os.rmdir(folder)
        await data_svc.remove('abilities', dict(ability_id=stem))


@pytest.mark.parametrize('access', [RED, None])
async def test_delete_with_another_id_removes_its_own_file_only(rest, data_svc, access):
    # an object loaded from a hand-written file named with other characters: its own file goes on delete,
    # a file of another type with the same name stays
    svc, created = rest
    odd = 'zz.odd %s' % uuid.uuid4().hex[:8]
    own = os.path.join('data', 'adversaries', '%s.yml' % odd)
    other = os.path.join('data', 'sources', '%s.yml' % odd)
    created.extend([own, other])
    for path in (own, other):
        with open(path, 'w') as f:
            f.write('keep: me\n')
    adversary = Adversary(adversary_id=odd, name='n', description='d', atomic_ordering=[])
    adversary.access = A.RED
    await data_svc.store(adversary)
    await svc.delete_adversary(dict(adversary_id=odd), access)
    assert not os.path.exists(own) and os.path.exists(other)
    assert not await data_svc.locate('adversaries', match=dict(adversary_id=odd))


@pytest.mark.parametrize('access', [RED, None])
async def test_delete_without_a_file_of_its_own_removes_no_file(rest, data_svc, access):
    svc, created = rest
    odd = 'zz.odd %s' % uuid.uuid4().hex[:8]
    other = os.path.join('data', 'sources', '%s.yml' % odd)
    created.append(other)
    with open(other, 'w') as f:
        f.write('keep: me\n')
    adversary = Adversary(adversary_id=odd, name='n', description='d', atomic_ordering=[])
    adversary.access = A.RED
    await data_svc.store(adversary)
    await svc.delete_adversary(dict(adversary_id=odd), access)
    assert os.path.exists(other)


@pytest.mark.parametrize('access', [RED, None])
async def test_delete_with_a_relative_path_id_removes_no_file_outside_its_folder(rest, data_svc, access):
    """An object loaded from a hand-written file may have an id such as '../<name>'. Deleting it removes the
    object, but no file outside its own type's folder: data/<name>.yml stays."""
    svc, created = rest
    stem = 'zz_%s' % uuid.uuid4().hex[:8]
    outside = os.path.join('data', '%s.yml' % stem)
    created.append(outside)
    with open(outside, 'w') as f:
        f.write('keep: me\n')
    odd = '../%s' % stem
    adversary = Adversary(adversary_id=odd, name='n', description='d', atomic_ordering=[])
    adversary.access = A.RED
    await data_svc.store(adversary)
    await svc.delete_adversary(dict(adversary_id=odd), access)
    assert os.path.exists(outside)
    assert not await data_svc.locate('adversaries', match=dict(adversary_id=odd))


async def test_delete_still_removes_the_file_of_an_accepted_id(rest):
    svc, created = rest
    good = 'adv-%s' % uuid.uuid4().hex[:8]
    await svc.persist_adversary(RED, _adversary(good))
    path = os.path.join('data', 'adversaries', '%s.yml' % good)
    created.append(path)
    assert os.path.exists(path)
    await svc.delete_adversary(dict(adversary_id=good), RED)
    assert not os.path.exists(path)


async def test_operation_finish_saves_a_new_source_when_the_old_id_is_refused(rest, data_svc):
    # an earlier same-name source whose id a legacy save refuses is left as it is; the operation saves a new one
    svc, created = rest
    name = 'op-%s' % uuid.uuid4().hex[:8]
    odd = 'zz.odd %s' % uuid.uuid4().hex[:8]
    old = Source(id=odd, name=name, facts=[])
    old.access = A.RED
    await data_svc.store(old)
    services = dict(data_svc=data_svc, rest_svc=svc, file_svc=svc.get_service('file_svc'))
    op = Operation(name=name, agents=[], adversary=None, access=A.RED)
    await op._save_new_source(services)
    new = [s for s in await data_svc.locate('sources', match=dict(name=name)) if s.id != odd]
    assert len(new) == 1 and new[0].access == A.RED
    created.append(os.path.join('data', 'sources', '%s.yml' % new[0].id))
    assert os.path.exists(created[-1])
    await data_svc.remove('sources', dict(id=odd))
