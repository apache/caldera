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

import json
import logging
import os
import base64

import marshmallow as ma
from aiohttp import web
from aiohttp_jinja2 import render_template

from app.objects.secondclass.c_fact import Fact
from app.objects.secondclass.c_link import Link
from app.service.auth_svc import check_authorization
from app.utility.base_world import BaseWorld
from app.utility.depth_limit import check_depth
from app.utility.object_files import can_be_file_name

CHANGES_WHAT_RUNS = {('PUT', 'operations'), ('POST', 'operation'), ('PUT', 'chain'), ('PUT', 'link'), ('PUT', 'manual_command'),
                     ('PUT', 'schedule'), ('POST', 'task')}


class RestApi(BaseWorld):

    def __init__(self, services):
        self.log = logging.getLogger('rest_api')
        self.data_svc = services.get('data_svc')
        self.app_svc = services.get('app_svc')
        self.auth_svc = services.get('auth_svc')
        self.file_svc = services.get('file_svc')
        self.rest_svc = services.get('rest_svc')

    async def enable(self):
        # check if plugin path is present
        if os.path.exists("plugins/magma/dist/assets") and (len(os.listdir("plugins/magma/dist/assets")) > 0):
            self.app_svc.application.router.add_static('/assets', 'plugins/magma/dist/assets/', append_version=True)
        # TODO: only serve static files in legacy plugin mode
        self.app_svc.application.router.add_static('/gui', 'static/', append_version=True)
        # unauthorized GUI endpoints
        self.app_svc.application.router.add_route('GET', '/', self.landing)
        self.app_svc.application.router.add_route('POST', '/enter', self.validate_login)
        self.app_svc.application.router.add_route('POST', '/logout', self.logout)
        # unauthorized API endpoints (agents have no session/API key when they hit these;
        # upload_file enforces authorization itself for the shared-payload-store branch)
        self.app_svc.application.router.add_route('*', '/file/download', self.download_file)
        self.app_svc.application.router.add_route('POST', '/file/upload', self.upload_file)
        # authorized API endpoints
        self.app_svc.application.router.add_route('*', '/api/rest', self.rest_core)
        self.app_svc.application.router.add_route('GET', '/api/{index}', self.rest_core_info)
        self.app_svc.application.router.add_route('GET', '/file/download_exfil', self.download_exfil_file)
        self.app_svc.application.router.add_route('GET', '/{tail:(?!plugin/|api/v2/).*}', self.handle_catch)

    async def validate_login(self, request):
        return await self.auth_svc.login_user(request)

    async def logout(self, request):
        await self.auth_svc.logout_user(request)

    async def landing(self, request):
        return render_template("index.html", request, {})

    async def handle_catch(self, request):
        return render_template("index.html", request, {})

    @check_authorization
    async def rest_core(self, request):
        try:
            access = dict(access=tuple(await self.auth_svc.get_permissions(request)))
            data = await self._read_body(request)
            index = data.pop('index')
            options = dict(
                DELETE=dict(
                    agents=lambda d: self.rest_svc.delete_agent(d, access),
                    operations=lambda d: self.rest_svc.delete_operation(d, access),
                    abilities=lambda d: self.rest_svc.delete_ability(d, access),
                    adversaries=lambda d: self.rest_svc.delete_adversary(d, access)
                ),
                PUT=dict(
                    adversaries=lambda d: self.rest_svc.persist_adversary(access, d),
                    abilities=lambda d: self.rest_svc.persist_ability(access, d),
                    sources=lambda d: self.rest_svc.persist_source(access, d),
                    objectives=lambda d: self.rest_svc.persist_objective(access, d),
                    planners=lambda d: self.rest_svc.update_planner(d),
                    agents=lambda d: self.rest_svc.update_agent_data(d, access),
                    chain=lambda d: self._update_chain_data(request, d, access),
                    operations=lambda d: self.rest_svc.create_operation(access, d),
                    schedule=lambda d: self.rest_svc.create_schedule(access, d),
                    link=lambda d: self.rest_svc.apply_potential_link(Link.load(d), access=access),
                    manual_command=lambda d: self.rest_svc.add_manual_command(access, d)
                ),
                POST=dict(
                    operation_report=lambda d: self.rest_svc.display_operation_report(d, access=access),
                    result=lambda d: self.rest_svc.display_result(d, access=access),
                    contact=lambda d: self.rest_svc.download_contact_report(d, access=access),
                    link=lambda d: self.rest_svc.get_potential_links(**d, access=access),
                    operation=lambda d: self.rest_svc.update_operation(**d, access=access),
                    task=lambda d: self._task_agent(d, access),
                    agent_configuration=lambda d: self.rest_svc.get_agent_configuration(d, access=access),
                    exfil_files=lambda d: self.rest_svc.list_exfil_files(d)
                )
            )
            if index not in options[request.method]:
                search = {**data, **access}
                return web.json_response(await self.rest_svc.display_objects(index, search))
            result = await options[request.method][index](data)
            if request.method == 'DELETE' or (request.method, index) in CHANGES_WHAT_RUNS:
                await self.app_svc.save_state()
            return web.json_response(result)
        except web.HTTPException:
            # Let handler-raised HTTP responses (e.g. 403/404 from access scoping) propagate
            # unchanged; only non-HTTP exceptions are converted to a 500 below.
            raise
        except ma.ValidationError as e:
            raise web.HTTPBadRequest(content_type='application/json', text=json.dumps(e.messages))
        except TypeError as e:
            self.log.error(repr(e), exc_info=True)
            error_msg = dict(error='400: Bad Request')
            raise web.HTTPBadRequest(text=json.dumps(error_msg), content_type='application/json')
        except Exception as e:
            self.log.error(repr(e), exc_info=True)
            error_msg = dict(error='500: Internal Server Error')
            raise web.HTTPInternalServerError(text=json.dumps(error_msg), content_type='application/json')

    @check_authorization
    async def rest_core_info(self, request):
        try:
            access = dict(access=tuple(await self.auth_svc.get_permissions(request)))
            search = {**dict(request.query), **access}
            return web.json_response(await self.rest_svc.display_objects(request.match_info['index'], search))
        except ma.ValidationError as e:
            raise web.HTTPBadRequest(content_type='application/json', text=json.dumps(e.messages))
        except Exception as e:
            self.log.error(repr(e), exc_info=True)

    @staticmethod
    async def _read_body(request):
        """Get the object in a request. Raises ValidationError if it is no JSON object, does not say which kind it is about, or has too many levels."""
        try:
            data = await request.json()
        except RecursionError as e:
            raise ma.ValidationError('The body has too many levels of lists and objects.') from e
        except ValueError as e:
            raise ma.ValidationError('The body is not valid JSON.') from e
        if not isinstance(data, dict) or not isinstance(data.get('index'), str):
            raise ma.ValidationError('The body has to be an object with a text in this field: the kind of object it is about.', 'index')
        check_depth(data)
        return data

    async def _update_chain_data(self, request, data, access):
        return await self.rest_svc.update_chain_data(data, access, await self.auth_svc.get_requester(request))

    async def _task_agent(self, data, access):
        if 'facts' in data:
            data['facts'] = Fact.schema.load(data['facts'], many=True)
        return [link.display for link in await self.rest_svc.task_agent_with_ability(**data, access=access)]

    async def upload_file(self, request):
        dir_name = request.headers.get('Directory', None)
        if dir_name:
            # Writing into the shared payload store is an operator action (e.g. the
            # GUI's "upload a new payload" flow), not part of the agent contract below,
            # so it needs the same authorization check every other operator-facing
            # route in this class enforces.
            await self.auth_svc.check_permissions('app', request)
            return await self.file_svc.save_multipart_file_upload(request, 'data/payloads/')
        sender = request.headers.get('X-Request-ID', '')
        paw = self.file_svc.find_uploading_agent(sender)
        if not paw:
            self.log.warning('Refused a file from a sender that is no known agent: %.100r', sender)
            raise web.HTTPBadRequest(text='The header X-Request-Id has to name a known agent: <host>-<paw>')
        created_dir = os.path.normpath('/' + sender).lstrip('/')
        if any(name and not can_be_file_name(name) for name in created_dir.split('/')):
            self.log.warning('Refused a file from an agent whose name no folder can have: %.100r', sender)
            raise web.HTTPBadRequest(text='No folder can have the name in the header X-Request-Id, for example because it is too long')
        saveto_dir = await self.file_svc.create_exfil_sub_directory(dir_name=created_dir)
        operation_dir = await self.file_svc.create_exfil_operation_directory(dir_name=saveto_dir, agent_name=paw)
        return await self.file_svc.save_multipart_file_upload(request, operation_dir,
                                                              keep_existing=self.file_svc.find_running_operation(paw) is None)

    async def download_file(self, request):
        try:
            payload, content, display_name = await self.file_svc.get_file(request.headers)
            headers = dict([('CONTENT-DISPOSITION', 'attachment; filename="%s"' % display_name),
                            ('FILENAME', display_name)])
            return web.Response(body=content, headers=headers)
        except FileNotFoundError:
            return web.HTTPNotFound(body='File not found')
        except Exception as e:
            return web.HTTPNotFound(body=str(e))

    @check_authorization
    async def download_exfil_file(self, request):
        exfil_dir = self.get_config('exfil_dir')

        def is_in_exfil_dir(f):
            if not exfil_dir:
                return False
            folder = os.path.realpath(exfil_dir)
            return f != folder and os.path.commonpath([folder, f]) == folder

        if request.query.get('file'):
            try:
                file = base64.b64decode(request.query.get('file')).decode('utf-8', 'surrogateescape')  # as Python reads names from the disk
                file = os.path.realpath(file)  # compare real paths: the setting and the request may write the same folder in different ways
                if not is_in_exfil_dir(file) or not os.path.isfile(file):
                    return web.HTTPNotFound(body="File not found in exfil dir")
                filename = file.split(os.sep)[-1]
                path = os.sep.join(file.split(os.sep)[:-1])
                _, content = await self.file_svc.read_file(filename, location=path)
                headers = dict([('CONTENT-DISPOSITION', 'attachment; filename="%s"' % filename),
                                ('FILENAME', filename)])
                return web.Response(body=content, headers=headers)
            except FileNotFoundError:
                return web.HTTPNotFound(body='File not found')
            except Exception as e:
                return web.HTTPNotFound(body=str(e))
        return web.HTTPBadRequest(body='A file needs to be specified for download')

    @staticmethod
    def _request_errors(request):
        errors = []
        return errors
