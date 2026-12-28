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

import hashlib

from app.utility.base_world import BaseWorld


class CannotObfuscateError(Exception):
    """An obfuscator cannot change a command. The text goes on from "could not change the command:". The user reads it, so it must not hold
    any part of the command. Of every other error the user sees only the kind."""


class BaseObfuscator(BaseWorld):
    """Base of the obfuscators, which rewrite the command of a link before its agent gets it.

    A subclass has a method for each shell, and the property `supported_platforms` that lists the shells of each platform.
    """

    def __init__(self, agent):
        self.agent = agent

    def run(self, link, **kwargs):
        """Change the command of a link with the method for its shell.

        :raises CannotObfuscateError: if `supported_platforms` does not have the platform of the agent, or not this shell for it.
        """
        platform, shell = self.agent.platform, link.executor.name
        if shell not in self.supported_platforms.get(platform, ()):
            raise CannotObfuscateError('it does not know the shell %s on %s' % (shell, platform))
        link.command_hash = hashlib.sha256(str.encode(link.command)).hexdigest()
        return getattr(self, shell)(link, **kwargs)
