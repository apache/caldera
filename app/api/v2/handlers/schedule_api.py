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
from app.api.v2.managers.schedule_api_manager import ScheduleApiManager
from app.api.v2.responses import JsonHttpForbidden
from app.api.v2.schemas.base_schemas import BaseGetAllQuerySchema, BaseGetOneQuerySchema
from app.objects.c_schedule import Schedule, ScheduleSchema
from app.utility.base_world import BaseWorld


class ScheduleApi(BaseObjectApi):
    """The routes below /api/v2/schedules: list, read, create, change, replace and delete the schedules that start operations."""

    def __init__(self, services):
        super().__init__(description='schedule', obj_class=Schedule, schema=ScheduleSchema, ram_key='schedules',
                         id_property='id', auth_svc=services['auth_svc'])
        self._api_manager = ScheduleApiManager(services)
        self._rest_svc = services['rest_svc']

    def add_routes(self, app: web.Application):
        router = app.router
        router.add_get('/schedules', self.get_schedules)
        router.add_get('/schedules/{id}', self.get_schedule_by_id)
        router.add_post('/schedules', self.create_schedule)
        router.add_patch('/schedules/{id}', self.update_schedule)
        router.add_put('/schedules/{id}', self.create_or_update_schedule)
        router.add_delete('/schedules/{id}', self.delete_schedule)

    @aiohttp_apispec.docs(tags=['schedules'], summary='Retrieve Schedules', description='Returns all stored schedules.')
    @aiohttp_apispec.querystring_schema(BaseGetAllQuerySchema)
    @aiohttp_apispec.response_schema(ScheduleSchema(many=True, partial=True),
                                     description='The response is a list of all scheduled operations.')
    async def get_schedules(self, request: web.Request):
        schedules = await self.get_all_objects(request)
        return web.json_response(schedules)

    @aiohttp_apispec.docs(tags=['schedules'], summary='Retrieve Schedule',
                          parameters=[{
                              'in': 'path',
                              'name': 'id',
                              'schema': {'type': 'string'},
                              'required': 'true',
                              'description': 'UUID of the Schedule to be retrieved.'
                          }],
                          description='Retrieves Schedule by UUID, as specified by {id} in the request url.')
    @aiohttp_apispec.querystring_schema(BaseGetOneQuerySchema)
    @aiohttp_apispec.response_schema(ScheduleSchema(partial=True),
                                     description='The response is a single dumped Scheduled object.')
    async def get_schedule_by_id(self, request: web.Request):
        schedule = await self.get_object(request)
        return web.json_response(schedule)

    @aiohttp_apispec.docs(tags=['schedules'], summary='Create Schedule',
                          description='Use fields from the ScheduleSchema in the request body '
                                      'to create a new Schedule.')
    @aiohttp_apispec.request_schema(ScheduleSchema())
    @aiohttp_apispec.response_schema(ScheduleSchema, description='The response is a dump of the newly '
                                                                 'created Schedule object.')
    async def create_schedule(self, request: web.Request):
        """Create a schedule from the request and save the state of the server, so that it is there after a restart.

        :param request: its body has the fields of a schedule
        :return: response with the new schedule
        :raises JsonHttpBadRequest: the id is taken, or the operation in the task cannot be made
        """
        schedule = await self.create_object(request)
        await self.save_state()
        return web.json_response(schedule.display)

    @aiohttp_apispec.docs(tags=['schedules'], summary='Update Schedule',
                          parameters=[{
                              'in': 'path',
                              'name': 'id',
                              'schema': {'type': 'string'},
                              'required': 'true',
                              'description': 'UUID of the Schedule to be retrieved.'
                          }],
                          description='Use fields from the ScheduleSchema in the request body '
                                      'to update an existing Schedule.')
    @aiohttp_apispec.request_schema(ScheduleSchema(partial=True, only=['schedule', 'task.autonomous', 'task.state',
                                                                       'task.obfuscator']))
    @aiohttp_apispec.response_schema(ScheduleSchema, description='The response is a dump of the newly '
                                                                 'updated Schedule object.')
    async def update_schedule(self, request: web.Request):
        """Change the given fields of a schedule and save the state of the server, so that the change is there after a restart.

        :param request: its address has the id, its body the new values
        :return: response with the whole schedule
        :raises JsonHttpNotFound: the caller has no such schedule
        :raises JsonHttpBadRequest: the operation cannot have such an obfuscator
        """
        schedule = await self.update_object(request)
        await self.save_state()
        return web.json_response(schedule.display)

    @aiohttp_apispec.docs(tags=['schedules'], summary='Replace Schedule',
                          parameters=[{
                              'in': 'path',
                              'name': 'id',
                              'schema': {'type': 'string'},
                              'required': 'true',
                              'description': 'UUID of the Schedule to be retrieved.'
                          }],
                          description='Use fields from the ScheduleSchema in the request body '
                                      'to replace an existing Schedule or create a new Schedule. The whole task is '
                                      'replaced: a field of it that is left out gets its default, as in a new Schedule.')
    @aiohttp_apispec.request_schema(ScheduleSchema(partial=True, exclude=['id']))
    @aiohttp_apispec.response_schema(ScheduleSchema, description='The response is a dump of the newly '
                                                                 'replaced Schedule object.')
    async def create_or_update_schedule(self, request: web.Request):
        """Replace a schedule, or create it if there is none with this id, and save the state of the server, so that it is there after a restart.

        :param request: its address has the id, its body the other fields of the schedule
        :return: response with the schedule
        :raises JsonHttpForbidden: the schedule is outside the access of the caller
        :raises JsonHttpBadRequest: the operation in the task cannot be made
        """
        schedule = await self.create_or_update_object(request)
        await self.save_state()
        return web.json_response(schedule.display)

    @aiohttp_apispec.docs(tags=['schedules'], summary='Delete Schedule',
                          parameters=[{
                              'in': 'path',
                              'name': 'id',
                              'schema': {'type': 'string'},
                              'required': 'true',
                              'description': 'UUID of the Schedule to be retrieved.'
                          }],
                          description='Deletes a Schedule object from the data service.')
    @aiohttp_apispec.response_schema(ScheduleSchema,
                                     description='Returns HTTP 204 No Content status code if '
                                                 'Schedule is deleted successfully.')
    async def delete_schedule(self, request: web.Request):
        await self.delete_object(request)
        return web.HTTPNoContent()

    '''Overridden Methods'''

    async def create_object(self, request: web.Request):
        """Create and store the schedule of a request, with the defaults of an operation for what its task leaves out.

        :param request: its body has the fields of a schedule
        :return: the stored Schedule
        :raises JsonHttpBadRequest: the id is taken, or the operation in the task cannot be made
        """
        data = self.load_json(await request.text())
        await self._error_if_object_with_id_exists(data.get(self.id_property))
        access = await self.get_request_permissions(request)
        return await self._create_and_dump_schedule(data, access)

    async def create_or_update_object(self, request: web.Request):
        """Replace or create the schedule of a request. A replaced one keeps its team, and the operations it starts run for that team.

        :param request: its address has the id, its body the other fields of the schedule
        :return: the stored Schedule
        :raises JsonHttpForbidden: the schedule is outside the access of the caller
        :raises JsonHttpBadRequest: the operation in the task cannot be made
        """
        data, access, obj_id, query, search = await self._parse_common_data_from_request(request)
        matched_obj = self._api_manager.find_object(self.ram_key, query)
        if matched_obj and matched_obj.access not in access['access']:
            raise JsonHttpForbidden(f'Cannot update {self.description} due to insufficient permissions: {obj_id}')
        return await self._create_and_dump_schedule(data, access, matched_obj)

    '''Private Methods'''

    async def _create_and_dump_schedule(self, data: dict, access: BaseWorld.Access, existing: Schedule = None):
        """Check the task of a schedule, set it up as an operation, and store the schedule.

        :param data: fields of the schedule from the request; its `task` is replaced by the complete operation
        :param access: access of the caller. A schedule that exists and belongs to a team keeps the access of that team
        :param existing: the stored schedule to replace, or None to make a new one
        :return: the stored Schedule
        :raises JsonHttpBadRequest: the request has no task, or its settings are not valid
        """
        if existing and existing.access != BaseWorld.Access.APP:
            access = dict(access=(existing.access,))  # its operations run for its team, whoever else the caller belongs to
        operation = await self._api_manager.validate_and_setup_task(data.get('task'), access, existing and existing.task)
        data['task'] = operation.schema.dump(operation)
        if existing:
            return self._api_manager.replace_schedule(existing, data)
        return self._api_manager.create_object_from_schema(self.schema, data, access)
