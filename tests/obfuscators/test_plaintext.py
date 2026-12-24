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

import pytest

from base64 import b64decode
from app.objects.secondclass.c_link import Link
from app.obfuscators.plain_text import Obfuscation


@pytest.fixture
def plaintext_obfuscator(test_agent):
    return Obfuscation(test_agent)


@pytest.mark.usefixtures('data_svc')
class TestPlainTextObfuscator:
    def test_plaintext_obfuscator(self, plaintext_obfuscator, finished_link):
        link = Link.load(finished_link)
        plaintext_cmd = b64decode(link.command).decode('utf-8')
        decoded = plaintext_obfuscator.run(link)
        assert decoded == plaintext_cmd
