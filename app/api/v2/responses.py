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
import logging

from aiohttp import web
from json import JSONDecodeError

from aiohttp.web_exceptions import HTTPUnprocessableEntity
from marshmallow.exceptions import ValidationError

from app.api.v2 import errors
from app.api.v2.schemas.error_schemas import JsonHttpErrorSchema

DEFAULT_LOGGER_NAME = 'rest_api'


class JsonHttpErrorResponse:
    """Base class for json formatted versions of aiohttp responses."""

    def __init__(self, error, details=None, **kwargs):
        kwargs['content_type'] = 'application/json'
        kwargs['text'] = JsonHttpErrorSchema.serialize(error, details)
        super().__init__(**kwargs)


class JsonHttpBadRequest(JsonHttpErrorResponse, web.HTTPBadRequest):
    """An HTTP 400 response with a json formatted body."""


class JsonHttpForbidden(JsonHttpErrorResponse, web.HTTPForbidden):
    """An HTTP 403 response with a json formatted body."""
    pass


class JsonHttpNotFound(JsonHttpErrorResponse, web.HTTPNotFound):
    """An HTTP 404 response with a json formatted body."""


class JsonHttpConflict(JsonHttpErrorResponse, web.HTTPConflict):
    """An HTTP 409 response with a json formatted body."""


class JsonHttpRequestEntityTooLarge(JsonHttpErrorResponse, web.HTTPRequestEntityTooLarge):
    """An HTTP 413 response with a json formatted body."""

    def __init__(self, error, details=None, max_size=0, **kwargs):  # aiohttp asks for the limit, but uses it only in a text of its own
        super().__init__(error, details, max_size=max_size, **kwargs)


class JsonHttpInternalServerError(JsonHttpErrorResponse, web.HTTPInternalServerError):
    """An HTTP 500 response with a json formatted body."""


def _has_half_a_pair(body: bytes) -> bool:
    """True if a text in this JSON has half of a pair of surrogates, such as `\\ud800`: JSON can write it, UTF-8 cannot."""
    try:
        json.dumps(json.loads(body), ensure_ascii=False).encode()
    except UnicodeEncodeError:
        return True
    except ValueError:  # It is not JSON.
        pass
    return False


def _has_too_long_a_number(body: bytes) -> bool:
    """True if this JSON has a whole number with more digits than Python reads."""
    try:
        json.loads(body)
    except (JSONDecodeError, UnicodeDecodeError):  # It is not JSON.
        pass
    except ValueError:
        return True
    return False


def _log_error(request):
    """The cause can also be an error in a handler, which the response does not show."""
    logging.getLogger(DEFAULT_LOGGER_NAME).warning('Error handling %s %s', request.method, request.raw_path, exc_info=True)


@web.middleware
async def apispec_request_validation_middleware(request, handler):
    """Middleware to handle errors thrown by schema validation

    Must be added before `validation_middleware`"""
    try:
        return await handler(request)
    except TypeError as ex:
        # ex: Schema `post_load()` instantiates an object, but required
        #   argument is missing
        _log_error(request)
        raise JsonHttpBadRequest(
            error='Error parsing JSON',
            details=str(ex)
        )
    except AttributeError as ex:
        # ex: JSON contains attribute that does not exist in Schema
        # Or any other AttributeError...
        _log_error(request)
        raise JsonHttpBadRequest(
            error='AttributeError',
            details=str(ex)
        )
    except ValidationError as ex:
        # ex: List of objects sent when single object expected
        formatted_message = json.dumps({"json": ex.messages}, indent=2)
        raise HTTPUnprocessableEntity(
            text=formatted_message
        )
    except RecursionError:
        if request.app['_apispec_request_data_name'] in request:  # The body was read, so this comes from the handler.
            raise
        raise HTTPUnprocessableEntity(
            text=json.dumps({"json": "The body has too many levels of lists and objects."}, indent=2)
        )
    except JSONDecodeError as ex:
        raise JsonHttpBadRequest(
            error='Unexpected error occurred while parsing json',
            details=str(ex)
        )
    except UnicodeDecodeError as ex:
        if ex.object != await request.read():
            raise  # It is about a file of the server, not about the request.
        raise JsonHttpBadRequest(
            error='Unexpected error occurred while parsing json',
            details=str(ex)
        )
    except UnicodeEncodeError as ex:
        if not _has_half_a_pair(await request.read()):
            raise  # It is about a text of the server, not about the request.
        raise JsonHttpBadRequest('A text in the request has a character that UTF-8 cannot write', details=ex.reason)
    except ValueError:
        if not _has_too_long_a_number(await request.read()):
            raise  # It is not about the request.
        raise JsonHttpBadRequest('A whole number in the request has too many digits')


@web.middleware
async def json_request_validation_middleware(request, handler):
    """Middleware that converts json decoding and marshmallow validation
    errors into 400 responses w/ json bodies.
    """
    try:
        return await handler(request)
    except errors.DataValidationError as ex:
        raise JsonHttpBadRequest(
            error=str(ex),
            details={ex.name: ex.value}
        )
    except errors.RequestValidationError as ex:
        raise JsonHttpBadRequest('Received invalid json', details=ex.errors)
    except errors.RequestUnparsableJsonError:
        raise JsonHttpBadRequest('Unexpected error occurred while parsing json')
