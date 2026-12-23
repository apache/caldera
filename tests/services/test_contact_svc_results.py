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

import asyncio
import base64
from unittest import mock

import pytest

from app.objects.c_source import Source
from app.objects.secondclass.c_executor import Executor
from app.objects.secondclass.c_link import Link
from app.objects.secondclass.c_result import Result
from app.utility.base_parser import PARSER_SIGNALS_FAILURE
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld


def _result(link, **kwargs):
    fields = dict(id=link.id, output=base64.b64encode(b'10.10.10.10').decode(), pid=1, status=0)
    fields.update(kwargs)
    return Result(**fields)


@pytest.fixture
def parser():
    return mock.Mock(module='a.parser')


@pytest.fixture
async def running_link(init_base_world, app_svc, contact_svc, data_svc, learning_svc, knowledge_svc, event_svc,
                       fire_event_mock, agent, ability, adversary, operation, parser):
    executor = Executor(name='sh', platform='linux', command='whoami', parsers=[parser])
    link_agent = agent(sleep_min=1, sleep_max=2, watchdog=0, executors=['sh'], paw='results-agent')
    link = Link(command='', paw=link_agent.paw, ability=ability(ability_id='results', executors=[executor]),
                executor=executor, id='results-link')
    op = operation(name='results', agents=[link_agent], adversary=adversary(), id='results-op',
                   source=Source(id='results-source', facts=[]))
    op.add_link(link)
    await data_svc.store(op)
    with mock.patch.dict(BaseService._services, file_svc=mock.Mock()):
        yield link
    await data_svc.remove('operations', dict(id=op.id))


async def _until(condition):
    for _ in range(200):
        if condition():
            return True
        await asyncio.sleep(0.01)
    return False


class TestResultsArriveBeforeLinkFinishes:
    async def test_link_finishes_only_after_its_output_was_parsed(self, running_link, contact_svc, data_svc):
        parsed = asyncio.Event()

        async def slow_parse(self, operation, result):
            await parsed.wait()
            self.facts.append('a new fact')

        operation = (await data_svc.locate('operations', dict(id='results-op')))[0]
        with mock.patch.object(Link, 'parse', slow_parse):
            await contact_svc._save(_result(running_link))
            await asyncio.sleep(0.05)
            assert running_link.status == running_link.states['SUCCESS']
            assert not running_link.finish
            assert await operation._unfinished_links_for_agent(running_link.paw) == [running_link]
            parsed.set()
            assert await _until(lambda: running_link.finish)
        assert running_link.facts == ['a new fact']

    async def test_parser_that_raises_does_not_keep_the_link_open(self, running_link, contact_svc):
        with mock.patch.object(Link, 'parse', mock.AsyncMock(side_effect=RuntimeError('broken parser'))):
            await contact_svc._save(_result(running_link))
            assert await _until(lambda: running_link.finish)

    async def test_parser_that_never_ends_does_not_keep_the_link_open(self, running_link, contact_svc):
        async def endless_parse(self, operation, result):
            await stop.wait()

        stop = asyncio.Event()
        with mock.patch.object(Link, 'parse', endless_parse), mock.patch.object(contact_svc, 'PARSE_LIMIT', 0.05):
            await contact_svc._save(_result(running_link))
            assert not running_link.finish
            assert await _until(lambda: running_link.finish)
        stop.set()

    async def test_result_that_cannot_be_stored_does_not_keep_the_link_open(self, running_link, contact_svc):
        BaseService.get_service('file_svc').write_result_file.side_effect = OSError('disk full')
        await contact_svc._save(_result(running_link))
        assert running_link.finish

    async def test_link_without_output_finishes_at_once(self, running_link, contact_svc):
        await contact_svc._save(_result(running_link, output=''))
        assert running_link.finish

    @pytest.mark.parametrize('output, parsing, limit', [
        ('MTA=', 'ends', 60), ('MTA=', 'raises', 60), ('MTA=', 'never ends', 0.05), ('MTA=', 'does not start', 60), ('', 'has no output', 60)])
    async def test_finish_is_the_time_the_result_arrived(self, running_link, contact_svc, output, parsing, limit):
        """However the parsing goes, and however long it takes, `finish` does not move."""
        clock, stop = ['2026-01-01T00:00:00Z'], asyncio.Event()

        async def parse(self, operation, result):
            clock[0] = '2026-01-01T00:07:00Z'
            if parsing == 'raises':
                raise RuntimeError('broken parser')
            if parsing == 'never ends':
                await stop.wait()

        def write_result_file(*_):
            clock[0] = '2026-01-01T00:07:00Z'
            if parsing == 'does not start':
                raise OSError('disk full')

        BaseService.get_service('file_svc').write_result_file.side_effect = write_result_file
        with mock.patch.object(Link, 'parse', parse), mock.patch.object(contact_svc, 'PARSE_LIMIT', limit), \
                mock.patch.object(BaseWorld, 'get_current_timestamp', lambda *_, **__: clock[0]):
            await contact_svc._save(_result(running_link, output=output))
            assert await _until(lambda: running_link.finish)
            stop.set()
            await asyncio.sleep(0.05)
        assert running_link.finish == '2026-01-01T00:00:00Z'
        assert (clock[0] == running_link.finish) is (parsing == 'has no output'), 'the time went on while the output was read'

    async def test_status_set_by_a_parser_is_there_when_the_link_finishes(self, running_link, contact_svc):
        with mock.patch.object(Link, '_parse_link_result', mock.AsyncMock(return_value=[PARSER_SIGNALS_FAILURE])):
            await contact_svc._save(_result(running_link, exit_code='0'))
            assert await _until(lambda: running_link.finish)
        assert running_link.status == running_link.states['ERROR']
        assert running_link.fail_reason == 'parser'
        assert running_link.exit_code == '0'


class TestResultReason:
    @pytest.mark.parametrize('status, exit_code, want_code, want_reason', [
        (0, '0', '0', None),
        (0, '', None, None),
        (1, '2', '2', 'exit_code'),
        (1, '', None, None),
        (124, '-1', '-1', 'timeout'),
        ('1', 2, '2', 'exit_code'),
    ])
    async def test_exit_code_and_reason(self, running_link, contact_svc, status, exit_code, want_code, want_reason):
        await contact_svc._save(_result(running_link, output='', status=status, exit_code=exit_code))
        assert (running_link.exit_code, running_link.fail_reason) == (want_code, want_reason)

    async def test_late_result_replaces_a_lost_agent(self, running_link, contact_svc):
        assert running_link.set_agent_lost()
        assert running_link.fail_reason == 'agent_lost'
        await contact_svc._save(_result(running_link, output=''))
        assert running_link.fail_reason is None
