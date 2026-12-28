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

from app.utility.base_object import BaseObject

END_CHECK = 0.2  # seconds between two looks at the connection during a pause


class TCPSession(BaseObject):
    """The open connection of an agent on the TCP contact, by which commands go out and answers come back. The contact has a list of them, one for each agent."""

    @property
    def unique(self):
        """Hash of the paw, so all sessions of an agent count as the same one."""
        return self.hash('%s' % self.paw)

    @property
    def ended(self):
        """Whether the agent or the contact has closed the connection."""
        return self._reader.at_eof() or self._writer.is_closing()

    def __init__(self, id, paw, reader, writer):
        """Holds the open connection of an agent of the TCP contact.

        :param id: number by which the terminal and the contact find the session
        :param paw: paw of the agent
        :param reader: asyncio stream with what the agent sends
        :param writer: asyncio stream to the agent
        """
        super().__init__()
        self.id = id
        self.paw = paw
        self.lock = asyncio.Lock()  # held from the sending of a command until its answer is complete
        self._reader = reader
        self._writer = writer

    def store(self, ram):
        """Add this session to the stored ones, unless there is one for the same agent already.

        :param ram: dictionary with the list `sessions`
        :return: the stored session
        """
        existing = self.retrieve(ram['sessions'], self.unique)
        if not existing:
            ram['sessions'].append(self)
            return self.retrieve(ram['sessions'], self.unique)
        return existing

    def write_bytes(self, input):
        """Wrapper for self._writer.write"""

        return self._writer.write(input)

    def read_bytes(self, buffer):
        """Wrapper for self._reader.read"""

        return self._reader.read(buffer)

    def read_line(self):
        """Wrapper for self._reader.readline"""

        return self._reader.readline()

    async def pause(self, seconds: float) -> None:
        """Wait this long, but not after the connection has ended."""
        loop = asyncio.get_running_loop()
        until = loop.time() + seconds
        while not self.ended and (left := until - loop.time()) > 0:
            await asyncio.sleep(min(left, END_CHECK))

    def end(self):
        """End the connection at once. A read that waits for the agent then gets the end of the data."""

        self._writer.transport.abort()
