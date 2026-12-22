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

import json
from json import JSONDecodeError

from aiohttp import web

from app.api.v2.errors import RequestValidationError
from app.api.v2.managers.base_api_manager import BaseApiManager
from app.api.v2.responses import JsonHttpBadRequest
from app.objects.c_operation import InvalidOperationStateError
from app.objects.secondclass.c_fact import Fact
from app.objects.secondclass.c_relationship import Relationship, RelationshipSchema


class FactApiManager(BaseApiManager):
    def __init__(self, data_svc, file_svc, knowledge_svc):
        super().__init__(data_svc=data_svc, file_svc=file_svc)
        self.knowledge_svc = knowledge_svc

    @staticmethod
    async def extract_data(request: web.Request):
        fact_data = None
        raw_body = await request.read()
        if raw_body:
            try:
                fact_data = json.loads(raw_body)
            except JSONDecodeError as e:
                raise JsonHttpBadRequest('Received invalid json', details=e)
        return fact_data

    async def verify_fact_integrity(self, data):
        out = []
        for x in data:
            try:
                out.append(x.display)
            except Exception as e:
                self.log.warning(f"Unable to properly display fact {x}. Specific error encountered - {e}.")
        return out

    async def verify_relationship_integrity(self, data):
        out = []
        for x in data:
            try:
                out.append(x.flat_display)
            except Exception as e:
                self.log.warning(f"Unable to properly display relationship {x}. Specific error encountered - {e}.")
        return out

    def filter_fact_updates(self, updates: dict) -> dict:
        """Keep only the fields a client may set on a fact: those the fact schema loads.
        Read-only (dump-only) fields, internal attributes and unknown names are dropped. The kept values are
        converted to the types a fact stores, e.g. the name of an origin type to its OriginType.

        :raises RequestValidationError: a kept value is not valid for its field.
        """
        filtered = self._filter_loadable_fields(updates, Fact)
        errors = Fact.schema.validate(filtered, partial=True)
        if errors:
            raise RequestValidationError(message='Invalid fact updates: %s' % errors, errors=errors)
        return self._convert_fact_values(filtered)

    def filter_relationship_updates(self, updates: dict) -> dict:
        """Keep only the fields a client may set on a relationship: those the relationship schema loads and, for
        the facts nested in it (source, target), those the fact schema loads. Read-only (dump-only) fields, internal
        attributes and unknown names are dropped at both levels. The kept values are converted to the types a
        relationship and its facts store.

        :raises RequestValidationError: a kept value is not valid for its field, e.g. a score that is not an
            integer.
        """
        filtered = self._filter_loadable_fields(updates, Relationship)
        for fact_field in ('source', 'target'):
            if isinstance(filtered.get(fact_field), dict):
                filtered[fact_field] = self._filter_loadable_fields(filtered[fact_field], Fact)
        errors = RelationshipSchema(partial=True).validate(filtered)
        if errors:
            raise RequestValidationError(message='Invalid relationship updates: %s' % errors, errors=errors)
        for name, value in filtered.items():
            if name not in ('source', 'target'):
                filtered[name] = Relationship.schema.fields[name].deserialize(value)
            elif isinstance(value, dict):
                filtered[name] = self._convert_fact_values(value)
        return filtered

    @staticmethod
    def _convert_fact_values(values: dict) -> dict:
        return {name: Fact.schema.fields[name].deserialize(value) for name, value in values.items()}

    async def verify_operation_state(self, new_fact):
        if self._data_svc.is_uuid4(new_fact.source):
            operation = (await self._data_svc.locate('operations', match=dict(id=new_fact.source)))
            if operation and await operation[0].is_finished():
                raise InvalidOperationStateError("Cannot add fact to finished operation.")
