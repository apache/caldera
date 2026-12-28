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

from base64 import b64encode

from app.utility.base_obfuscator import BaseObfuscator


class Obfuscation(BaseObfuscator):
    """Writes a command as base64, with what the shell of the agent needs to decode and run it. It is the obfuscator 'base64' of core."""

    @property
    def supported_platforms(self):
        """The shells that this obfuscator has a method for, by the platform of the agent. BaseObfuscator.run() asks for it."""
        return dict(
            windows=['psh'],
            darwin=['sh'],
            linux=['sh']
        )

    """ EXECUTORS """

    def psh(self, link):
        """Return the command of link for PowerShell: as UTF-16 text in base64, after `powershell -Enc`."""
        recoded = b64encode(self.decode_bytes(link.command).encode('UTF-16LE'))
        return 'powershell -Enc %s' % recoded.decode('utf-8')

    @staticmethod
    def sh(link):
        """Return a line for sh that decodes the command of link, which is base64 already, and runs it."""
        return 'eval "$(echo %s | base64 --decode)"' % str(link.command.encode(), 'utf-8')
