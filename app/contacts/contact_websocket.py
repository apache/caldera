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

import asyncio
import json
import websockets

from app.utility.base_world import BaseWorld

NOT_PERMITTED = 'Refused: this connection has no permission for what it asks.'
NO_PERMITS = 'Refused: this plugin does not say who may use it. Install the version that fits this Caldera.'


class Contact(BaseWorld):
    """Listens for web sockets at the address in app.contact.websocket. The events of the server go through it, and plugins can add handles."""

    def __init__(self, services):
        self.name = 'websocket'
        self.description = 'Accept data through web sockets'
        self.log = self.create_logger('contact_websocket')
        self.log.level = 100
        self.handler = Handler(services)
        self.stop_future = asyncio.Future()

    async def start(self):
        """Listen for web sockets until stop() is called. The contact service runs this in the background."""
        web_socket = self.get_config('app.contact.websocket')
        async with websockets.serve(self.handler.handle, *web_socket.split(':'), logger=self.log):
            await self.stop_future

    async def stop(self):
        self.stop_future.set_result('')


class Handler:
    """Gives each connection to the handles whose `tag` its path starts with.

    A handle says who may use it: `async permits(request)` is asked first, and `async run(connection, path, services)` only
    gets a connection that it permits. A handle without `permits` gets none.
    """

    def __init__(self, services):
        self.services = services
        self.handles = []
        self.log = BaseWorld.create_logger('websocket_handler')

    async def handle(self, connection):
        """Give a new connection to each handle that fits its path and permits it.

        If there are such handles and none permits it, the client gets the reason and the connection is closed. An error only goes to the debug log.

        :param connection: the connection of the client, with its request
        """
        try:
            path = connection.request.path
            found = [(h, await self._refusal(h, connection.request)) for h in self.handles if path.split('/', 1)[1].startswith(h.tag)]
            for handle in [h for h, refusal in found if not refusal]:
                await handle.run(connection, path, self.services)
            if found and all(refusal for _, refusal in found):
                reason = found[0][1]
                # a page does not show why a connection was closed, but one with a terminal shows an answer of this form
                await connection.send(json.dumps(dict(response=reason, pwd='')))
                await connection.close(websockets.CloseCode.POLICY_VIOLATION, reason)
        except Exception as e:
            self.log.debug(e)

    async def _refusal(self, handle, request):
        """Why the handle does not get the connection, or None if it does."""
        if not hasattr(handle, 'permits'):
            self.log.warning('%s (%s)', NO_PERMITS, type(handle).__module__)
            return NO_PERMITS
        return None if await handle.permits(request) else NOT_PERMITTED
