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

import abc
import json
import logging
from typing import Any

import marshmallow as ma
from aiohttp import web

from app.api.v2.errors import RequestUnparsableJsonError, RequestValidationError
from app.utility.base_service import BaseService

DEFAULT_LOGGER_NAME = 'rest_api'


class BaseApi(abc.ABC):
    """What all handlers of the v2 API share: the access of the caller, reading of the body, saving of the state, and a log. Each handler registers its own routes."""

    def __init__(self, auth_svc, logger=None):
        self._auth_svc = auth_svc
        self._log = logger or self._create_default_logger()

    @property
    def log(self):
        return self._log

    @abc.abstractmethod
    def add_routes(self, app: web.Application):
        raise NotImplementedError

    async def get_request_permissions(self, request: web.Request):
        return dict(access=tuple(await self._auth_svc.get_permissions(request)))

    @staticmethod
    async def save_state():
        """Call it when a user has deleted something, or has changed what runs: neither may come back if the server ends
        without a teardown."""
        await BaseService.get_service('app_svc').save_state()

    @staticmethod
    async def parse_json_body(request: web.Request, schema: ma.Schema):
        """Read the body of a request and check it.

        :param request: the request
        :param schema: a schema object for the body
        :return: what the schema loads
        :raises RequestUnparsableJsonError: the body is not JSON
        :raises RequestValidationError: the JSON does not fit the schema
        """
        try:
            parsed = schema.load(BaseApi.load_json(await request.text()))
        except (TypeError, json.JSONDecodeError, UnicodeDecodeError):
            raise RequestUnparsableJsonError
        except ma.ValidationError as ex:
            raise RequestValidationError(
                message='Request contains schema-invalid json',
                errors=ex.normalized_messages()
            )
        return parsed

    @staticmethod
    def load_json(body: str) -> Any:
        """Read the body of a request in its handler. The body is the text of the request, so that the charset of its header is used, as the
        check of the body does.

        The check of the body against its schema does not make this safe: a handler is called from deeper in the server, so Python can
        run out of levels only here. And a request that only looks up something has no schema.
        """
        try:
            return json.loads(body)
        except RecursionError:  # it has too many levels of lists and objects
            raise RequestUnparsableJsonError

    @staticmethod
    def _create_default_logger():
        return logging.getLogger(DEFAULT_LOGGER_NAME)
