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

import aiohttp_apispec
from aiohttp import web

from app.api.v2.handlers.base_api import BaseApi
from app.api.v2.managers.changes_api_manager import LOOK_SECONDS, ChangesApiManager
from app.api.v2.schemas.changes_schemas import ChangesRequestSchema, ChangesSchema
from app.api.v2.security import require_same_site


class ChangesApi(BaseApi):
    """The request POST /api/v2/changes, with which the web pages and scripts wait for changes of operations and agents. ChangesApiManager finds the changes."""

    def __init__(self, services):
        """Serves the endpoint that tells pages and scripts what has changed. Of services it uses auth_svc, data_svc and file_svc."""
        super().__init__(auth_svc=services['auth_svc'])
        self._api_manager = ChangesApiManager(data_svc=services['data_svc'], file_svc=services['file_svc'])

    def add_routes(self, app: web.Application):
        """Register the route for changes on `app`, the application of the v2 API."""
        router = app.router
        router.add_post('/changes', self.get_changes)

    @aiohttp_apispec.docs(tags=['changes'],
                          summary='Wait for changes of operations and agents',
                          description='Tells what has changed since the `cursor` of an earlier answer, so that a page or a script need not '
                                      'load everything again. Ask once without `since`, load the operations and agents, then ask '
                                      'with the `cursor` of each answer for the next one. The server answers when there is a change, '
                                      'or without one after the time in the setting `live_updates_wait_seconds`. A caller sees the same '
                                      'operations and agents here as in the lists of the API. A script sends its API key in the '
                                      'header `KEY`; a page has to be one of this server (403).')
    @aiohttp_apispec.request_schema(ChangesRequestSchema)
    @aiohttp_apispec.response_schema(ChangesSchema, description='The changes, and the `cursor` to ask for the next ones.')
    async def get_changes(self, request: web.Request):
        """Answer with what has changed since an earlier answer. If there is nothing new, the request waits for a change, but no longer than the settings allow.

        :param request: the request, its body in the form of ChangesRequestSchema
        :return: json response in the form of ChangesSchema, with a `cursor` for the next request
        :raises JsonHttpForbidden: the request comes neither from a page of this server nor from a script with an API key
        :raises aiohttp.web.HTTPUnauthorized: the login ended while the request waited
        """
        access = await self.get_request_permissions(request)
        require_same_site(request)
        question = await self.parse_json_body(request, ChangesRequestSchema())
        with self._api_manager.take_place() as has_place:
            look = await self._wait_for_news(request, access, question) if has_place else self._api_manager.look(access, **question)
        return web.json_response(self._api_manager.describe(look, has_place))

    async def _wait_for_news(self, request, access, question):
        """Look again and again until there is something new, the time is over or the caller is gone."""
        loop = asyncio.get_running_loop()
        end = loop.time() + self._api_manager.wait_seconds
        seconds = self._api_manager.get_seconds_to_next_look(question['since'])
        look = await self._look_after(seconds, request, question) if seconds else self._api_manager.look(access, **question)
        while not (look.has_news or loop.time() >= end or request.transport is None):
            look = await self._look_after(LOOK_SECONDS, request, question)
        return look

    async def _look_after(self, seconds, request, question):
        """Look with the access that the caller has by then."""
        await asyncio.sleep(seconds)
        access = tuple(await self._auth_svc.get_current_permissions(request))
        if not access:
            raise web.HTTPUnauthorized()
        return self._api_manager.look(dict(access=access), **question)
