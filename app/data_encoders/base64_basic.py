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

from base64 import b64encode, b64decode

from app.objects.c_data_encoder import DataEncoder


def load():
    return Base64Encoder()


class Base64Encoder(DataEncoder):
    def __init__(self):
        super().__init__('base64', 'Encodes and decodes data in base64')

    def encode(self, data, **_):
        """Returns base64 encoded data."""
        return b64encode(data)

    def decode(self, encoded_data, **_):
        """Returns b64 decoded bytes."""
        return b64decode(encoded_data)
