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

"""The settings under which the tests start a contact."""

import socket

from tests.contacts.contact_settings import free_port


class TestFreePort:
    def test_a_port_that_is_taken_for_udp_is_not_given(self, monkeypatch):
        """The settings do not say whether a contact listens with TCP or with UDP, so a port has to be free for both."""
        taken = free_port()
        offered = [taken, taken]

        class Offered(socket.socket):
            """The system hands out the taken port first: for TCP it is free."""
            def bind(self, address):
                if self.type == socket.SOCK_STREAM and offered:
                    address = (address[0], offered.pop())
                super().bind(address)

        with socket.socket(type=socket.SOCK_DGRAM) as other:
            other.bind(('127.0.0.1', taken))
            monkeypatch.setattr(socket, 'socket', Offered)
            assert free_port() != taken
        assert not offered
