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
from app.api.v2.managers.fact_api_manager import FactApiManager
from app.api.v2.managers.fact_source_manager import FactSourceApiManager
from app.api.v2.schemas.base_schemas import BaseGetAllQuerySchema, BaseGetOneQuerySchema
from app.objects.c_source import Source, SourceSchema


class FactSourceApi(BaseObjectApi):
    """Serves `/api/v2/sources`: list, show, create, change and delete fact sources and their files."""

    def __init__(self, services):
        """Serves the endpoints for fact sources. A second manager removes the stored facts and relationships of a deleted source.

        :param services: services of the server by name; needs auth_svc, data_svc, file_svc and knowledge_svc
        """
        super().__init__(description='Fact Source', obj_class=Source, schema=SourceSchema, ram_key='sources',
                         id_property='id', auth_svc=services['auth_svc'])
        self._api_manager = FactSourceApiManager(data_svc=services['data_svc'], file_svc=services['file_svc'], knowledge_svc=services['knowledge_svc'])
        self._fact_api_manager = FactApiManager(data_svc=services['data_svc'], file_svc=services['file_svc'],
                                                knowledge_svc=services['knowledge_svc'])

    def add_routes(self, app: web.Application):
        router = app.router
        router.add_get('/sources', self.get_fact_sources)
        router.add_get('/sources/{id}', self.get_fact_source_by_id)
        router.add_post('/sources', self.create_fact_source)
        router.add_patch('/sources/{id}', self.update_fact_source)
        router.add_put('/sources/{id}', self.create_or_update_source)
        router.add_delete('/sources/{id}', self.delete_source)

    @aiohttp_apispec.docs(tags=['sources'],
                          summary='Retrieve all Fact Sources.',
                          description='Returns a list of all Fact Sources, including custom-created ones.')
    @aiohttp_apispec.querystring_schema(BaseGetAllQuerySchema)
    @aiohttp_apispec.response_schema(SourceSchema(many=True, partial=True), description='Returns a list of all Sources dumped in SourceSchema format.')
    async def get_fact_sources(self, request: web.Request):
        sources = await self.get_all_objects(request)
        return web.json_response(sources)

    @aiohttp_apispec.docs(tags=['sources'],
                          summary='Retrieve a Fact Source by its id.',
                          description='Returns a Fact Source, given a source id.',
                          parameters=[{
                              'in': 'path',
                              'name': 'id',
                              'description': 'The id of the Fact Source',
                              'schema': {'type': 'string'},
                              'required': 'true'
                            }])
    @aiohttp_apispec.querystring_schema(BaseGetOneQuerySchema)
    @aiohttp_apispec.response_schema(SourceSchema(partial=True), description='Returns a single Source dumped in SourceSchema format.')
    async def get_fact_source_by_id(self, request: web.Request):
        source = await self.get_object(request)
        return web.json_response(source)

    @aiohttp_apispec.docs(tags=['sources'],
                          summary='Create a Fact Source.',
                          description='Create a new Fact Source using the format provided in the SourceSchema. One without an id gets a new id.')
    @aiohttp_apispec.docs(tags=['sources'])
    @aiohttp_apispec.request_schema(SourceSchema(partial=('id',)))
    @aiohttp_apispec.response_schema(SourceSchema, description='Returns a single Source dumped in SourceSchema format.')
    async def create_fact_source(self, request: web.Request):
        """Create a fact source and write its file.

        :param request: its JSON body has fields of SourceSchema; without an `id` the source gets a new one
        :return: JSON response with the fact source
        :raises JsonHttpBadRequest: the id is in use, also by an operation, an agent or a link
        """
        source = await self.create_on_disk_object(request)
        return web.json_response(source.display)

    @aiohttp_apispec.docs(tags=['sources'],
                          summary='Update an existing Fact Source.',
                          description='Returns an updated Fact Source. All fields in a Fact Source can be updated, except for "id".',
                          parameters=[{
                            'in': 'path',
                            'name': 'id',
                            'description': 'The id of the Fact Source.',
                            'schema': {'type': 'string'},
                            'required': 'true'
                          }])
    @aiohttp_apispec.request_schema(SourceSchema(partial=True))
    @aiohttp_apispec.response_schema(SourceSchema, description='Returns a single Source dumped in SourceSchema format.')
    async def update_fact_source(self, request: web.Request):
        """Change the fields of a fact source that the body has, and write its file.

        :param request: its path has the id of the fact source, its JSON body fields of SourceSchema
        :return: JSON response with the fact source
        :raises JsonHttpNotFound: the caller has no fact source with this id
        """
        source = await self.update_on_disk_object(request)
        return web.json_response(source.display)

    @aiohttp_apispec.docs(tags=['sources'],
                          summary='Update an existing or create a new Fact Source.',
                          description='Use fields from the SourceSchema in the request body to replace an existing Fact Source or create a new Fact Source.',
                          parameters=[{
                            'in': 'path',
                            'name': 'id',
                            'description': 'The id of the Fact Source.',
                            'schema': {'type': 'string'},
                            'required': 'true'
                          }])
    @aiohttp_apispec.request_schema(SourceSchema(partial=True))
    @aiohttp_apispec.response_schema(SourceSchema, description='Returns a single Source dumped in SourceSchema format.')
    async def create_or_update_source(self, request: web.Request):
        source = await self.create_or_update_on_disk_object(request)
        return web.json_response(source.display)

    @aiohttp_apispec.docs(tags=['sources'],
                          summary='Delete an existing Fact Source.',
                          description='Delete a Fact Source, given its id.',
                          parameters=[{
                                'in': 'path',
                                'name': 'id',
                                'description': 'The id of the Fact Source to be deleted.',
                                'schema': {'type': 'string'},
                                'required': 'true'
                              }])
    @aiohttp_apispec.response_schema(SourceSchema, description='Returns DELETE status.')
    async def delete_source(self, request: web.Request):
        """Delete a fact source with its file, and the stored facts and relationships that name it. The state of the server is saved.

        :param request: its path has the id of the fact source
        :return: an empty response with status 204
        :raises JsonHttpNotFound: the caller has no fact source with this id
        """
        await self.delete_on_disk_object(request)
        access = await self.get_request_permissions(request)
        await self._fact_api_manager.delete_facts(dict(source=request.match_info.get('id')), access)
        await self._fact_api_manager.delete_relationships(dict(origin=request.match_info.get('id')), access)
        await self.save_state()
        return web.HTTPNoContent()
