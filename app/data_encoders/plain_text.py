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

from app.objects.c_data_encoder import DataEncoder


def load():
    return PlainTextEncoder()


class PlainTextEncoder(DataEncoder):
    def __init__(self):
        super().__init__('plain-text',
                         'Does not encode or decode data at all, instead keeps it in plain text form')

    def encode(self, data, **_):
        return data

    def decode(self, encoded_data, **_):
        return encoded_data
