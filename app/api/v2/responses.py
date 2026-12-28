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
import re
from encodings.aliases import aliases

from aiohttp import hdrs, web
from aiohttp.multipart import BodyPartReader, MultipartReader
from json import JSONDecodeError

from aiohttp.web_exceptions import HTTPUnprocessableEntity
from marshmallow.exceptions import ValidationError

from app.api.v2 import errors
from app.api.v2.schemas.error_schemas import JsonHttpErrorSchema

DEFAULT_LOGGER_NAME = 'rest_api'

# How the text of a request may be written. JSON is UTF-8 (RFC 8259), and so is what browsers, agents and most programs send. The others
# are what some libraries for Java, .NET and Windows name when nobody has told them otherwise.
CODECS = ('utf_8', 'ascii', 'latin_1', 'cp1252', 'utf_16', 'utf_16_le', 'utf_16_be')
CHARSETS = frozenset(CODECS).union(alias for alias, codec in aliases.items() if codec in CODECS)  # all names that Python knows them by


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
        """Build the response from a message and, if given, details.

        :param error: what is too large, for the user
        :param details: more about it, None for nothing
        :param max_size: the limit in bytes for aiohttp; the body of the response does not show it
        :param kwargs: other arguments of the aiohttp response, such as headers
        """
        super().__init__(error, details, max_size=max_size, **kwargs)


class JsonHttpUnsupportedMediaType(JsonHttpErrorResponse, web.HTTPUnsupportedMediaType):
    """An HTTP 415 response with a json formatted body."""


class JsonHttpInternalServerError(JsonHttpErrorResponse, web.HTTPInternalServerError):
    """An HTTP 500 response with a json formatted body."""


def require_known_charset(charset: str | None) -> None:
    """Accept the name of a charset that a request gives for its text, or no name, which means UTF-8.

    :raises JsonHttpUnsupportedMediaType: it is none of CHARSETS
    """
    if charset and charset.lower().replace('-', '_') not in CHARSETS:
        raise JsonHttpUnsupportedMediaType('The charset of the request is not supported', details='Send the text as UTF-8')


class FormPart(BodyPartReader):
    """A part of a form. It can name charsets of its own: one for its text, and one for each name in its header."""

    def __init__(self, *args, **kwargs):
        """Read the header of the part, and refuse names in it that the server cannot read.

        :param args: as for BodyPartReader of aiohttp, which makes the parts
        :param kwargs: as for BodyPartReader
        :raises JsonHttpUnsupportedMediaType: a name comes in several pieces, or in a charset that is none of CHARSETS
        """
        super().__init__(*args, **kwargs)
        for item in self.headers.get(hdrs.CONTENT_DISPOSITION, '').split(';'):
            name, _, value = item.partition('=')
            name = name.strip()
            if re.search(r'\*\d+\*?$', name):  # a name in pieces is for mail, and RFC 7578 has none in a form
                raise JsonHttpUnsupportedMediaType('A name in a form has to be in one piece', details='Send the text as UTF-8')
            if name.endswith('*'):  # as in filename*=utf-8''name
                require_known_charset(value.partition("'")[0].strip())

    def get_charset(self, default: str) -> str:
        """Return the charset that this part names for its text, or default if it names none.

        :raises JsonHttpUnsupportedMediaType: the charset is none of CHARSETS
        """
        charset = super().get_charset(default) or default
        require_known_charset(charset)
        return charset


# Whoever reads a form gets these parts, plugins too: aiohttp asks this attribute for the class.
MultipartReader.part_reader_cls = FormPart


def _has_half_a_pair(body: bytes, charset: str) -> bool:
    """True if a text in this JSON has half of a pair of surrogates, such as `\\ud800`: JSON can write it, UTF-8 cannot."""
    try:
        json.dumps(json.loads(body.decode(charset)), ensure_ascii=False).encode()
    except UnicodeEncodeError:
        return True
    except ValueError:  # It is not JSON.
        pass
    return False


def _has_too_long_a_number(body: bytes, charset: str) -> bool:
    """True if this JSON has a whole number with more digits than Python reads."""
    try:
        json.loads(body.decode(charset))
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
    """Middleware to handle errors thrown by schema validation, and to refuse a body in a charset that is none of CHARSETS

    Must be added before `validation_middleware`"""
    if request.body_exists:
        require_known_charset(request.charset)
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
        if ex.object.rstrip() != (await request.read()).rstrip():  # a form is read without the end of its last line
            raise  # It is about a file of the server, not about the request.
        raise JsonHttpBadRequest(
            error='Unexpected error occurred while parsing json',
            details=str(ex)
        )
    except UnicodeEncodeError as ex:
        if not _has_half_a_pair(await request.read(), request.charset or 'utf-8'):
            raise  # It is about a text of the server, not about the request.
        raise JsonHttpBadRequest('A text in the request has a character that UTF-8 cannot write', details=ex.reason)
    except ValueError:
        if not _has_too_long_a_number(await request.read(), request.charset or 'utf-8'):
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
