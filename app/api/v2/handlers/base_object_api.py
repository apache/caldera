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

import abc

from aiohttp import web

from app.api.v2.handlers.base_api import BaseApi
from app.api.v2.responses import JsonHttpBadRequest, JsonHttpForbidden, JsonHttpNotFound


class BaseObjectApi(BaseApi):
    """Base of the handlers for one kind of object, such as abilities. It reads the request and the access of the caller, and its manager does the work.

    A subclass says in `__init__` which kind it is for, sets `_api_manager`, and adds its routes.
    """

    def __init__(self, description, obj_class, schema, ram_key, id_property, auth_svc, logger=None):
        super().__init__(auth_svc=auth_svc, logger=logger)

        self.description = description
        self.obj_class = obj_class
        self.schema = schema
        self.ram_key = ram_key
        self.id_property = id_property

        self._api_manager = None

    @abc.abstractmethod
    def add_routes(self, app: web.Application):
        raise NotImplementedError

    async def get_all_objects(self, request: web.Request):
        access = await self.get_request_permissions(request)

        sort = request['querystring'].get('sort', 'name')
        include = request['querystring'].get('include')
        exclude = request['querystring'].get('exclude')

        return self._api_manager.find_and_dump_objects(self.ram_key, access, sort, include, exclude)

    async def get_object(self, request: web.Request):
        data, access, obj_id, query, search = await self._parse_common_data_from_request(request)

        obj = self._api_manager.find_object(self.ram_key, query)
        if not obj:
            raise JsonHttpNotFound(f'{self.description.capitalize()} not found: {obj_id}')
        elif obj.access not in access['access']:
            raise JsonHttpForbidden(f'Cannot view {self.description} due to insufficient permissions: {obj_id}')

        include = request['querystring'].get('include')
        exclude = request['querystring'].get('exclude')

        return self._api_manager.dump_object_with_filters(obj, include, exclude)

    async def create_object(self, request: web.Request):
        """Create an object from the body of a request, in memory only.

        :param request: the request, its body in the form of the schema of this kind
        :return: the stored object
        :raises JsonHttpBadRequest: an object with this id exists already
        """
        data = self.load_json(await request.text())

        await self._error_if_object_with_id_exists(data.get(self.id_property))

        access = await self.get_request_permissions(request)
        return self._api_manager.create_object_from_schema(self.schema, data, access)

    async def create_on_disk_object(self, request: web.Request):
        """Create an object from the body of a request, with a file in the data folder.

        :param request: the request, its body in the form of the schema of this kind
        :return: the object as it was loaded from its file
        :raises JsonHttpBadRequest: an object with this id exists already
        """
        data = self.load_json(await request.text())

        await self._error_if_object_with_id_exists(data.get(self.id_property))

        access = await self.get_request_permissions(request)
        obj = await self._api_manager.create_on_disk_object(data, access, self.ram_key, self.id_property,
                                                            self.obj_class)
        return obj

    async def _error_if_object_with_id_exists(self, obj_id: str):
        """Throw an error if an object (of the same type) exists with the given id"""
        if obj_id:
            search = {self.id_property: obj_id}
            if self._api_manager.find_object(self.ram_key, search):
                raise JsonHttpBadRequest(f'{self.description.capitalize()} with given id already exists: {obj_id}')

    async def update_object(self, request: web.Request):
        data, access, obj_id, query, search = await self._parse_common_data_from_request(request)

        obj = self._api_manager.find_and_update_object(self.ram_key, data, search)
        if not obj:
            raise JsonHttpNotFound(f'{self.description.capitalize()} not found: {obj_id}')
        return obj

    async def update_on_disk_object(self, request: web.Request):
        data, access, obj_id, query, search = await self._parse_common_data_from_request(request)

        obj = await self._api_manager.find_and_update_on_disk_object(data, search, self.ram_key, self.id_property,
                                                                     self.obj_class)
        if not obj:
            raise JsonHttpNotFound(f'{self.description.capitalize()} not found: {obj_id}')
        return obj

    async def create_or_update_object(self, request: web.Request):
        data, access, obj_id, query, search = await self._parse_common_data_from_request(request)

        matched_obj = self._api_manager.find_object(self.ram_key, query)
        if matched_obj and matched_obj.access not in access['access']:
            raise JsonHttpForbidden(f'Cannot update {self.description} due to insufficient permissions: {obj_id}')

        return self._api_manager.create_object_from_schema(self.schema, data, access)

    async def create_or_update_on_disk_object(self, request: web.Request):
        data, access, obj_id, query, search = await self._parse_common_data_from_request(request)

        matched_obj = self._api_manager.find_object(self.ram_key, query)
        if not matched_obj:
            obj = await self._api_manager.create_on_disk_object(data, access, self.ram_key, self.id_property,
                                                                self.obj_class)
        else:
            if matched_obj.access in access['access']:
                obj = await self._api_manager.replace_on_disk_object(matched_obj, data, self.ram_key, self.id_property)
            else:
                raise JsonHttpForbidden(f'Cannot update {self.description} due to insufficient permissions: {obj_id}')

        return obj

    async def delete_object(self, request: web.Request):
        """Delete an object that has no file, and save the state.

        :param request: the request, with the id of the object in its address
        :raises JsonHttpNotFound: the caller has no object with this id
        """
        await self._remove_from_memory(await self._get_id_to_delete(request))

    async def delete_on_disk_object(self, request: web.Request):
        """The file goes first: if it cannot be removed, the object is still there and can be deleted again."""
        obj_id = await self._get_id_to_delete(request)
        await self._api_manager.remove_object_from_disk_by_id(identifier=obj_id, ram_key=self.ram_key)
        await self._remove_from_memory(obj_id)

    async def _get_id_to_delete(self, request: web.Request) -> str:
        """Read the id of the object to delete from the path of the request.

        :param request: its path holds the id, its sender has to have access to the object
        :return: the id
        :raises JsonHttpNotFound: no object has this id, or none that the sender has access to
        """
        obj_id = request.match_info.get(self.id_property)
        access = await self.get_request_permissions(request)
        if not self._api_manager.find_object(self.ram_key, {self.id_property: obj_id, **access}):
            raise JsonHttpNotFound(f'{self.description.capitalize()} not found: {obj_id}')
        return obj_id

    async def _remove_from_memory(self, obj_id: str):
        """Take the object with the id obj_id out of memory and save the state of the server, so that a restart does not bring it back."""
        await self._api_manager.remove_object_from_memory_by_id(identifier=obj_id, ram_key=self.ram_key,
                                                                id_property=self.id_property)
        await self.save_state()

    async def _parse_common_data_from_request(self, request) -> (dict, dict, str, dict, dict):
        """Read what the methods for one object need from a request. An id in the path replaces one in the body.

        :param request: its body is empty or a JSON object, its path can hold the id
        :return: the data of the body, the access of the sender, the id ('' without one), the criteria for the id alone, and those for the id with the access
        """
        data = {}
        raw_body = await request.text()
        if raw_body:
            data = self.load_json(raw_body)

        obj_id = request.match_info.get(self.id_property, '')
        if obj_id:
            data[self.id_property] = obj_id

        access = await self.get_request_permissions(request)
        query = {self.id_property: obj_id}
        search = {**query, **access}

        return data, access, obj_id, query, search
