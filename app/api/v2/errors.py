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

class DataValidationError(Exception):
    def __init__(self, message=None, name=None, value=None):
        super().__init__(message or 'Data validation error occurred')
        self.name = name
        self.value = value


class RequestBodyParseError(Exception):
    """Base class for HTTP body parsing errors."""
    pass


class RequestValidationError(RequestBodyParseError):
    """Raised when an http request body contains json that is not schema-valid."""

    def __init__(self, message=None, errors=None):
        super().__init__(message or 'Schema validation error occurred while parsing json body')
        self.errors = errors


class RequestUnparsableJsonError(RequestBodyParseError):
    """Raised when a request body is not parsable (i.e., it is not well-formed json)"""

    def __init__(self, message=None):
        super().__init__(message or 'Request json could not be parsed')
