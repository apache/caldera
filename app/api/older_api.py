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

"""The addresses of the older API: one still reads, all others say that they are gone.

Who may ask, what a team sees and how a wrong body is answered is the same as for /api/v2, because its parts do the work here.
"""

import json
import re
from typing import NoReturn
from urllib.parse import urlsplit

import marshmallow as ma
from aiohttp import hdrs, web

from app.api.v2.handlers.base_api import BaseApi
from app.api.v2.managers.exfil_api_manager import ExfilApiManager
from app.api.v2.responses import JsonHttpBadRequest
from app.utility import older_interface

GONE = dict(error='This part of the older API is gone', details=dict(reasons=['/api/v2 has taken its place, and /api/docs describes it']))
PAGE_OF_PLUGIN = re.compile(r'/plugins?/([^/]+)')  # the older pages, and the pages in the web interface


def refuse() -> NoReturn:
    """Answer that this address is gone, and name /api/v2 as what took its place.

    :raises aiohttp.web.HTTPGone: always
    """
    raise web.HTTPGone(content_type='application/json', text=json.dumps(GONE))


class OlderRequestSchema(ma.Schema):
    """The body of POST /api/rest. A list takes any field of its objects as a condition."""

    class Meta:
        """Options for marshmallow: other fields are kept, because a list takes them as conditions."""

        unknown = ma.INCLUDE

    index = ma.fields.String(required=True)
    link_id = ma.fields.String()
    operation_id = ma.fields.String(allow_none=True)


class OlderApi(BaseApi):
    """Lets plugins that were written before version 5.4.0 read as before. Nothing here changes anything."""

    def __init__(self, services):
        """Take the services that the reads of the older API need from services, a mapping of service name to service."""
        super().__init__(auth_svc=services.get('auth_svc'))
        self._data_svc, self._rest_svc = services.get('data_svc'), services.get('rest_svc')
        self._exfil_manager = ExfilApiManager(data_svc=self._data_svc, file_svc=services.get('file_svc'))

    def add_routes(self, app: web.Application):
        """Register the addresses of the older API: one that reads, and those that are gone.

        :param app: the root application of the server
        """
        # The parameter begins right after the first slash, so that aiohttp asks the plugins before this.
        app.router.add_route(hdrs.METH_POST, '/{address:%s}' % older_interface.ADDRESS[1:], self.read)
        app.router.add_route(hdrs.METH_ANY, r'/{address:api/(?!v2$|docs$)[^/]+|%s}' % older_interface.DOWNLOAD[1:], self.refuse)

    async def refuse(self, request: web.Request):
        """Answer that the address is gone. The log names the plugin whose page sent the request.

        :param request: the request
        :raises aiohttp.web.HTTPGone: always
        """
        plugin = await self._find_plugin(request)
        if plugin and request.method in hdrs.METH_ALL:  # anybody can ask, so the log names only what there are few of
            known = request.path in (older_interface.ADDRESS, older_interface.DOWNLOAD)
            await older_interface.name_request(request.method, request.path if known else '/api/{name}', plugin, '')
        refuse()

    async def read(self, request: web.Request):
        """Answer a request to POST /api/rest that reads: a list of objects, the result of a link, or the files that agents sent.

        :param request: the request, its body in the form of OlderRequestSchema; `index` names what to read, the other fields choose from it
        :return: json response, with only what the caller may access of the objects
        :raises aiohttp.web.HTTPUnauthorized: the caller is not logged in
        :raises aiohttp.web.HTTPUnprocessableEntity: a field is missing or has no valid value
        :raises aiohttp.web.HTTPGone: `index` names nothing that can be read here
        :raises JsonHttpBadRequest: a condition names a field that no object of the list has
        """
        if not await self._auth_svc.is_request_authenticated(request):  # as in /api/v2: 401, and no way to the login page
            raise web.HTTPUnauthorized()
        try:
            conditions = OlderRequestSchema().load(json.loads(await request.text()))
        except ma.ValidationError as e:  # what is no JSON is answered in apispec_request_validation_middleware, as for /api/v2
            raise web.HTTPUnprocessableEntity(content_type='application/json', text=json.dumps(dict(json=e.messages)))
        index = conditions.pop('index')
        if index not in older_interface.READS:
            await self.refuse(request)
        await older_interface.name_request(request.method, request.path, await self._find_plugin(request), self._describe_sender(request), index)
        access = await self.get_request_permissions(request)
        if index == 'result':
            return web.json_response(await self._rest_svc.display_result(conditions, access))
        if index == 'exfil_files':
            return web.json_response(await self._exfil_manager.list_files(conditions.get('operation_id')))
        return web.json_response(self._select(index, await self._rest_svc.display_objects(index, access), conditions))

    def _select(self, index, shown, conditions):
        """The conditions are compared with what the caller sees, so that they tell nothing more."""
        if not shown:
            return shown
        stored = self._data_svc.ram[index][0]
        fields = (stored.display_schema or stored.schema).fields
        # The older API took the name that a field has in the object: `planner_id`, which every answer shows as `id`
        conditions = [(fields[name].data_key or name if name in fields else name, value) for name, value in conditions.items()]
        unknown = sorted(name for name, _ in conditions if not any(name in obj for obj in shown))
        if unknown:
            raise JsonHttpBadRequest('No object of this list has such a field', details=dict(fields=unknown))
        return [obj for obj in shown if all(name in obj and obj[name] == value for name, value in conditions)]

    async def _find_plugin(self, request):
        """The enabled plugin whose page sent this request, or None."""
        page = self._get_page(request)
        name = PAGE_OF_PLUGIN.match(page)
        for plugin in await self._data_svc.locate('plugins', dict(enabled=True)) if page else ():
            if page == plugin.address or name and name[1].lower() == plugin.name.lower():
                return plugin.name
        return None

    def _describe_sender(self, request):
        """Name the sender of a request for the log: the path of the page it came from, or else its User-Agent, each cut to 100 characters."""
        page = self._get_page(request)
        return 'The page %.100r' % page if page else 'A program (%.100r)' % request.headers.get(hdrs.USER_AGENT, '')

    @staticmethod
    def _get_page(request):
        """Return the path of the page that sent the request, from its Referer header; empty if there is none or if it is not an address."""
        try:
            return urlsplit(request.headers.get(hdrs.REFERER, '')).path
        except ValueError:  # not an address
            return ''
