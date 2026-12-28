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
from importlib import import_module

import marshmallow as ma

from app.objects.interfaces.i_object import FirstClassObjectInterface
from app.utility.base_object import BaseObject


class ObfuscatorSchema(ma.Schema):

    name = ma.fields.String()
    description = ma.fields.String()
    module = ma.fields.String()

    @ma.post_load
    def build_obfuscator(self, data, **kwargs):
        return None if kwargs.get('partial') is True else Obfuscator(**data)


class Obfuscator(FirstClassObjectInterface, BaseObject):
    """An entry in the list of obfuscators: its name, its description and the module that changes commands. An operation names the one to use."""

    schema = ObfuscatorSchema()
    display_schema = ObfuscatorSchema(exclude=['module'])

    @property
    def unique(self):
        return self.hash('%s' % self.name)

    def __init__(self, name, description, module):
        super().__init__()
        self.name = name
        self.description = description
        self.module = module

    def store(self, ram):
        existing = self.retrieve(ram['obfuscators'], self.unique)
        if not existing:
            ram['obfuscators'].append(self)
            return self.retrieve(ram['obfuscators'], self.unique)
        return existing

    def load(self, agent):
        """Import the module of this obfuscator and make its Obfuscation for an agent. What goes wrong is logged and raised again.

        :param agent: the agent that gets the commands
        :return: the Obfuscation object of the module
        """
        try:
            mod = import_module(self.module)
            return mod.Obfuscation(agent)
        except Exception as e:
            logging.error('Error importing obfuscator=%s, %r' % (self.name, e))
            raise
