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

import logging
import os

from aiohttp import web
from aiohttp_jinja2 import render_template

from app.api.older_api import OlderApi, refuse
from app.utility.base_world import BaseWorld
from app.utility.object_files import agent_folder, can_be_file_name


class RestApi(BaseWorld):
    """The web routes outside /api/v2: the start page, login and logout, and the files that agents fetch and send. The server makes one at its start."""

    def __init__(self, services):
        """Keep the services that the login pages, the file routes and the older API use.

        :param services: the running services by name; app_svc, auth_svc and file_svc are used here
        """
        self.log = logging.getLogger('rest_api')
        self.app_svc = services.get('app_svc')
        self.auth_svc = services.get('auth_svc')
        self.file_svc = services.get('file_svc')
        self.older_api = OlderApi(services)

    async def enable(self):
        """Add these routes to the web application, and the built files of the Magma plugin if there are any.

        The last route answers every other GET request with the start page, except below /plugin/ and /api/.
        """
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
        self.older_api.add_routes(self.app_svc.application)
        self.app_svc.application.router.add_route('GET', '/{tail:(?!plugin/|api/).*}', self.handle_catch)

    async def validate_login(self, request):
        return await self.auth_svc.login_user(request)

    async def logout(self, request):
        await self.auth_svc.logout_user(request)

    async def landing(self, request):
        return render_template("index.html", request, {})

    async def handle_catch(self, request):
        return render_template("index.html", request, {})

    async def upload_file(self, request):
        """Store the files that an agent sends, in the folder of the agent and its running operation.

        :param request: multipart request; its header X-Request-ID names the agent as '<host>-<paw>', or by its paw only
        :return: empty response
        :raises web.HTTPBadRequest: the header names no known agent or cannot name a folder, or the name of a file is not allowed
        :raises web.HTTPGone: the request has a header Directory
        """
        if request.headers.get('Directory'):  # how the older web pages sent a payload
            refuse()
        sender = request.headers.get('X-Request-ID', '')
        paw = self.file_svc.find_uploading_agent(sender)
        if not paw:
            self.log.warning('Refused a file from a sender that is no known agent: %.100r', sender)
            raise web.HTTPBadRequest(text='The header X-Request-Id has to name a known agent: <host>-<paw>')
        try:
            created_dir = agent_folder(sender)
            possible = all(can_be_file_name(name) for name in created_dir.split('/') if name)
        except ValueError:
            possible = False
        if not possible:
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
