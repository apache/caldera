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

import copy
import os
from typing import Any, Optional

import yaml

from app.api.v2.errors import DataValidationError
from app.api.v2.managers.base_api_manager import BaseApiManager


class ObjectiveApiManager(BaseApiManager):
    """Changes and replaces objectives for the API. It sees to it that an objective that all teams share gets no limits."""

    def __init__(self, data_svc, file_svc):
        """Work on the objectives that data_svc holds in memory and on their files, which file_svc finds and saves."""
        super().__init__(data_svc=data_svc, file_svc=file_svc)

    async def update_on_disk_object(self, obj: Any, data: dict, ram_key: str, id_property: str, obj_class: type):
        """A limit that is not given stays, so that nobody removes one unseen by changing the other. The default objective
        has no file until somebody changes it; then the rest of it is taken from memory. A change after which the file could
        not be read is refused before it is written."""
        file_path = await self._get_existing_object_file_path(getattr(obj, id_property), ram_key)
        in_memory_only = obj.limits is not None and not os.path.exists(file_path)
        stored = self._dump_loadable_fields(obj) if in_memory_only else self._read_file(file_path)
        if stored and isinstance(data.get('limits'), dict) and isinstance(stored.get('limits'), dict):
            data['limits'] = {**stored['limits'], **data['limits']}
        changes = self._filter_loadable_fields(data, obj_class)
        self._to_yaml(changes)  # refuses too many levels, also in a part of a goal that is not kept
        if stored is None or obj.load_schema.validate(copy.deepcopy({**stored, **changes})):
            raise DataValidationError('The file of this objective cannot be read. Send the whole objective with PUT to replace it.',
                                      name=id_property, value=getattr(obj, id_property))
        self._check_limits(obj, data.get('limits', stored.get('limits')))
        if in_memory_only:
            return await self.replace_on_disk_object(obj, {**stored, **data}, ram_key, id_property)
        return await super().update_on_disk_object(obj, data, ram_key, id_property, obj_class)

    async def replace_on_disk_object(self, obj: Any, data: dict, ram_key: str, id_property: str):
        """Replace an objective and its file.

        :param obj: the stored Objective
        :param data: all fields of the new one
        :param ram_key: the kind of the object: 'objectives'
        :param id_property: the name of the field that has the id
        :return: the stored objective
        :raises DataValidationError: there are limits in data, but all teams share this objective
        """
        self._check_limits(obj, data.get('limits'))
        return await super().replace_on_disk_object(obj, data, ram_key, id_property)

    @staticmethod
    def _check_limits(obj: Any, limits: Optional[dict]) -> None:
        """Refuse limits for an objective that is shared by all teams.

        :param obj: Stored objective that is about to change
        :param limits: Limits it would get; None or an empty mapping always passes
        :raises DataValidationError: obj cannot have these limits
        """
        if not obj.takes_limits(limits):
            raise DataValidationError('The objective %s.' % obj.NO_SHARED_LIMITS, name='limits', value=limits)

    @staticmethod
    def _dump_loadable_fields(obj: Any) -> dict:
        """Get the fields of obj that its file can hold, by name: those that are only shown, such as the percentage, are left out."""
        return {name: value for name, value in obj.schema.dump(obj).items() if not obj.schema.fields[name].dump_only}

    def _read_file(self, file_path: str) -> Optional[dict]:
        """Read the first objective of a file; None if there is none that can be read."""
        try:
            stored = self.strip_yml(file_path)[0]
        except (IndexError, OSError, ValueError, yaml.YAMLError):
            return None
        return stored if isinstance(stored, dict) else None
