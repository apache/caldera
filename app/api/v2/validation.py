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

from app.api.v2.errors import DataValidationError


def _is_integer(value):
    return isinstance(value, int)


def _is_string(value):
    return isinstance(value, (str, bytes))


def check_positive_integer(value, name=None):
    if not _is_integer(value) or value < 0:
        raise DataValidationError(
            message='Value must be a positive integer',
            name=name,
            value=value,
        )


def check_not_empty_string(value, name=None):
    if not _is_string(value) or len(value) == 0:
        raise DataValidationError(
            message='Value must be a non-empty string',
            name=name,
            value=value
        )
