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
import marshmallow as ma

from app.objects.c_plugin import PluginSchema


class StrictBooleanField(ma.fields.Boolean):
    """Only true and false, not the texts and numbers that Boolean also takes for them."""

    def _deserialize(self, value, attr, data, **kwargs):
        """Return value as it is if it is a bool. Marshmallow calls this with attr, data and kwargs, which are not used.

        :raises marshmallow.ValidationError: value is anything else, also 1 or 'true'
        """
        if not isinstance(value, bool):
            raise self.make_error('invalid', input=value)
        return value


class PluginUpdateSchema(ma.Schema):
    """The body of a request that turns a plugin on or off: `enabled` is true or false."""

    enabled = StrictBooleanField(required=True)


class PluginReloadSchema(ma.Schema):
    """No fields: the body of a reload is an empty object."""


class PluginDisplaySchema(PluginSchema):
    """What an answer shows of a plugin."""

    class Meta:
        """Leaves out the data folder and the access of the plugin, which only the server needs."""

        exclude = ('data_dir', 'access')


class PluginChangeResultSchema(PluginDisplaySchema):
    """The answer to a change of a plugin: the plugin as it is now, whether the choice is saved for the next start, and what is still open."""

    saved = ma.fields.Boolean()
    reasons = ma.fields.List(ma.fields.String())
    not_loaded = ma.fields.List(ma.fields.String(), metadata=dict(
        description='Objects of the plugin that were left out, because something that you cannot see has their id. Only there if there are any.'))
