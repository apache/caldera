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

from app.learning.p_ip import Parser as p_ip
from app.learning.p_path import Parser as p_path


class TestFile:

    def test_ip(self):
        parser = p_ip()
        results = list(parser.parse('this ip 10.1.2.3 and 5.3.4.6 will be parsed, but 0.0.0.0, 1.2.3 and 127.0.0.1 will not'))
        assert len(results) == 2
        assert '10.1.2.3' in [r.value for r in results]
        assert '5.3.4.6' in [r.value for r in results]

    def test_path(self):
        parser = p_path()
        results = list(parser.parse('first /some/file/path/one.txt for linux and '
                                    '/Users/tricky/rsc.io_quote_v1.5.1.txt'))
        assert len(results) == 2
        assert '/some/file/path/one.txt' in [r.value for r in results]
        assert '/Users/tricky/rsc.io_quote_v1.5.1.txt' in [r.value for r in results]


def test_path_with_one_character_extension():
    results = p_path().parse('built /tmp/main.c and /tmp/main.o')
    assert [r.value for r in results] == ['/tmp/main.c', '/tmp/main.o']
