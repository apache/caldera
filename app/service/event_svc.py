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
import logging
import secrets
import websockets

from datetime import datetime, timezone

from app.service.interfaces.i_event_svc import EventServiceInterface
from app.utility.background_task import run_in_background
from app.utility.base_service import BaseService


class EventService(EventServiceInterface, BaseService):
    """Sends events, such as a new agent or a changed link, to the code in this server that waits for them. It uses the websocket contact for this.

    Core and plugins fire events with fire_event() and wait for them with observe_event() or register_global_event_listener().
    """

    def __init__(self):
        """Registers the service as event_svc. The contact service and the configuration have to be there before. Makes the token that marks the events of this server."""
        self.log = self.add_service('event_svc', self)
        self.contact_svc = self.get_service('contact_svc')
        self.ws_uri = 'ws://{}'.format(self.get_config('app.contact.websocket'))
        self.global_listeners = []
        self.default_exchange = 'caldera'
        self.default_queue = 'general'
        self._authorization = 'Bearer %s' % secrets.token_urlsafe(32)  # sent with every event this server fires
        self._connection_log = self.create_logger('event_svc_connection')
        self._connection_log.setLevel(logging.INFO)  # at debug level the headers of each event would be logged

    async def observe_event(self, callback, exchange=None, queue=None):
        """
        Register a callback for a certain event. Callback is fired when
        this server fires an event of that type with fire_event.

        :param callback: Callback function
        :type callback: function
        :param exchange: event exchange
        :type exchange: str
        :param queue: event queue
        :type queue: str
        """
        exchange = exchange or self.default_exchange
        queue = queue or self.default_queue
        path = '/'.join([exchange, queue])
        handle = _Handle(path, callback, self._authorization)
        ws_contact = await self.contact_svc.get_contact('websocket')
        ws_contact.handler.handles.append(handle)

    async def register_global_event_listener(self, callback):
        """
        Register a global event listener that is fired when any event
        is fired.

        :param callback: Callback function
        :type callback: function
        """
        self.global_listeners.append(callback)

    async def notify_global_event_listeners(self, event, **callback_kwargs):
        """
        Notify all registered global event listeners when an event is fired.

        :param event: Event string (i.e. '<exchange>/<queue>')
        :type event: str
        """
        for c in self.global_listeners:
            try:
                c(event, **callback_kwargs)
            except Exception as e:
                self.log.error("Global callback error: {}".format(e), exc_info=True)

    async def handle_exceptions(self, awaitable):
        try:
            return await awaitable
        except websockets.exceptions.ConnectionClosedOK:
            pass  # No handler was registered for this event
        except Exception as e:
            self.log.error("WebSocket error: {}".format(e), exc_info=True)

    async def fire_event(self, exchange=None, queue=None, timestamp=True, **callback_kwargs):
        """Tell everybody who listens that something has happened. Before the websocket contact is there, only the global listeners are told.

        :param exchange: first part of the name of the event, such as 'operation'; 'caldera' if it is None
        :param queue: second part of the name, such as 'completed'; 'general' if it is None
        :param timestamp: True to put the time into the `metadata` of the event
        :param callback_kwargs: what the listeners get, as JSON can hold it; `metadata` is set here
        :raises TypeError: a value cannot be written as JSON
        """
        exchange = exchange or self.default_exchange
        queue = queue or self.default_queue
        metadata = {}
        if timestamp:
            metadata.update(dict(timestamp=datetime.now(timezone.utc).timestamp()))
        callback_kwargs.update(dict(metadata=metadata))
        uri = '/'.join([self.ws_uri, exchange, queue])
        if self.global_listeners:
            run_in_background(self.notify_global_event_listeners('/'.join([exchange, queue]), **callback_kwargs),
                              'Telling the listeners about the event %s/%s' % (exchange, queue))
        if not any(contact.name == 'websocket' for contact in self.contact_svc.contacts):
            return  # the server is about to start: nobody can listen yet, and there is no port to send to
        d = json.dumps(callback_kwargs)
        # an event goes to this server itself, so it never passes through a proxy
        async with websockets.connect(uri, additional_headers={'Authorization': self._authorization},
                                      proxy=None, logger=self._connection_log) as websocket:
            run_in_background(self.handle_exceptions(websocket.send(d)), 'Sending the event %s/%s' % (exchange, queue))
            await asyncio.sleep(0)  # yield control to event loop


class _Handle:
    """One registered listener on the websocket contact, made by EventService.observe_event(). The handler of the contact asks permits() and then calls run()."""

    def __init__(self, tag, callback, authorization):
        """Keeps what the websocket contact needs to serve one listener.

        :param tag: start of the path of the events it gets, '<exchange>/<queue>'
        :param callback: coroutine function that gets the connection, the path and the services
        :param authorization: value of the Authorization header that this server sends with its events
        """
        self.tag = tag
        self.callback = callback
        self.authorization = authorization

    async def permits(self, request):
        """True if request, which opens the connection, carries the Authorization header of this server, as each event that it fires does."""
        return secrets.compare_digest(request.headers.get('Authorization', ''), self.authorization)

    async def run(self, socket, path, services):
        return await self.callback(socket, path, services)
