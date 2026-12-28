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

import time
from functools import cache
from typing import Any

import marshmallow as ma

from app.utility.base_world import BaseWorld
from app.utility.config_util import CONTACT_SECRETS


class ChangeClock:
    """Gives the moment of each change: the time in microseconds, but always later than the moment before it, also when the
    clock of the system is set back."""

    _last = 0

    @classmethod
    def next_moment(cls) -> int:
        """Return the moment for a change that happens now, in microseconds since 1970. Each call gives a higher number than the one before."""
        now = time.time_ns() // 1000
        cls._last = now if now > cls._last else cls._last + 1
        return cls._last

    @classmethod
    def go_past(cls, moment: int) -> None:
        """Later moments come after this one."""
        cls._last = max(cls._last, moment)


class BaseObject(BaseWorld):
    """Base of the objects that the server works with, such as agents, abilities, operations and facts.

    It gives them an access (which team they belong to), a time of creation, the moment of their last change, and loading and showing by their schema.
    """

    schema = None
    display_schema = None
    load_schema = None

    # Attributes that the schema shows, but whose own changes are none of this object: see last_change()
    PARTS_APART = ()

    # Attributes that change without being news: setting one is no change of the object
    UNNOTED = ()

    # The moment of the last change. Class default, for objects restored from an older version.
    _changed_at = 0

    def __init__(self):
        self._access = self.Access.APP
        self._created = self.get_current_timestamp()

    def __setattr__(self, name, value):
        """Set the attribute name to value and note the moment as the last change of the object, unless the class lists the name in UNNOTED."""
        super().__setattr__(name, value)
        if name not in self.UNNOTED:
            self.__dict__['_changed_at'] = ChangeClock.next_moment()

    def mark_changed(self) -> None:
        """Note a change that sets no attribute, such as a new entry in a list of this object."""
        self.__dict__['_changed_at'] = ChangeClock.next_moment()

    def last_change(self) -> int:
        """The moment of the last change of this object or of a part that its schema shows. The parts of a part do not count."""
        latest = self._changed_at
        for name in self._get_shown_parts():
            part = getattr(self, name, None)
            for item in part if isinstance(part, (list, tuple)) else (part,):
                changed_at = getattr(item, '_changed_at', 0)
                if changed_at > latest:
                    latest = changed_at
        return latest

    @classmethod
    @cache
    def _get_shown_parts(cls) -> tuple:
        """The attributes that hold other objects, from the schema."""
        fields = cls.schema.fields.items() if cls.schema else ()
        return tuple(field.attribute or name for name, field in fields
                     if isinstance(getattr(field, 'inner', field), ma.fields.Nested) and (field.attribute or name) not in cls.PARTS_APART)

    def match(self, criteria):
        """Return this object if every criterion holds, else None. A tuple holds if one of its values is the value of the field."""
        if not criteria:
            return self
        # A list, so that a field that does not exist is an error, whatever the other criteria say
        if all([any(getattr(self, k) == val for val in (v if type(v) is tuple else (v,))) for k, v in criteria.items()]):
            return self

    def update(self, field, value):
        """
        Updates the given field to the given value as long as the value is not None and the new value is different from
        the current value. Ignoring None prevents current property values from being overwritten to None if the given
        property is not intentionally passed back to be updated (example: Agent heartbeat). Objects within the value that
        count as equal are different if one of their fields that can be set differs.

        :param field: object property to update
        :param value: value to update to
        """
        if (value is not None) and not self._is_same(value, self.__getattribute__(field)):
            self.__setattr__(field, value)

    def dump_loadable_fields(self) -> dict:
        """The values of the fields that can be set, without those that are only shown."""
        dumped = self.schema.dump(self)
        keys = {field.data_key or name for name, field in self.schema.load_fields.items()}
        return {k: v for k, v in dumped.items() if k in keys}

    @classmethod
    def _is_same(cls, value: Any, current: Any) -> bool:
        """True if nothing is lost when the current value stays. A class can compare only a part of its fields, as Fact does."""
        if value is current:
            return True
        if value != current:
            return False
        if isinstance(value, (list, tuple)):
            return all(cls._is_same(*pair) for pair in zip(value, current))
        if isinstance(value, dict):
            return all(cls._is_same(item, current[key]) for key, item in value.items())
        if isinstance(value, BaseObject) and value.schema:
            return value.dump_loadable_fields() == current.dump_loadable_fields()
        return True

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
        """Put the values of the `app.` settings into a command, where it has names such as `#{app.contact.http}`.

        The settings in CONTACT_SECRETS are not replaced. Line breaks of the command are left out.

        :param encoded_string: the command in base64
        :return: the new command in base64, or None without a command
        """
        if encoded_string:
            decoded_test = self.decode_bytes(encoded_string)
            for k, v in self.get_config().items():
                if k.startswith('app.') and k not in CONTACT_SECRETS:
                    var = '#{%s}' % k
                    decoded_test = decoded_test.replace(var, str(v).strip())
            return self.encode_string(decoded_test)

    @classmethod
    def convert_file_data(cls, data: Any) -> Any:
        """Get the data from the file of an object in the form that `load` takes. A class whose files had another form in an
        earlier version overrides this. Only files may have that form, not requests."""
        return data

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
