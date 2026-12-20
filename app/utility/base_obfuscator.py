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
import hashlib

from app.utility.base_world import BaseWorld


class BaseObfuscator(BaseWorld):

    def __init__(self, agent):
        self.agent = agent

    def run(self, link, **kwargs):
        agent = self.__getattribute__('agent')
        supported_platforms = self.__getattribute__('supported_platforms')
        try:
            if agent.platform in supported_platforms and link.executor.name in agent.executors:
                link.command_hash = hashlib.sha256(str.encode(link.command)).hexdigest()
                o = self.__getattribute__(link.executor.name)
                return o(link, **kwargs)
        except Exception:
            logging.error('Failed to run BaseObfuscator, returning default decoded bytes')

        return self.decode_bytes(link.command)
