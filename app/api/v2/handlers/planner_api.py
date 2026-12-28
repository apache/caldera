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

import aiohttp_apispec
from aiohttp import web

from app.api.v2.handlers.base_object_api import BaseObjectApi
from app.api.v2.managers.planner_api_manager import PlannerApiManager
from app.api.v2.schemas.base_schemas import BaseGetAllQuerySchema, BaseGetOneQuerySchema
from app.objects.c_planner import Planner, PlannerSchema


class PlannerApi(BaseObjectApi):
    """Serves `/api/v2/planners`: list, show and change planners. They come from the data files of plugins, so none can be created or deleted here."""

    def __init__(self, services):
        """Set up the shared object handlers for planners, with the services from services, a mapping of service name to service."""
        super().__init__(description='planner', obj_class=Planner, schema=PlannerSchema, ram_key='planners', id_property='planner_id',
                         auth_svc=services['auth_svc'])
        self._api_manager = PlannerApiManager(data_svc=services['data_svc'], file_svc=services['file_svc'])

    def add_routes(self, app: web.Application):
        router = app.router
        router.add_get('/planners', self.get_planners)
        router.add_get('/planners/{planner_id}', self.get_planner_by_id)
        router.add_patch('/planners/{planner_id}', self.update_planner)

    @aiohttp_apispec.docs(tags=['planners'],
                          summary='Retrieve planners',
                          description='Retrieve Caldera planners by criteria. Supply fields from the `PlannerSchema` '
                                      'to the `include` and `exclude` fields of the `BaseGetAllQuerySchema` in the '
                                      'request body to filter retrieved planners.')
    @aiohttp_apispec.querystring_schema(BaseGetAllQuerySchema)
    @aiohttp_apispec.response_schema(PlannerSchema(many=True, partial=True),
                                     description='Returns a list of matching planners in `PlannerSchema` format.')
    async def get_planners(self, request: web.Request):
        planners = await self.get_all_objects(request)
        return web.json_response(planners)

    @aiohttp_apispec.docs(tags=['planners'],
                          summary='Retrieve a planner by planner id',
                          description='Retrieve one Caldera planner based on the planner id (String `UUID`). '
                                      'Supply fields from the `PlannerSchema` to the `include` and `exclude` fields '
                                      'of the `BaseGetOneQuerySchema` in the request body to filter retrieved '
                                      'planners.',
                          parameters=[{
                              'in': 'path',
                              'name': 'planner_id',
                              'schema': {'type': 'string'},
                              'required': 'true',
                              'description': 'UUID of the Planner object to be retrieved.'
                          }])
    @aiohttp_apispec.querystring_schema(BaseGetOneQuerySchema)
    @aiohttp_apispec.response_schema(PlannerSchema(partial=True),
                                     description='Returns a planner with the specified id in `PlannerSchema` format.')
    async def get_planner_by_id(self, request: web.Request):
        planner = await self.get_object(request)
        return web.json_response(planner)

    @aiohttp_apispec.docs(tags=['planners'],
                          summary='Updates an existing planner.',
                          description='Updates a planner based on the `PlannerSchema` value provided in the message body. '
                                      'Fields that are read-only or unknown are ignored.',
                          parameters=[{
                              'in': 'path',
                              'name': 'planner_id',
                              'schema': {'type': 'string'},
                              'required': 'true',
                              'description': 'UUID of the Planner to be updated'
                          }])
    @aiohttp_apispec.request_schema(PlannerSchema(partial=True))
    @aiohttp_apispec.response_schema(PlannerSchema(partial=True),
                                     description='JSON dictionary representation of the replaced Planner.')
    async def update_planner(self, request: web.Request):
        """Change the fields of a planner that the body has, write its file and save the state of the server.

        :param request: its path has the id of the planner, its JSON body fields of PlannerSchema; read-only and unknown ones are ignored
        :return: JSON response with the planner
        :raises JsonHttpNotFound: the caller has no planner with this id
        """
        planner = await self.update_on_disk_object(request)
        await self.save_state()  # The next start takes a planner that was saved under another name for a second one.
        return web.json_response(planner.display)
