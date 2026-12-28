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

from app.contacts.handles.h_beacon import Handle
from app.utility.background_task import run_in_background
from app.utility.base_world import BaseWorld


class Contact(BaseWorld):

    def __init__(self, services):
        self.name = 'udp'
        self.description = 'Accept streaming messages via UDP'
        self.log = self.create_logger('contact_udp')
        self.contact_svc = services.get('contact_svc')
        self.handler = Handler(services)
        self.transport = None

    async def start(self):
        loop = asyncio.get_event_loop()
        udp = self.get_config('app.contact.udp')
        addr, port = udp.split(':')
        self.transport, _ = await loop.create_task(loop.create_datagram_endpoint(lambda: self.handler, local_addr=(addr, port)))

    async def stop(self):
        if self.transport:
            self.transport.close()


class Handler(asyncio.DatagramProtocol):
    """Receives the messages of the contact 'udp' and gives each to the handle for its tag; the tag 'beacon' is the only one."""

    def __init__(self, services):
        super().__init__()
        self.services = services
        self.handles = [
            Handle(tag='beacon')
        ]
        self.log = BaseWorld.create_logger('udp_handler')

    def datagram_received(self, data, addr):
        """Handle one message in the background; asyncio calls it for each that arrives. A message that cannot be used is only noted in the log.

        :param data: the message: JSON as bytes, with a 'tag' and the fields of a beacon
        :param addr: address and port of the sender; an answer goes to this address
        """
        async def handle_msg():
            try:
                message = json.loads(data.decode())
                for handle in [h for h in self.handles if h.tag == message.pop('tag')]:
                    await handle.run(message, self.services, addr[0])
            except Exception as e:
                self.log.debug(e)
        run_in_background(handle_msg(), 'A message to the udp contact')
