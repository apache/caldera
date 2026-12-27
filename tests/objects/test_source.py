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
"""The facts of a fact source: what somebody sends is what is stored, and what operations change stays until then."""

import pickle
from pathlib import Path
from unittest import mock

import pytest
import yaml

import server
from app.api.v2.managers.fact_source_manager import FactSourceApiManager
from app.api.v2.responses import JsonHttpInternalServerError
from app.objects.c_source import Source
from app.service.data_svc import DataService
from app.service.file_svc import FileSvc
from app.service.knowledge_svc import KnowledgeService
from app.service.rest_svc import RestService
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld

SETTINGS = Path(server.__file__).parent / 'conf'
ACCESS = dict(access=[BaseWorld.Access.RED, BaseWorld.Access.APP])
SOURCE_ID = 'source-1'
SAVED, LEARNED, SENT = 1, 5, 7  # scores: in the file, after an operation, in a request


def _data(score, name='first'):
    return dict(id=SOURCE_ID, name=name, facts=[dict(trait='host.name', value='alpha', score=score)])


@pytest.fixture
def manager(tmp_path, monkeypatch):
    """The manager of the fact sources, with services, settings and a folder of its own."""
    monkeypatch.setattr(BaseService, '_services', dict(event_svc=mock.Mock(fire_event=mock.AsyncMock())))
    monkeypatch.setattr(BaseWorld, '_app_configuration', {})
    for name, file in dict(main='default', agents='agents', payloads='payloads').items():
        BaseWorld.apply_config(name, yaml.safe_load((SETTINGS / (file + '.yml')).read_text()))
    monkeypatch.chdir(tmp_path)
    (tmp_path / 'data' / 'sources').mkdir(parents=True)
    return FactSourceApiManager(DataService(), FileSvc(), KnowledgeService())


@pytest.fixture
def stored(manager, event_loop):
    """A source with a file, whose fact has got a higher score by an operation."""
    source = event_loop.run_until_complete(manager.create_on_disk_object(_data(SAVED), ACCESS, 'sources', 'id', Source))
    source.facts[0].score = LEARNED
    return source


async def _patch(manager, data):
    await manager.find_and_update_on_disk_object(data, dict(id=SOURCE_ID), 'sources', 'id', Source)


async def _put(manager, data):
    await manager.replace_on_disk_object(manager.find_object('sources', dict(id=SOURCE_ID)), data, 'sources', 'id')


async def _old_api(manager, data):
    await RestService().persist_source(ACCESS, data)


def _stored_score(manager):
    return manager.find_object('sources', dict(id=SOURCE_ID)).facts[0].score


class TestSourceFacts:
    @pytest.mark.parametrize('score', [SENT, SAVED, 0])
    @pytest.mark.parametrize('send', [_patch, _put, _old_api])
    async def test_a_sent_score_is_stored(self, manager, stored, send, score):
        await send(manager, _data(score))
        assert _stored_score(manager) == score

    @pytest.mark.parametrize('send', [None, _patch, _put, _old_api])
    async def test_another_name_keeps_the_learned_score(self, manager, stored, send):
        if send:
            await send(manager, _data(SENT))
            stored.facts[0].score = LEARNED
        await _patch(manager, dict(name='second'))
        assert stored.name == 'second'
        assert _stored_score(manager) == LEARNED

    @pytest.mark.parametrize('in_file, expected', [(SAVED, LEARNED), (SENT, SENT)])
    async def test_load_the_file_after_a_restart(self, manager, stored, in_file, expected):
        """The restored source keeps what it has learned, unless its file has other facts than before."""
        manager._data_svc.ram['sources'] = pickle.loads(pickle.dumps(manager._data_svc.ram['sources']))
        path = 'data/sources/%s.yml' % SOURCE_ID
        await manager._file_svc.save_file(path, yaml.safe_dump(_data(in_file)).encode(), '', encrypt=False)
        await manager._data_svc.load_yaml_file(Source, path, BaseWorld.Access.RED)
        assert _stored_score(manager) == expected

    @pytest.mark.parametrize('send', [_patch, _put, _old_api])
    async def test_a_change_that_cannot_be_saved_keeps_the_learned_score(self, manager, stored, monkeypatch, send):
        """Also when the file, which is as before, is loaded again."""
        with monkeypatch.context() as full_disk, pytest.raises((OSError, JsonHttpInternalServerError)) as caught:
            full_disk.setattr(FileSvc, 'save_file', mock.AsyncMock(side_effect=OSError('mock error')))
            await send(manager, _data(SENT))
        assert 'mock error' in getattr(caught.value, 'text', str(caught.value))
        await manager._data_svc.load_yaml_file(Source, 'data/sources/%s.yml' % SOURCE_ID, BaseWorld.Access.RED)
        assert _stored_score(manager) == LEARNED

    async def test_operation_uses_the_sent_score(self, manager, stored, operation, adversary):
        used = operation(name='test', agents=[], adversary=adversary(), source=stored, access=BaseWorld.Access.RED)
        await _patch(manager, _data(SENT))
        assert [fact.score for fact in await used.all_facts()] == [SENT]
