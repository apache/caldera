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
"""An answer to a delete says that it is done only if it is. If a file could not be removed, the same request can be sent
again, until it is.

The requests that delete something by its id are found by sending them, to the old API for each kind of object and to the
new API for each route. A new kind needs a line in KINDS."""

import json
import os
from pathlib import Path

import pytest

from app.objects.c_ability import Ability
from app.objects.c_adversary import Adversary
from app.objects.c_agent import Agent
from app.objects.c_operation import Operation
from app.objects.c_schedule import Schedule
from app.objects.c_source import Source
from app.objects.secondclass.c_executor import Executor
from app.objects.secondclass.c_link import Link
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld

ID = 'to-delete'  # is in the name of everything that belongs to the object


def _operation():
    operation = Operation(id=ID, name=ID, agents=[], adversary=Adversary(adversary_id='other', name='other'), state='finished')
    executor = Executor(name='sh', platform='linux', command='whoami')
    operation.chain.append(Link(command='', paw='other', id=ID + '-link', executor=executor,
                                ability=Ability(ability_id='other', name='other', executors=[executor])))
    return operation


# kind -> (the name of its id, the object if there is one, its files in data/)
KINDS = {
    'abilities': ('ability_id', lambda: Ability(ability_id=ID, name=ID), ['abilities/%s.yml' % ID]),
    'adversaries': ('adversary_id', lambda: Adversary(adversary_id=ID, name=ID), ['adversaries/%s.yml' % ID]),
    'agents': ('paw', lambda: Agent(paw=ID), []),
    'operations': ('id', _operation, ['results/%s-link' % ID, 'facts/%s.yml' % ID]),
    'payloads': ('name', None, ['payloads/%s' % ID]),
    'schedules': ('id', lambda: Schedule('0 0 1 1 *', _operation(), id=ID), []),
    'sources': ('id', lambda: Source(id=ID, name=ID), ['sources/%s.yml' % ID]),
}


async def _make(kind):
    _, make, files = KINDS[kind]
    if make:
        obj = make()
        obj.access = BaseWorld.Access.RED
        await BaseService.get_service('data_svc').store(obj)
    for file in files:
        path = Path('data', file)
        path.parent.mkdir(exist_ok=True)
        path.write_text('text')


def _left(kind):
    """What there is of the object."""
    objects = BaseService.get_service('data_svc').ram.get(kind, [])
    return {str(path) for path in Path('data').rglob('*%s*' % ID)} | {kind for obj in objects if getattr(obj, KINDS[kind][0]) == ID}


async def _delete(client, api, kind):
    """The status and text of the answer"""
    if api == 'old':
        request = client.delete('/api/rest', json={'index': kind, KINDS[kind][0]: ID})
    else:
        request = client.delete('/api/v2/%s/%s' % (kind, ID))
    async with request as answer:
        return answer.status, await answer.text()


async def _deletes(client):
    """(which API, kind) -> what a delete that works leaves"""
    new = {route.resource.canonical.split('/')[3] for route in client.app.router.routes()
           if route.method == 'DELETE' and '{' in route.resource.canonical}
    assert new <= set(KINDS)
    found = {}
    for api, kinds in (('old', KINDS), ('new', sorted(new))):
        for kind in kinds:
            await _make(kind)
            before = _left(kind)
            assert len(before) == len(KINDS[kind][2]) + bool(KINDS[kind][1])
            await _delete(client, api, kind)
            if _left(kind) != before:
                found[api, kind] = _left(kind)
            await _clean_up(kind)
    return found


async def _clean_up(kind):
    for path in Path('data').rglob('*%s*' % ID):
        path.unlink()
    if kind in BaseService.get_service('data_svc').ram:
        await BaseService.get_service('data_svc').remove(kind, {KINDS[kind][0]: ID})


@pytest.mark.skipif(os.geteuid() == 0, reason='root may remove every file')
async def test_a_delete_is_done_when_the_answer_says_so(web_client):
    deletes = await _deletes(web_client)
    assert len(deletes) >= 11 and {('old', kind) for kind in ('abilities', 'adversaries', 'agents', 'operations')} <= set(deletes)
    wrong, tried = [], 0  # what a delete leaves on purpose is not tried
    for (api, kind), rest in deletes.items():
        for file in KINDS[kind][2]:
            if str(Path('data', file)) in rest:
                continue
            await _make(kind)
            folder = Path('data', file).parent
            folder.chmod(0o555)
            try:
                answers = [await _delete(web_client, api, kind) for _ in range(3)]
            finally:
                folder.chmod(0o755)
            tried += 1
            assert str(Path('data', file)) in _left(kind)
            if any(status < 300 or status == 404 for status, _ in answers):
                wrong.append((api, kind, file, answers))
            status, text = await _delete(web_client, api, kind)
            if status >= 300 or _left(kind) != rest:
                wrong.append((api, kind, 'again', status, text, _left(kind)))
            await _clean_up(kind)
    assert wrong == []
    assert tried >= 10


async def test_every_file_of_the_object_goes(web_client):
    """An update by hand can leave a second file with the same id, and each start loads both. The file in `data` of a kind is
    the example: the objects of a plugin are in folders too."""
    tried = []
    for api, kind in await _deletes(web_client):
        if api == 'new' and KINDS[kind][1] and '%s/%s.yml' % (kind, ID) in KINDS[kind][2]:
            await _make(kind)
            second = Path('data', kind, 'second', ID + '.yml')
            second.parent.mkdir()
            second.write_text('text')
            status, text = await _delete(web_client, api, kind)
            assert status < 300 and not _left(kind), (kind, text)
            tried.append(kind)
    assert len(tried) >= 3


async def test_a_file_that_is_gone_already_does_not_stop_a_delete(web_client):
    for api, kind in await _deletes(web_client):
        if KINDS[kind][1]:
            await _make(kind)
            for file in KINDS[kind][2]:
                Path('data', file).unlink()
            status, text = await _delete(web_client, api, kind)
            assert status < 300 and not _left(kind), (api, kind, text)
            assert api == 'new' or 'completed' in json.loads(text)
