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
from app.api.v2.managers.operation_api_manager import DEFAULT_PLANNER, DEFAULT_SOURCE, NO_ADVERSARY, OperationApiManager
from app.api.v2.responses import JsonHttpNotFound
from app.api.v2.schemas.base_schemas import BaseGetAllQuerySchema, BaseGetOneQuerySchema
from app.api.v2.schemas.link_result_schema import LinkResultSchema
from app.api.v2.schemas.operation_steps_schemas import OperationHostsSchema, OperationStepsSchema
from app.objects.c_operation import Operation, OperationSchema, OperationSchemaAlt, OperationOutputRequestSchema
from app.objects.secondclass.c_link import DetectionSchema, LinkSchema


class OperationApi(BaseObjectApi):
    """The requests below /api/v2/operations: operations with their reports, steps, hosts, links and potential links. OperationApiManager does the work."""

    def __init__(self, services):
        """Set up the handlers for operations, with a manager for operations and one for their facts and relationships.

        :param services: the running services by name
        """
        super().__init__(description='operation', obj_class=Operation, schema=OperationSchema, ram_key='operations',
                         id_property='id', auth_svc=services['auth_svc'])
        self._api_manager = OperationApiManager(services)
        self._fact_api_manager = FactApiManager(data_svc=services['data_svc'], file_svc=services['file_svc'],
                                                knowledge_svc=services['knowledge_svc'])

    def add_routes(self, app: web.Application):
        """Register the routes for operations and their links on `app`, the application of the v2 API."""
        router = app.router
        router.add_get('/operations', self.get_operations)
        router.add_get('/operations/summary', self.get_operations_summary)
        router.add_get('/operations/{id}', self.get_operation_by_id)
        router.add_post('/operations', self.create_operation)
        router.add_patch('/operations/{id}', self.update_operation)
        router.add_delete('/operations/{id}', self.delete_operation)
        router.add_post('/operations/{id}/report', self.get_operation_report)
        router.add_post('/operations/{id}/event-logs', self.get_operation_event_logs)
        router.add_get('/operations/{id}/hosts', self.get_operation_hosts)
        router.add_get('/operations/{id}/steps', self.get_operation_steps)
        router.add_get('/operations/{id}/links', self.get_operation_links)
        router.add_get('/operations/{id}/links/{link_id}', self.get_operation_link)
        router.add_get('/operations/{id}/links/{link_id}/result', self.get_operation_link_result)
        router.add_patch('/operations/{id}/links/{link_id}', self.update_operation_link)
        router.add_put('/operations/{id}/links/{link_id}/detection', self.set_operation_link_detection)
        router.add_post('/operations/{id}/potential-links', self.create_potential_link)
        router.add_get('/operations/{id}/potential-links', self.get_potential_links)
        router.add_get('/operations/{id}/potential-links/{paw}', self.get_potential_links_by_paw)

    @aiohttp_apispec.docs(tags=['operations'],
                          summary='Retrieve operations',
                          description='Retrieve all Caldera operations from memory.  Use fields from the '
                                      '`BaseGetAllQuerySchema` in the request body to filter.')
    @aiohttp_apispec.querystring_schema(BaseGetAllQuerySchema)
    @aiohttp_apispec.response_schema(OperationSchema(many=True, partial=True),
                                     description='The response is a list of all operations.')
    async def get_operations(self, request: web.Request):
        operations = await self.get_all_objects(request)
        return web.json_response(operations)

    @aiohttp_apispec.docs(tags=['operations'],
                          summary='Retrieve an operation by operation id',
                          description='Retrieve one Caldera operation from memory based on the operation id (String '
                                      'UUID).  Use fields from the `BaseGetOneQuerySchema` in the request body to add '
                                      '`include` and `exclude` filters.',
                          parameters=[{
                              'in': 'path',
                              'name': 'id',
                              'schema': {'type': 'string'},
                              'required': 'true',
                              'description': 'UUID of the Operation object to be retrieved.'
                          }])
    @aiohttp_apispec.querystring_schema(BaseGetOneQuerySchema)
    @aiohttp_apispec.response_schema(OperationSchema(partial=True),
                                     description='The response is the operation with the specified id, if any.')
    async def get_operation_by_id(self, request: web.Request):
        operation = await self.get_object(request)
        return web.json_response(operation)

    @aiohttp_apispec.docs(tags=['operations'],
                          summary='Retrieve operations (alternate)',
                          description='Retrieve all Caldera operations from memory, with an alternate selection'
                                      ' of properties. Use fields from the `BaseGetAllQuerySchema` in the request'
                                      ' body to filter.')
    @aiohttp_apispec.querystring_schema(BaseGetAllQuerySchema)
    @aiohttp_apispec.response_schema(OperationSchemaAlt(many=True, partial=True),
                                     description='The response is a list of all operations.')
    async def get_operations_summary(self, request: web.Request):
        """Answer with all operations that the caller may access, each with its agents and hosts, but without chain, host group, source and visibility.

        :param request: the request; `sort`, `include` and `exclude` in its query choose the order and the fields
        :return: json response with a list, sorted by name if the query says nothing else
        """
        remove_props = ['chain', 'host_group', 'source', 'visibility']
        access = await self.get_request_permissions(request)
        query = request['querystring']
        operations_mod = []
        # The filters come last: they choose the fields of the answer, not what the agents and hosts are made of.
        for op in self._api_manager.find_and_dump_objects(self.ram_key, access, query.get('sort', 'name')):
            agents, hosts = self._api_manager.get_agents(op), await self._api_manager.get_hosts(op, access)
            shown = self._api_manager.filter_fields(op, query.get('include'), [*query.get('exclude', ()), *remove_props])
            operations_mod.append(dict(shown, agents=agents, hosts=hosts))
        return web.json_response(operations_mod)

    @aiohttp_apispec.docs(tags=['operations'],
                          summary='Create a new Caldera operation record',
                          description='Create a new Caldera operation using the format provided in the '
                                      '`OperationSchema`. Required schema fields are as follows: "name", '
                                      '"adversary.adversary_id", "planner.id", and "source.id". An operation is '
                                      'refused if its adversary does not exist, or if the objective of the adversary '
                                      'does not exist or cannot be read. Without an adversary, or with the id '
                                      f'"{NO_ADVERSARY}", it starts with an empty profile. Without a planner or a source '
                                      f'it takes the one named {DEFAULT_PLANNER} or {DEFAULT_SOURCE}. One that is given '
                                      'without an id, or with an id that does not exist, is refused.')
    @aiohttp_apispec.request_schema(OperationSchema)
    @aiohttp_apispec.response_schema(OperationSchema,
                                     description='The response is the newly-created operation report.')
    async def create_operation(self, request: web.Request):
        """Create an operation from the body of a request, start it and save the state.

        :param request: the request, its body in the form of OperationSchema
        :return: json response with the new operation
        :raises JsonHttpBadRequest: the id is in use, or the operation cannot start with these values
        """
        operation = await self.create_object(request)
        await self.save_state()
        return web.json_response(operation.display)

    @aiohttp_apispec.docs(tags=['operations'],
                          summary='Update fields within an operation',
                          description='Update one Caldera operation in memory based on the operation id (String '
                                      'UUID). The `state`, `autonomous` and `obfuscator` fields in the operation '
                                      'object may be edited in the request body using the `OperationSchema`. The '
                                      '`limits` in the `objective` may be added or lowered, never raised.',
                          parameters=[{
                              'in': 'path',
                              'name': 'id',
                              'schema': {'type': 'string'},
                              'required': 'true',
                              'description': 'UUID of the Operation object to be retrieved.'
                          }])
    @aiohttp_apispec.request_schema(OperationSchema(partial=True, only=['state', 'autonomous', 'obfuscator']))
    @aiohttp_apispec.response_schema(OperationSchema(partial=True),
                                     description='The response is the updated operation, including user modifications.')
    async def update_operation(self, request: web.Request):
        """Change an operation that has not finished, for example its state, autonomy, obfuscator or limits, and save the state.

        :param request: the request, with the id of the operation in its address and the new values in its body
        :return: json response with the operation after the change
        :raises JsonHttpNotFound: the caller has no operation with this id
        :raises JsonHttpBadRequest: the operation has finished, or a value cannot be used
        :raises JsonHttpForbidden: a limit would be raised
        """
        operation = await self.update_object(request)
        await self.save_state()
        return web.json_response(operation.display)

    @aiohttp_apispec.docs(tags=['operations'],
                          summary='Delete an operation by operation id',
                          description='Delete one Caldera operation based on the operation id (String UUID), with the '
                                      'results of its commands, the facts that it has learned, and a fact source '
                                      'of the same owner with the id of the operation.',
                          parameters=[{
                              'in': 'path',
                              'name': 'id',
                              'schema': {'type': 'string'},
                              'required': 'true',
                              'description': 'UUID of the Operation object to be retrieved.'
                          }])
    @aiohttp_apispec.response_schema(OperationSchema,
                                     description='There is an empty response from a successful delete request.')
    async def delete_operation(self, request: web.Request):
        """Delete an operation with its results, facts and relationships, and save the state.

        :param request: the request, with the id of the operation in its address
        :return: empty response with status 204
        :raises JsonHttpNotFound: the caller has no operation with this id
        """
        operation_id = request.match_info.get('id')
        access = await self.get_request_permissions(request)
        await self._api_manager.delete_operation(operation_id, access)
        await self._fact_api_manager.delete_facts(dict(source=operation_id), access)
        await self._fact_api_manager.delete_relationships(dict(origin=operation_id), access)
        await self.save_state()
        return web.HTTPNoContent()

    @aiohttp_apispec.docs(tags=['operations'],
                          summary='Get Operation Report',
                          description='Retrieves the report for a given operation_id.',
                          parameters=[{
                              'in': 'path',
                              'name': 'id',
                              'operation_id': 'Unique ID for operation',
                              'access': 'Format for report',
                              'output': 'Boolean for Agent Output in report',
                              'schema': {'type': 'string'},
                              'required': 'true'
                          }])
    @aiohttp_apispec.querystring_schema(BaseGetOneQuerySchema)
    @aiohttp_apispec.request_schema(OperationOutputRequestSchema)
    @aiohttp_apispec.response_schema(OperationOutputRequestSchema)
    async def get_operation_report(self, request: web.Request):
        operation_id = request.match_info.get('id')
        access = await self.get_request_permissions(request)
        output = await self._read_output_parameter_(request)
        report = await self._api_manager.get_operation_report(operation_id, access, output)
        return web.json_response(report)

    @aiohttp_apispec.docs(tags=['operations'],
                          summary='Get Operation Event Logs',
                          description='Retrieves the event logs for a given operation_id.',
                          parameters=[{
                                'in': 'path',
                                'name': 'id',
                                'operation_id': 'Unique ID for operation',
                                'access': 'Format for report',
                                'output': 'Boolean for Agent Output in report',
                                'schema': {'type': 'string'},
                                'required': 'true'
                          }])
    @aiohttp_apispec.querystring_schema(BaseGetOneQuerySchema)
    @aiohttp_apispec.request_schema(OperationOutputRequestSchema)
    @aiohttp_apispec.response_schema(OperationOutputRequestSchema)
    async def get_operation_event_logs(self, request: web.Request):
        operation_id = request.match_info.get('id')
        access = await self.get_request_permissions(request)
        output = await self._read_output_parameter_(request)
        report = await self._api_manager.get_operation_event_logs(operation_id, access, output)
        return web.json_response(report)

    @aiohttp_apispec.docs(tags=['operations'],
                          summary='Retrieve the results of an operation, step by step',
                          description='Retrieve the steps of the adversary profile as they were when the operation '
                                      'started, each with the commands it led to on every agent, and why the other '
                                      'agents got no command. Commands that belong to no step are in `other_runs`. '
                                      'Works during and after the operation. Uses the same access rule as '
                                      '`/operations/{id}`.',
                          parameters=[{
                              'in': 'path',
                              'name': 'id',
                              'schema': {'type': 'string'},
                              'required': 'true',
                              'description': 'UUID of the operation object to retrieve the steps of.'
                          }])
    @aiohttp_apispec.response_schema(OperationStepsSchema, description='The steps of the operation with their results.')
    async def get_operation_steps(self, request: web.Request):
        """Answer with the steps of an operation, each with the commands it led to, and with why other agents got none.

        :param request: the request, with the id of the operation in its address
        :return: json response in the form of OperationStepsSchema
        :raises JsonHttpNotFound: there is no operation with this id
        :raises JsonHttpForbidden: the caller may not access it
        """
        operation_id = request.match_info.get('id')
        access = await self.get_request_permissions(request)
        steps = await self._api_manager.get_operation_steps(operation_id, access)
        return web.json_response(steps)

    @aiohttp_apispec.docs(tags=['operations'],
                          summary='Retrieve the hosts and agents of an operation',
                          description='Retrieve the agents of the links of one operation, and their hosts, as '
                                      '`/operations/summary` does for all operations, but the agents without their '
                                      'links. Uses the same access rule as `/operations/{id}`.',
                          parameters=[{
                              'in': 'path',
                              'name': 'id',
                              'schema': {'type': 'string'},
                              'required': 'true',
                              'description': 'UUID of the operation object to retrieve the hosts of.'
                          }])
    @aiohttp_apispec.response_schema(OperationHostsSchema, description='The agents and hosts of the operation.')
    async def get_operation_hosts(self, request: web.Request):
        """Answer with the agents and hosts on which an operation has links.

        :param request: the request, with the id of the operation in its address
        :return: json response in the form of OperationHostsSchema
        :raises JsonHttpNotFound: there is no operation with this id
        :raises JsonHttpForbidden: the caller may not access it
        """
        operation_id = request.match_info.get('id')
        access = await self.get_request_permissions(request)
        hosts = await self._api_manager.get_operation_hosts(operation_id, access)
        return web.json_response(hosts)

    @aiohttp_apispec.docs(tags=['operations'],
                          summary='Get Links from Operation',
                          description='Retrieves all links for a given operation_id.',
                          parameters=[{
                                'in': 'path',
                                'name': 'id',
                                'operation_id': 'Unique ID for operation',
                                'schema': {'type': 'string'},
                                'required': 'true'
                          }])
    @aiohttp_apispec.querystring_schema(BaseGetAllQuerySchema)
    @aiohttp_apispec.response_schema(LinkSchema(many=True, partial=True),
                                     description='All links contained in operation with the given `id` (String UUID).')
    async def get_operation_links(self, request: web.Request):
        operation_id = request.match_info.get('id')
        access = await self.get_request_permissions(request)
        links = await self._api_manager.get_operation_links(operation_id, access)
        return web.json_response(links)

    @aiohttp_apispec.docs(tags=['operations'],
                          summary='Retrieve a specified link from an operation',
                          description='Retrieve the link with the provided `link_id` (String UUID) from the operation '
                                      'with the given operation `id` (String UUID). Use fields from the '
                                      '`BaseGetOneQuerySchema` in the request body to add `include` and `exclude` '
                                      'filters.',
                          parameters=[{
                              'in': 'path',
                              'name': 'id',
                              'schema': {'type': 'string'},
                              'required': 'true',
                              'description': 'String UUID of the Operation containing desired link.'},
                              {
                              'in': 'path',
                              'name': 'link_id',
                              'schema': {'type': 'string'},
                              'required': 'true',
                              'description': 'String UUID of the Link with the above operation.'}
                          ])
    @aiohttp_apispec.querystring_schema(BaseGetOneQuerySchema)
    @aiohttp_apispec.response_schema(LinkSchema(partial=True),
                                     description='The link matching the provided `link_id` within the operation '
                                                 'matching `id`. Use fields from the `BaseGetOneQuerySchema` in the '
                                                 'request body to add `include` and `exclude` filters.')
    async def get_operation_link(self, request: web.Request):
        operation_id = request.match_info.get('id')
        link_id = request.match_info.get('link_id')
        access = await self.get_request_permissions(request)
        link = await self._api_manager.get_operation_link(operation_id, link_id, access)
        return web.json_response(link)

    @aiohttp_apispec.docs(tags=['operations'],
                          summary='Retrieve the result of a link',
                          description='Retrieve a dictionary containing a link and its results dictionary based on the operation id (String '
                                      'UUID) and link id (String UUID).  Use fields from the `BaseGetOneQuerySchema` in the '
                                      'request body to add `include` and `exclude` filters.',
                          parameters=[{
                              'in': 'path',
                              'name': 'id',
                              'schema': {'type': 'string'},
                              'required': 'true',
                              'description': 'UUID of the operation object to be retrieved.'
                          },
                          {
                              'in': 'path',
                              'name': 'link_id',
                              'schema': {'type': 'string'},
                              'required': 'true',
                              'description': 'UUID of the link object to retrieve results of.'
                          }])
    @aiohttp_apispec.querystring_schema(BaseGetOneQuerySchema)
    @aiohttp_apispec.response_schema(LinkResultSchema(),
                                     description='Contains a dictionary with the requested link and its results dictionary.')
    async def get_operation_link_result(self, request: web.Request):
        operation_id = request.match_info.get('id')
        link_id = request.match_info.get('link_id')
        access = await self.get_request_permissions(request)
        result = await self._api_manager.get_operation_link_result(operation_id, link_id, access)
        return web.json_response(result)

    @aiohttp_apispec.docs(tags=['operations'],
                          summary='Update the specified link within an operation',
                          description='Update the `command` (String) or `status` (Integer) field within the link with '
                                      'the provided  `link_id` (String UUID) from the operation with the given '
                                      'operation `id` (String UUID). The `command` is plain text and can be changed '
                                      'until an agent has collected it. The obfuscator of the operation does not '
                                      'change it. The link keeps its ability, unless an `ability` comes with the new '
                                      'command.',
                          parameters=[{
                              'in': 'path',
                              'name': 'id',
                              'schema': {'type': 'string'},
                              'required': 'true',
                              'description': 'String UUID of the Operation containing desired link.'},
                              {
                              'in': 'path',
                              'name': 'link_id',
                              'schema': {'type': 'string'},
                              'required': 'true',
                              'description': 'String UUID of the Link with the above operation.'}
                          ])
    @aiohttp_apispec.request_schema(LinkSchema(partial=True, only=['command', 'status']))
    @aiohttp_apispec.response_schema(LinkSchema,
                                     description='The updated link after a successful `PATCH` request.')
    async def update_operation_link(self, request: web.Request):
        """Change the command or the status of a link, for example to approve or discard it, and save the state.

        :param request: the request, with the ids of operation and link in its address, and `command`, `status` or both in its body
        :return: json response with the link after the change
        :raises JsonHttpNotFound: there is no such operation or link
        :raises JsonHttpForbidden: the caller may not access it, or the link can no longer be changed in this way
        :raises JsonHttpBadRequest: the status is unknown or the command is empty
        """
        operation_id = request.match_info.get('id')
        link_id = request.match_info.get('link_id')
        access = await self.get_request_permissions(request)
        data = self.load_json(await request.text())
        link = await self._api_manager.update_operation_link(operation_id, link_id, data, access,
                                                             await self._auth_svc.get_requester(request))
        await self.save_state()
        return web.json_response(link)

    @aiohttp_apispec.docs(tags=['operations'],
                          summary='Record whether defenders saw a link',
                          description='Sets whether the command of the link was seen by defenders: `state` is '
                                      '`detected`, `not_detected` or `unknown`, with an optional `note` (String) and '
                                      '`evidence` (list of Strings). The server records who set it and when. The last '
                                      'mark counts; to undo a mark, set `unknown`. Allowed once an agent has collected '
                                      'the command, also in finished operations.',
                          parameters=[{
                              'in': 'path',
                              'name': 'id',
                              'schema': {'type': 'string'},
                              'required': 'true',
                              'description': 'String UUID of the Operation containing desired link.'},
                              {
                              'in': 'path',
                              'name': 'link_id',
                              'schema': {'type': 'string'},
                              'required': 'true',
                              'description': 'String UUID of the Link with the above operation.'}
                          ])
    @aiohttp_apispec.request_schema(DetectionSchema)
    @aiohttp_apispec.response_schema(LinkSchema, description='The link with its new mark.')
    async def set_operation_link_detection(self, request: web.Request):
        """Record whether defenders saw the command of a link, and save the state.

        :param request: the request, with the ids of operation and link in its address and the mark in its body, in the form of DetectionSchema
        :return: json response with the link and its new mark
        :raises JsonHttpNotFound: there is no such operation or link
        :raises JsonHttpForbidden: the caller may not access the operation
        :raises JsonHttpBadRequest: no agent has collected the command yet
        """
        operation_id = request.match_info.get('id')
        link_id = request.match_info.get('link_id')
        access = await self.get_request_permissions(request)
        mark = await self.parse_json_body(request, DetectionSchema())
        requester = await self._auth_svc.get_requester(request)
        link = await self._api_manager.set_operation_link_detection(operation_id, link_id, mark, access, requester)
        await self.save_state()
        return web.json_response(link)

    @aiohttp_apispec.docs(tags=['operations'],
                          summary='Creates a potential Link',
                          description='Creates a potential link to be executed by an agent. Create a potential Link using '
                                      'the format provided in the `LinkSchema`. The request body requires `paw`, '
                                      '`executor`, and `ability`. The `executor` needs a `command`, or a `language` '
                                      'for which a plugin makes the command. The values of the facts in `used` replace the '
                                      'variables in the command of an ability, and the obfuscator of the operation changes it. '
                                      'In a command without an ability, only the variables of the agent are replaced, such as '
                                      '`#{paw}`.',
                          parameters=[{
                              'in': 'path',
                              'name': 'id',
                              'schema': {'type': 'string'},
                              'required': 'true',
                              'description': 'UUID of the operation object for the link to be created on.'
                          }])
    @aiohttp_apispec.request_schema(LinkSchema)
    @aiohttp_apispec.response_schema(LinkSchema,
                                     description='Response contains the newly assigned Link object.')
    async def create_potential_link(self, request: web.Request):
        """Add a command by hand to an operation, for one of its agents, and save the state.

        :param request: the request, with the id of the operation in its address; its body has `paw`, `executor` and, for a step, `ability`
        :return: json response with the new link
        :raises JsonHttpBadRequest: a part is missing, or the agent cannot run the command
        :raises JsonHttpNotFound: there is no such operation, or the agent is not in it
        :raises JsonHttpForbidden: the caller may not access the operation, or it takes no such command now
        """
        operation_id = request.match_info.get('id')
        access = await self.get_request_permissions(request)
        data = self.load_json(await request.text())
        potential_link = await self._api_manager.create_potential_link(operation_id, data, access)
        await self.save_state()
        return web.json_response(potential_link)

    @aiohttp_apispec.docs(tags=['operations'],
                          summary='Retrieve potential links for an operation.',
                          description='Retrieve all potential links for an operation based on the operation id (String '
                                      'UUID).  Use fields from the `BaseGetAllQuerySchema` in the request body to add '
                                      '`include`, `exclude`, and `sort` filters.',
                          parameters=[{
                              'in': 'path',
                              'name': 'id',
                              'schema': {'type': 'string'},
                              'required': 'true',
                              'description': 'UUID of the operation object to retrieve links for.'
                          }])
    @aiohttp_apispec.querystring_schema(BaseGetAllQuerySchema)
    @aiohttp_apispec.response_schema(LinkSchema(many=True, partial=True),
                                     description='Response contains a list of link objects for the requested id.')
    async def get_potential_links(self, request: web.Request):
        operation_id = request.match_info.get('id')
        access = await self.get_request_permissions(request)
        potential_links = await self._api_manager.get_potential_links(operation_id, access)
        return web.json_response(potential_links)

    @aiohttp_apispec.docs(tags=['operations'],
                          summary='Retrieve potential links for an operation filterd by agent paw (id)',
                          description='Retrieve all potential links for an operation-agent pair based on the operation id (String '
                                      'UUID) and the agent paw (id) (String).  Use fields from the `BaseGetAllQuerySchema` '
                                      'in the request body to add `include`, `exclude`, and `sort` filters.',
                          parameters=[
                              {
                                'in': 'path',
                                'name': 'id',
                                'schema': {'type': 'string'},
                                'required': 'true',
                                'description': 'String UUID of the Operation containing desired links.'},
                              {
                                'in': 'path',
                                'name': 'paw',
                                'schema': {'type': 'string'},
                                'required': 'true',
                                'description': 'Agent paw for the specified operation.'
                              }])
    @aiohttp_apispec.querystring_schema(BaseGetOneQuerySchema)
    @aiohttp_apispec.response_schema(LinkSchema(partial=True),
                                     description='All potential links for operation and the specified agent paw.')
    async def get_potential_links_by_paw(self, request: web.Request):
        operation_id = request.match_info.get('id')
        paw = request.match_info.get('paw')
        access = await self.get_request_permissions(request)
        potential_links = await self._api_manager.get_potential_links(operation_id, access, paw)
        return web.json_response(potential_links)

    async def create_object(self, request: web.Request):
        """Create and start the operation that the body of a request describes. create_operation() uses it.

        :param request: the request, its body in the form of OperationSchema
        :return: the new Operation
        :raises JsonHttpBadRequest: the id is in use, or the operation cannot start with these values
        """
        data = self.load_json(await request.text())
        await self._error_if_object_with_id_exists(data.get(self.id_property))
        access = await self.get_request_permissions(request)
        return await self._api_manager.create_object_from_schema(self.schema, data, access)

    async def update_object(self, request: web.Request):
        data, access, obj_id, query, search = await self._parse_common_data_from_request(request)
        obj = await self._api_manager.find_and_update_object(self.ram_key, data, search)
        if not obj:
            raise JsonHttpNotFound(f'{self.description.capitalize()} not found: {obj_id}')
        return obj

    async def _read_output_parameter_(self, request: web.Request):
        """Tell whether a report is to hold the output of the commands: the value of `enable_agent_output` in the JSON body of the request, False without it."""
        raw_body = await request.text()
        output = False
        if raw_body:
            output = self.load_json(raw_body).get('enable_agent_output', False)
        return output
