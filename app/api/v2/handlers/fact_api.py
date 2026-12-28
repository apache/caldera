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
from app.api.v2.responses import JsonHttpBadRequest, JsonHttpForbidden
from app.api.v2.schemas.base_schemas import BaseGetAllQuerySchema
from app.objects.secondclass.c_fact import Fact, FactSchema, OriginType, WILDCARD_STRING, FactUpdateRequestSchema
from app.objects.secondclass.c_relationship import Relationship, RelationshipSchema, RelationshipUpdateSchema


class FactApi(BaseObjectApi):
    """Serves `/api/v2/facts` and `/api/v2/relationships`. A caller reaches only the facts and relationships that the access of the caller allows."""

    def __init__(self, services):
        super().__init__(description='adversary', obj_class=Fact, schema=FactSchema, ram_key='facts',
                         id_property='adversary_id', auth_svc=services['auth_svc'])
        self._api_manager = FactApiManager(data_svc=services['data_svc'], file_svc=services['file_svc'],
                                           knowledge_svc=services['knowledge_svc'])

    def add_routes(self, app: web.Application):
        router = app.router
        router.add_get('/facts', self.get_facts)
        router.add_get('/relationships', self.get_relationships)
        router.add_get('/facts/{operation_id}', self.get_facts_by_operation_id)
        router.add_get('/relationships/{operation_id}', self.get_relationships_by_operation_id)
        router.add_post('/facts', self.add_facts)
        router.add_post('/relationships', self.add_relationships)
        router.add_delete('/facts', self.delete_facts)
        router.add_delete('/relationships', self.delete_relationships)
        router.add_patch('/facts', self.update_facts)
        router.add_patch('/relationships', self.update_relationships)

    @aiohttp_apispec.docs(tags=['facts'],
                          summary='Retrieve Facts',
                          description='Retrieve facts by criteria. Use fields from the `FactSchema` in the request '
                                      'body to filter retrieved facts. Only facts the user has access to are '
                                      'returned.')
    @aiohttp_apispec.querystring_schema(BaseGetAllQuerySchema)
    @aiohttp_apispec.response_schema(FactSchema(many=True, partial=True),
                                     description='Returns a list of matching facts, dumped in `FactSchema` format.')
    async def get_facts(self, request: web.Request):
        """Answer with the facts that have the values in the body. Without a body the list is empty.

        :param request: its JSON body has fields of FactSchema
        :return: JSON response with the list `found`
        :raises JsonHttpBadRequest: the body is no JSON, or has a value that a fact cannot have
        """
        access = await self.get_request_permissions(request)
        fact_data = await self._api_manager.extract_data(request)
        resp = []
        if fact_data:
            try:
                resp = await self._find_and_verify_facts(fact_data, access)
            except Exception as e:
                error_msg = f'Encountered issue retrieving fact {fact_data} - {e}'
                self.log.warning(error_msg)
                raise JsonHttpBadRequest(error_msg)
        return web.json_response(dict(found=resp))

    @aiohttp_apispec.docs(tags=['facts'],
                          summary='Retrieve Facts by operation id',
                          description='Retrieves facts associated with an operation. Returned facts will either be '
                                      'user-generated facts or learned facts.')
    @aiohttp_apispec.querystring_schema(BaseGetAllQuerySchema)
    @aiohttp_apispec.response_schema(FactSchema(many=True, partial=True),
                                     description='Returns a list of facts associated with operation_id, dumped in '
                                                 '`FactSchema` format.')
    async def get_facts_by_operation_id(self, request: web.Request):
        """Answer with the facts of one operation. The id of a fact source, an agent or a link of an agent works in the same way.

        :param request: its path has the id
        :return: JSON response with the list `found`
        :raises JsonHttpForbidden: the id belongs to something that the caller has no access to
        :raises JsonHttpBadRequest: the facts cannot be read
        """
        access = await self.get_request_permissions(request)
        operation_id = request.match_info.get('operation_id')
        self._api_manager.verify_source_access(operation_id, access)
        fact_data = {'source': operation_id}
        resp = []
        if fact_data:
            try:
                resp = await self._find_and_verify_facts(fact_data, access)
            except Exception as e:
                error_msg = f'Encountered issue retrieving facts associated with operation {operation_id} - {e}'
                self.log.warning(error_msg)
                raise JsonHttpBadRequest(error_msg)
        return web.json_response(dict(found=resp))

    @aiohttp_apispec.docs(tags=['relationships'],
                          summary="Retrieve Relationships",
                          description='Retrieve relationships by criteria. Use fields from the `RelationshipSchema` in '
                                      'the request body to filter retrieved relationships. Only relationships the '
                                      'user has access to are returned.')
    @aiohttp_apispec.response_schema(RelationshipSchema,
                                     description='Returns a list of matching relationships, dumped in '
                                     '`RelationshipSchema` format.')
    @aiohttp_apispec.querystring_schema(BaseGetAllQuerySchema)
    @aiohttp_apispec.response_schema(RelationshipSchema(many=True, partial=True))
    async def get_relationships(self, request: web.Request):
        """Answer with the relationships that have the values in the body. Without a body the list is empty.

        :param request: its JSON body has fields of RelationshipSchema
        :return: JSON response with the list `found`
        :raises JsonHttpBadRequest: the body is no JSON, or has a value that a relationship cannot have
        """
        access = await self.get_request_permissions(request)
        relationship_data = await self._api_manager.extract_data(request)
        resp = []
        if relationship_data:
            try:
                resp = await self._find_and_verify_relationships(relationship_data, access)
            except Exception as e:
                error_msg = f'Encountered issue retrieving relationship {relationship_data} - {e}'
                self.log.warning(error_msg)
                raise JsonHttpBadRequest(error_msg)
        return web.json_response(dict(found=resp))

    @aiohttp_apispec.docs(tags=['relationships'],
                          summary="Retrieve Relationships by operation id",
                          description='Retrieve relationships associated with an operation. Returned relationships '
                                      'will be either user-generated relationships or learned relationships.')
    @aiohttp_apispec.response_schema(RelationshipSchema,
                                     description='Returns a list of matching relationships, dumped in '
                                                 '`RelationshipSchema` format.')
    @aiohttp_apispec.querystring_schema(BaseGetAllQuerySchema)
    @aiohttp_apispec.response_schema(RelationshipSchema(many=True, partial=True))
    async def get_relationships_by_operation_id(self, request: web.Request):
        """Answer with the relationships of one operation. The id of a fact source, an agent or a link of an agent works in the same way.

        :param request: its path has the id
        :return: JSON response with the list `found`
        :raises JsonHttpForbidden: the id belongs to something that the caller has no access to
        :raises JsonHttpBadRequest: the relationships cannot be read
        """
        access = await self.get_request_permissions(request)
        operation_id = request.match_info.get('operation_id')
        self._api_manager.verify_source_access(operation_id, access)
        relationship_data = {'origin': operation_id}
        resp = []
        if relationship_data:
            try:
                resp = await self._find_and_verify_relationships(relationship_data, access)
            except Exception as e:
                error_msg = f'Encountered issue retrieving relationships associated with operation' \
                            f' {operation_id} - {e}'
                self.log.warning(error_msg)
                raise JsonHttpBadRequest(error_msg)
        return web.json_response(dict(found=resp))

    @aiohttp_apispec.docs(tags=['facts'],
                          summary='Create a Fact',
                          description='Create a new fact using the format provided in the `FactSchema`.')
    @aiohttp_apispec.request_schema(FactSchema)
    @aiohttp_apispec.response_schema(FactSchema, description='Returns the created fact, dumped in `FactSchema` format.')
    async def add_facts(self, request: web.Request):
        """Store one fact that a user gives. Without a `source` it belongs to no operation. Its origin type is always USER.

        :param request: its JSON body is a fact in the form of FactSchema
        :return: JSON response with the list `added`: the stored facts of users with this trait, value and source
        :raises JsonHttpForbidden: the source belongs to something that the caller has no access to
        :raises JsonHttpBadRequest: the body is no valid fact, or its operation is finished
        """
        access = await self.get_request_permissions(request)
        fact_data = await self._api_manager.extract_data(request)
        try:
            new_fact = Fact.load(fact_data)
            if 'source' not in fact_data:
                new_fact.source = WILDCARD_STRING
            new_fact.origin_type = OriginType.USER
            self._api_manager.verify_source_access(new_fact.source, access)
            await self._api_manager.verify_operation_state(new_fact)
            await self._api_manager.add_fact(new_fact, access)
            store = await self._api_manager.find_facts(criteria=dict(trait=new_fact.trait,
                                                                     value=new_fact.value,
                                                                     source=new_fact.source,
                                                                     origin_type=OriginType.USER),
                                                       access=access)
            resp = await self._api_manager.verify_fact_integrity(store)
            return web.json_response(dict(added=resp))
        except JsonHttpForbidden:
            raise
        except Exception as e:
            error_msg = f'Encountered issue saving fact {fact_data} - {e}'
            self.log.warning(error_msg)
            raise JsonHttpBadRequest(error_msg)

    @aiohttp_apispec.docs(tags=['relationships'],
                          summary='Create a Relationship',
                          description='Create a new relationship using the format provided in the '
                                      '`RelationshipSchema`.')
    @aiohttp_apispec.request_schema(RelationshipSchema)
    @aiohttp_apispec.response_schema(RelationshipSchema,
                                     description='Returns the created relationship, dumped in `RelationshipSchema` '
                                                 'format.')
    async def add_relationships(self, request: web.Request):
        """Store a relationship that a user gives, and its one or two facts. Without an `origin` they belong to no operation.

        :param request: its JSON body is a relationship in the form of RelationshipSchema
        :return: JSON response with the list `added`: the stored relationships that match it
        :raises JsonHttpForbidden: the origin belongs to something that the caller has no access to
        :raises JsonHttpBadRequest: the body is no valid relationship
        """
        access = await self.get_request_permissions(request)
        relationship_data = await self._api_manager.extract_data(request)
        try:
            origin_target = WILDCARD_STRING
            new_relationship = Relationship.load(relationship_data)
            if 'origin' in relationship_data:
                origin_target = relationship_data['origin']
            else:
                new_relationship.origin = origin_target
            shorthand = new_relationship.shorthand
            new_relationship.source.relationships = [shorthand]
            new_relationship.source.source = origin_target
            new_relationship.source.origin_type = OriginType.USER
            if 'target' in relationship_data:
                new_relationship.target.source = origin_target
                new_relationship.target.origin_type = OriginType.USER
                new_relationship.target.relationships = [shorthand]
                await self._api_manager.add_fact(new_relationship.target, access)
            await self._api_manager.add_fact(new_relationship.source, access)
            await self._api_manager.add_relationship(new_relationship, access)

            store = await self._api_manager.find_relationships(
                criteria=dict(source=new_relationship.source,
                              edge=new_relationship.edge if 'edge' in relationship_data else None,
                              target=new_relationship.target if 'target' in relationship_data else None,
                              origin=origin_target),
                access=access)
            resp = await self._api_manager.verify_relationship_integrity(store)
            return web.json_response(dict(added=resp))
        except JsonHttpForbidden:
            raise
        except Exception as e:
            error_msg = f'Encountered issue saving relationship {relationship_data} - {e}'
            self.log.warning(error_msg)
            raise JsonHttpBadRequest(error_msg)

    @aiohttp_apispec.docs(tags=['facts'],
                          summary='Delete One or More Facts',
                          description='Delete facts using the format provided in the `FactSchema`. '
                                      'This will delete all facts the user has access to that match the criteria '
                                      'specified in the payload.')
    @aiohttp_apispec.request_schema(FactSchema(partial=True))
    @aiohttp_apispec.response_schema(FactSchema,
                                     description='Returns the deleted fact(s), dumped in `FactSchema` format.')
    async def delete_facts(self, request: web.Request):
        """Delete all facts that have the values in the body and that the caller has access to, then save the state of the server.

        :param request: its JSON body has fields of FactSchema. With a `source`, only facts of exactly this source are deleted
        :return: JSON response with the list `removed`
        :raises JsonHttpBadRequest: there is no body, or the facts cannot be deleted
        """
        access = await self.get_request_permissions(request)
        fact_data = await self._api_manager.extract_data(request)
        if fact_data:
            try:
                store = await self._api_manager.delete_facts(fact_data, access)
                await self.save_state()
                resp = await self._api_manager.verify_fact_integrity(store)
                return web.json_response(dict(removed=resp))
            except Exception as e:
                self.log.warning(f'Encountered issue removing fact {fact_data} - {e}')
        raise JsonHttpBadRequest('Invalid fact data was provided.')

    @aiohttp_apispec.docs(tags=['relationships'],
                          summary='Delete One or More Relationships',
                          description=('Delete relationships using the format provided in the RelationshipSchema. '
                                       'This will delete all relationships the user has access to that match the '
                                       'criteria specified in the payload.'))
    @aiohttp_apispec.response_schema(RelationshipSchema,
                                     description='Returns the deleted relationship(s), dumped in RelationshipSchema '
                                                 'format.')
    @aiohttp_apispec.request_schema(RelationshipSchema(partial=True))
    async def delete_relationships(self, request: web.Request):
        """Delete all relationships that have the values in the body and that the caller has access to, then save the state of the server.

        :param request: its JSON body has fields of RelationshipSchema. With an `origin`, only relationships of exactly this origin are deleted
        :return: JSON response with the list `removed`
        :raises JsonHttpBadRequest: there is no body, or the relationships cannot be deleted
        """
        access = await self.get_request_permissions(request)
        relationship_data = await self._api_manager.extract_data(request)
        if relationship_data:
            try:
                store = await self._api_manager.delete_relationships(relationship_data, access)
                await self.save_state()
                resp = await self._api_manager.verify_relationship_integrity(store)
                return web.json_response(dict(removed=resp))
            except Exception as e:
                self.log.warning(f'Encountered issue removing relationship {relationship_data} - {e}')
        raise JsonHttpBadRequest('Invalid relationship data was provided.')

    @aiohttp_apispec.docs(tags=['facts'],
                          summary='Update One or More Facts',
                          description=('Update existing facts using the format provided in the `FactSchema`. '
                                       'This will update all facts the user has access to that match the criteria '
                                       'specified in the payload. '
                                       'Only fields a client may set when creating a fact can be updated; read-only '
                                       'and unknown fields in `updates` are ignored.'))
    @aiohttp_apispec.request_schema(FactUpdateRequestSchema(partial=True))
    @aiohttp_apispec.response_schema(FactSchema,
                                     description='Returns the updated fact(s), dumped in `FactSchema` format.')
    async def update_facts(self, request: web.Request):
        """Change all facts that fit and that the caller has access to. Fields that a client cannot set are ignored.

        :param request: its JSON body has `criteria`, the values to look for, and `updates`, the new values
        :return: JSON response with the list `updated`
        :raises JsonHttpForbidden: the new `source` belongs to something that the caller has no access to
        :raises JsonHttpBadRequest: one of the two is missing, or a new value is not valid
        """
        access = await self.get_request_permissions(request)
        fact_data = await self._api_manager.extract_data(request)
        if 'criteria' in fact_data and 'updates' in fact_data:
            try:
                updates = self._api_manager.filter_fact_updates(fact_data['updates'])
                store = await self._api_manager.update_facts(fact_data['criteria'], updates, access)
                resp = await self._api_manager.verify_fact_integrity(store)
                return web.json_response(dict(updated=resp))
            except JsonHttpForbidden:
                raise
            except Exception as e:
                error_msg = f'Encountered issue updating fact {fact_data} - {e}'
                self.log.warning(error_msg)
                raise JsonHttpBadRequest(error_msg)
        raise JsonHttpBadRequest("Need a 'criteria' to match on and 'updates' to apply.")

    @aiohttp_apispec.docs(tags=['relationships'],
                          summary='Update One or More Relationships',
                          description=('Update existing relationships using the format provided in the '
                                       '`RelationshipSchema`. This will update all relationships the user has access '
                                       'to that match the criteria specified in the payload. Only fields a client may '
                                       'set when '
                                       'creating a relationship, or a fact for `source` and `target`, can be updated. '
                                       'Read-only fields in `updates` are ignored, as are unknown fields of the '
                                       '`source` and `target` facts; unknown relationship fields are rejected.'))
    @aiohttp_apispec.request_schema(RelationshipUpdateSchema(partial=True))
    @aiohttp_apispec.response_schema(RelationshipSchema,
                                     description='Returns the updated relationship(s), dumped in `RelationshipSchema` '
                                                 'format.')
    async def update_relationships(self, request: web.Request):
        """Change all relationships that fit and that the caller has access to. Read-only fields are ignored.

        :param request: its JSON body has `criteria`, the values to look for, and `updates`, the new values, also for the facts in `source` and `target`
        :return: JSON response with the list `updated`
        :raises JsonHttpForbidden: a new origin or source belongs to something that the caller has no access to
        :raises JsonHttpBadRequest: one of the two is missing, or a new value is not valid
        """
        access = await self.get_request_permissions(request)
        relationship_data = await self._api_manager.extract_data(request)
        if 'criteria' in relationship_data and 'updates' in relationship_data:
            try:
                updates = self._api_manager.filter_relationship_updates(relationship_data['updates'])
                store = await self._api_manager.update_relationships(relationship_data['criteria'], updates, access)
                resp = await self._api_manager.verify_relationship_integrity(store)
                return web.json_response(dict(updated=resp))
            except JsonHttpForbidden:
                raise
            except Exception as e:
                error_msg = f'Encountered issue updating relationship {relationship_data} - {e}'
                self.log.warning(error_msg)
                raise JsonHttpBadRequest(error_msg)
        raise JsonHttpBadRequest("Need a 'criteria' to match on and 'updates' to apply.")

    async def _find_and_verify_facts(self, fact_data: dict, access: dict):
        """Find the stored facts for a read request.

        :param fact_data: fields that a fact must have, with their values; an empty mapping matches all facts
        :param access: access of the caller; facts outside of it are left out
        :return: the facts in the form that the API shows; one that cannot be shown is logged and left out
        :raises marshmallow.ValidationError: fact_data has a field or a value that a fact cannot have
        """
        FactSchema(partial=True).load(fact_data)
        store = await self._api_manager.find_facts(fact_data, access)
        return await self._api_manager.verify_fact_integrity(store)

    async def _find_and_verify_relationships(self, relationship_data: dict, access: dict):
        """Find the stored relationships for a read request.

        :param relationship_data: fields that a relationship must have, with their values; an empty mapping matches all relationships
        :param access: access of the caller; relationships outside of it are left out
        :return: the relationships in the form that the API shows; one that cannot be shown is logged and left out
        :raises marshmallow.ValidationError: relationship_data has a field or a value that a relationship cannot have
        """
        RelationshipSchema(partial=True).load(relationship_data)
        store = await self._api_manager.find_relationships(relationship_data, access)
        return await self._api_manager.verify_relationship_integrity(store)
