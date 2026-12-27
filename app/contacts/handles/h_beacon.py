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

import socket


class Handle:

    def __init__(self, tag):
        self.tag = tag

    @staticmethod
    async def run(message, services, caller):
        callback = message.pop('callback', None)
        if isinstance(message.get('executors'), str):
            message['executors'] = [e for e in message['executors'].split(',') if e]
        message['contact'] = 'udp'
        await services.get('contact_svc').handle_heartbeat(**message)

        if callback:
            sock = socket.socket(family=socket.AF_INET, type=socket.SOCK_DGRAM)
            sock.sendto('roger'.encode(), (caller, int(callback)))
