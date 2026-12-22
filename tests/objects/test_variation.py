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

from app.objects.secondclass.c_executor import Executor, ExecutorSchema


class TestVariation:

    COMMAND = 'server="#{app.contact.http}";\necho $server'

    def test_command_is_shown_as_given(self):
        executor = Executor('sh', 'linux', command='whoami',
                            variations=[dict(description='test variation', command=self.COMMAND)])
        for _ in range(2):      # showing and loading it again does not change it
            shown = ExecutorSchema().dump(executor)
            assert shown['variations'] == [dict(description='test variation', command=self.COMMAND)]
            executor = ExecutorSchema().load(shown)
        assert executor.variations[0].raw_command == self.COMMAND.replace('\n', '')
