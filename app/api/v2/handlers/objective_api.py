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
from app.api.v2.managers.objective_api_manager import ObjectiveApiManager
from app.api.v2.schemas.base_schemas import BaseGetAllQuerySchema, BaseGetOneQuerySchema
from app.objects.c_objective import Objective, ObjectiveSchema


class ObjectiveApi(BaseObjectApi):
    """The routes below /api/v2/objectives: list, read, create, change and replace objectives, in memory and in their files. There is none to delete one."""

    def __init__(self, services):
        """Prepare the handler for /api/v2/objectives.

        :param services: Services of the server by name; `auth_svc`, `data_svc` and `file_svc` are used
        """
        super().__init__(description='objective', obj_class=Objective, schema=ObjectiveSchema, ram_key='objectives',
                         id_property='id', auth_svc=services['auth_svc'])
        self._api_manager = ObjectiveApiManager(data_svc=services['data_svc'], file_svc=services['file_svc'])

    def add_routes(self, app: web.Application):
        router = app.router
        router.add_get('/objectives', self.get_objectives)
        router.add_get('/objectives/{id}', self.get_objective_by_id)
        router.add_post('/objectives', self.create_objective)
        router.add_patch('/objectives/{id}', self.update_objective)
        router.add_put('/objectives/{id}', self.create_or_update_objective)

    @aiohttp_apispec.docs(tags=['objectives'],
                          summary='Retrieve objectives',
                          description='Retrieve all objectives by criteria. Use fields from the `ObjectiveSchema` in '
                                      'the request body to filter retrieved objectives.')
    @aiohttp_apispec.querystring_schema(BaseGetAllQuerySchema)
    @aiohttp_apispec.response_schema(ObjectiveSchema(many=True, partial=True),
                                     description='A list of all objectives dumped in ObjectiveSchema format.')
    async def get_objectives(self, request: web.Request):
        objectives = await self.get_all_objects(request)
        return web.json_response(objectives)

    @aiohttp_apispec.docs(tags=['objectives'],
                          summary='Retrieve objective by ID',
                          description='Retrieve one objective by ID. Use fields from the `ObjectiveSchema` in '
                                      'the request body to filter retrieved objective.',
                          parameters=[{
                            'in': 'path',
                            'name': 'id',
                            'schema': {'type': 'string'},
                            'required': 'true',
                            'description': 'UUID of the objective to be retrieved'}])
    @aiohttp_apispec.querystring_schema(BaseGetOneQuerySchema)
    @aiohttp_apispec.response_schema(ObjectiveSchema(partial=True),
                                     description='Returns single objective in ObjectiveSchema format.')
    async def get_objective_by_id(self, request: web.Request):
        objective = await self.get_object(request)
        return web.json_response(objective)

    @aiohttp_apispec.docs(tags=['objectives'],
                          summary='Create a new objective',
                          description='Create a new objective using the format provided in the `ObjectiveSchema`.')
    @aiohttp_apispec.request_schema(ObjectiveSchema)
    @aiohttp_apispec.response_schema(ObjectiveSchema, description='A single objective in ObjectiveSchema format.')
    async def create_objective(self, request: web.Request):
        objective = await self.create_on_disk_object(request)
        return web.json_response(objective.display)

    @aiohttp_apispec.docs(tags=['objectives'],
                          summary='Update an objective',
                          description='Update an objective using fields from the `ObjectiveSchema` in the request body. A '
                                      'limit that is not given stays; to remove limits, use the PUT request. An objective '
                                      'that is shared by all teams, such as the default one, takes no limits (400).',
                          parameters=[{
                            'in': 'path',
                            'name': 'id',
                            'schema': {'type': 'string'},
                            'required': 'true',
                            'description': 'UUID of the Objective to be updated'
                          }])
    @aiohttp_apispec.docs(tags=['objectives'])
    @aiohttp_apispec.request_schema(ObjectiveSchema(partial=True, exclude=['id', 'percentage']))
    @aiohttp_apispec.response_schema(ObjectiveSchema,
                                     description='The updated Objective in ObjectiveSchema format.')
    async def update_objective(self, request: web.Request):
        """Change the given fields of an objective, in memory and in its file.

        :param request: its address has the id, its body the new values; limits that it leaves out stay
        :return: response with the whole objective
        :raises JsonHttpNotFound: the caller has no such objective
        :raises DataValidationError: the objective cannot have limits, or its file cannot be read
        """
        objective = await self.update_on_disk_object(request)
        return web.json_response(objective.display)

    @aiohttp_apispec.docs(tags=['objectives'],
                          summary='Create or update an objective',
                          description='Attempt to update an objective using fields from the `ObjectiveSchema` '
                                      'in the request body. If the objective does not already exist, '
                                      'then create a new one using the `ObjectiveSchema` format. An objective that is '
                                      'shared by all teams, such as the default one, takes no limits (400).',
                          parameters=[{
                            'in': 'path',
                            'name': 'id',
                            'schema': {'type': 'string'},
                            'required': 'true',
                            'description': 'UUID of the Objective to be created or updated'
                          }])
    @aiohttp_apispec.docs(tags=['objectives'])
    @aiohttp_apispec.request_schema(ObjectiveSchema(partial=True))
    @aiohttp_apispec.response_schema(ObjectiveSchema,
                                     description='A single Objective, either newly created or updated, in ObjectiveSchema format.')
    async def create_or_update_objective(self, request: web.Request):
        """Replace an objective and its file, or create it if there is none with this id.

        :param request: its address has the id, its body the other fields of the objective
        :return: response with the objective
        :raises JsonHttpForbidden: the objective is outside the access of the caller
        :raises DataValidationError: the objective cannot have limits
        """
        objective = await self.create_or_update_on_disk_object(request)
        return web.json_response(objective.display)
