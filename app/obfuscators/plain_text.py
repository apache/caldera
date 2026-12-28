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

from app.utility.base_obfuscator import BaseObfuscator


class Obfuscation(BaseObfuscator):
    """The obfuscator "plain-text", which leaves commands as they are."""

    def run(self, link, **kwargs):
        """Get the command that the agent runs: that of the link as plain text, without line breaks.

        :param link: the Link, its command in base64
        :param kwargs: not used
        :return: the command as text
        """
        return self.decode_bytes(link.command)
