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

import json
import logging
from unittest.mock import AsyncMock

import pytest
import websockets

from app.contacts.contact_websocket import NO_PERMITS, NOT_PERMITTED, Handler


class _OldHandle:
    """A handle as a plugin for an earlier version of Caldera has it"""

    tag = 'own'

    def __init__(self):
        self.asked = []

    async def run(self, connection, path, services):
        self.asked.append(path)
        await connection.send('hello')


class _Handle(_OldHandle):

    async def permits(self, request):
        return request.headers.get('Team') == 'own'


async def _talk(handle, *others, **headers):
    """Returns what a page is sent, and the code and the reason with which the connection ends."""
    handler = Handler({})
    handler.handles += [*others, handle]
    async with websockets.serve(handler.handle, '127.0.0.1', 0) as server:
        address = 'ws://127.0.0.1:%d/%s/1' % (server.sockets[0].getsockname()[1], handle.tag)
        async with websockets.connect(address, additional_headers=headers, proxy=None) as connection:
            sent = await connection.recv()
            await connection.wait_closed()
    return sent, connection.close_code, connection.close_reason


class TestWhoMayUseAHandle:

    async def test_a_handle_gets_the_connections_that_it_permits(self):
        handle = _Handle()
        assert await _talk(handle, Team='own') == ('hello', 1000, '')
        assert handle.asked == ['/own/1']

    @pytest.mark.parametrize('handle, headers, reason', [
        (_Handle(), {}, NOT_PERMITTED), (_Handle(), {'Team': 'other'}, NOT_PERMITTED), (_OldHandle(), {'Team': 'own'}, NO_PERMITS)
    ], ids=['nobody', 'other team', 'handle that does not say who may use it'])
    async def test_any_other_connection_is_told_why_it_ends(self, handle, headers, reason):
        sent, *end = await _talk(handle, **headers)
        assert (json.loads(sent)['response'], end) == (reason, [websockets.CloseCode.POLICY_VIOLATION, reason])
        assert handle.asked == []

    async def test_a_refusal_leaves_the_connection_to_the_other_handles(self):
        handle, others = _Handle(), [_OldHandle(), _Handle()]
        others[1].permits = AsyncMock(return_value=False)
        assert await _talk(handle, *others, Team='own') == ('hello', 1000, '')
        assert [each.asked for each in (handle, *others)] == [['/own/1'], [], []]

    async def test_the_log_names_the_plugin_that_does_not_say_who_may_use_it(self, caplog):
        with caplog.at_level(logging.WARNING):
            await _talk(_OldHandle())
        assert [record.getMessage() for record in caplog.records if _OldHandle.__module__ in record.getMessage()]
