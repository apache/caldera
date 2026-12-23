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

"""When the server fails to answer a request, or a job of its own fails, the reason is in its log.

The routes come from the app and the levels of the log from the options of server.py, so a new one is tested without a
change here. Each route gets a handler that fails.
"""

import asyncio
import logging
import os
import re
from contextlib import contextmanager
from unittest import mock

import pytest
from rich.text import Text
from rich.traceback import Traceback

import server

PARAMETER = r'{(\w+)(?::(?:[^{}]|{[^{}]*})*)?}'
LEVELS = next(action.choices for action in server._get_parser()._actions if action.dest == 'logLevel')
SHOWS_ERRORS = [level for level in LEVELS if getattr(logging, level) <= logging.ERROR]


class Unexpected(Exception):
    """An error that nothing in the server knows."""


@contextmanager
def _log_of_the_server(level):
    """Sets up the log as the server does, for the loggers that are there by then, and undoes it."""
    loggers = [logger for logger in logging.root.manager.loggerDict.values() if isinstance(logger, logging.Logger)]
    before = {logger: logger.level for logger in (logging.root, *loggers)}
    with mock.patch.object(logging.root, 'handlers', []), mock.patch.dict(os.environ, COLUMNS='500'):
        try:
            server.setup_logger(getattr(logging, level))
            yield
        finally:
            logging.captureWarnings(False)
            for logger, old_level in before.items():
                logger.setLevel(old_level)


def _quick_traceback(kind, error, *args, **kwargs):
    return Text('%s: %s' % (kind.__name__, error))


@pytest.fixture
def failing_routes(api_v2_client, monkeypatch):
    """Lets every route of the server fail -> (method, path, the text of its error)"""
    def fail_with(text):
        async def handler(request):
            raise Unexpected(text)
        return handler

    found = []
    for route in api_v2_client.app.router.routes():
        path, text = re.sub(PARAMETER, 'x', route.resource.canonical), 'failure %d.' % len(found)
        monkeypatch.setattr(route, '_handler', fail_with(text))
        found.append(('GET' if route.method == '*' else route.method, path, text))
    return found


class TestServerErrorLog:
    @pytest.mark.parametrize('level', SHOWS_ERRORS)
    async def test_reason_of_a_failed_request(self, api_v2_client, failing_routes, capsys, level):
        silent = []
        with _log_of_the_server(level), mock.patch.object(Traceback, 'from_exception', _quick_traceback):
            for method, path, text in failing_routes:
                capsys.readouterr()
                response = await api_v2_client.request(method, path, headers=dict(KEY='ADMIN123'), allow_redirects=False)
                assert response.status == 500, (method, path)
                log = capsys.readouterr().out
                if 'Unexpected' not in log or text not in log:
                    silent.append((method, path))
        assert silent == []
        assert len(failing_routes) >= 141 and len(SHOWS_ERRORS) >= 4

    async def test_the_place_of_a_failure(self, api_v2_client, failing_routes, capsys):
        with _log_of_the_server('INFO'):
            method, path, text = failing_routes[-1]
            await api_v2_client.request(method, path, headers=dict(KEY='ADMIN123'))
            log = capsys.readouterr().out
        assert text in log and 'test_server_error_log.py' in log

    @pytest.mark.parametrize('level', SHOWS_ERRORS)
    async def test_reason_of_a_failed_job(self, capsys, level):
        async def job():
            raise Unexpected('failure of a job')

        with _log_of_the_server(level):
            task = asyncio.get_running_loop().create_task(job())
            await asyncio.wait([task])
            del task  # The loop reports an error that nobody asked for.
            assert 'failure of a job' in capsys.readouterr().out

    async def test_an_answered_request_is_not_in_the_log(self, api_v2_client, capsys):
        with _log_of_the_server('INFO'):
            capsys.readouterr()
            response = await api_v2_client.get('/api/v2/health', headers=dict(KEY='ADMIN123'))
            assert response.status == 200 and capsys.readouterr().out == ''
