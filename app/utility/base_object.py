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

from app.utility.base_world import BaseWorld
from app.utility.config_util import CONTACT_SECRETS


class BaseObject(BaseWorld):

    schema = None
    display_schema = None
    load_schema = None

    def __init__(self):
        self._access = self.Access.APP
        self._created = self.get_current_timestamp()

    def match(self, criteria):
        if not criteria:
            return self
        criteria_matches = []
        for k, v in criteria.items():
            if type(v) is tuple:
                for val in v:
                    if getattr(self, k) == val:
                        criteria_matches.append(True)
            else:
                if getattr(self, k) == v:
                    criteria_matches.append(True)
        if len(criteria_matches) >= len(criteria) and all(criteria_matches):
            return self

    def update(self, field, value):
        """
        Updates the given field to the given value as long as the value is not None and the new value is different from
        the current value. Ignoring None prevents current property values from being overwritten to None if the given
        property is not intentionally passed back to be updated (example: Agent heartbeat)

        :param field: object property to update
        :param value: value to update to
        """
        if (value is not None) and (value != self.__getattribute__(field)):
            self.__setattr__(field, value)

    def search_tags(self, value):
        tags = getattr(self, 'tags', None)
        if tags and value in tags:
            return True

    @staticmethod
    def retrieve(collection, unique):
        return next((i for i in collection if i.unique == unique), None)

    @staticmethod
    def hash(s):
        return s

    @staticmethod
    def clean(d):
        for k, v in d.items():
            if v is None:
                d[k] = ''
        return d

    @property
    def access(self):
        return self._access

    @property
    def created(self):
        return self._created

    @property
    def display(self):
        if self.display_schema:
            dumped = self.display_schema.dump(self)
        elif self.schema:
            dumped = self.schema.dump(self)
        else:
            raise NotImplementedError
        return self.clean(dumped)

    @access.setter
    def access(self, value):
        self._access = value

    @created.setter
    def created(self, value):
        self._created = value

    def belongs_to_other_team(self, access: BaseWorld.Access) -> bool:
        """True if this object belongs to one team and `access` is the other one. An object or access without a team
        (APP, HIDDEN) is of no other team."""
        return {self.access, access} == {self.Access.RED, self.Access.BLUE}

    def replace_app_props(self, encoded_string):
        if encoded_string:
            decoded_test = self.decode_bytes(encoded_string)
            for k, v in self.get_config().items():
                if k.startswith('app.') and k not in CONTACT_SECRETS:
                    var = '#{%s}' % k
                    decoded_test = decoded_test.replace(var, str(v).strip())
            return self.encode_string(decoded_test)

    @classmethod
    def load(cls, dict_obj):
        if cls.load_schema:
            return cls.load_schema.load(dict_obj)
        elif cls.schema:
            return cls.schema.load(dict_obj)
        else:
            raise NotImplementedError


class AppConfigGlobalVariableIdentifier:
    @classmethod
    def is_global_variable(cls, variable):
        if variable.startswith('app.'):
            return variable in BaseWorld.get_config()
        return False
