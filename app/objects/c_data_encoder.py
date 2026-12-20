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

from abc import abstractmethod

import marshmallow as ma

from app.objects.interfaces.i_object import FirstClassObjectInterface
from app.utility.base_object import BaseObject


class DataEncoderSchema(ma.Schema):
    name = ma.fields.String()
    description = ma.fields.String()
    module = ma.fields.String()


class DataEncoder(FirstClassObjectInterface, BaseObject):
    schema = DataEncoderSchema()
    display_schema = DataEncoderSchema(exclude=['module'])

    @property
    def unique(self):
        return self.hash('%s' % self.name)

    def __init__(self, name, description):
        super().__init__()
        self.name = name
        self.description = description

    def store(self, ram):
        existing = self.retrieve(ram['data_encoders'], self.unique)
        if not existing:
            ram['data_encoders'].append(self)
            return self.retrieve(ram['data_encoders'], self.unique)
        return existing

    @abstractmethod
    def encode(self, data, **_):
        raise NotImplementedError

    @abstractmethod
    def decode(self, data, **_):
        raise NotImplementedError
