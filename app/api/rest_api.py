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

from aiohttp import web
from aiohttp_jinja2 import render_template

from app.utility.base_world import BaseWorld
from app.utility.object_files import can_be_file_name

GONE = dict(error='The older API is gone', details=dict(reasons=['/api/v2 has taken its place, and /api/docs describes it']))


class RestApi(BaseWorld):

    def __init__(self, services):
        self.log = logging.getLogger('rest_api')
        self.app_svc = services.get('app_svc')
        self.auth_svc = services.get('auth_svc')
        self.file_svc = services.get('file_svc')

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
        # unauthorized API endpoints (agents have no session/API key when they hit these)
        self.app_svc.application.router.add_route('*', '/file/download', self.download_file)
        self.app_svc.application.router.add_route('POST', '/file/upload', self.upload_file)
        # The addresses of the older API. The parameter begins right after the first slash, so that aiohttp asks the plugins before this.
        self.app_svc.application.router.add_route('*', r'/{address:api/(?!v2$|docs$)[^/]+|file/download_exfil}', self.gone)
        self.app_svc.application.router.add_route('GET', '/{tail:(?!plugin/|api/).*}', self.handle_catch)

    async def validate_login(self, request):
        return await self.auth_svc.login_user(request)

    async def logout(self, request):
        await self.auth_svc.logout_user(request)

    async def landing(self, request):
        return render_template("index.html", request, {})

    async def handle_catch(self, request):
        return render_template("index.html", request, {})

    async def gone(self, request):
        raise web.HTTPGone(content_type='application/json', text=json.dumps(GONE))

    async def upload_file(self, request):
        if request.headers.get('Directory'):  # how the older web pages sent a payload
            return await self.gone(request)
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
