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

import pytest

from app.api.v2 import errors
from app.api.v2 import validation


def test_check_positive_integer_throws_on_non_int():
    with pytest.raises(errors.DataValidationError):
        validation.check_positive_integer(None)


def test_check_positive_integer_throws_on_negative_int():
    with pytest.raises(errors.DataValidationError):
        validation.check_positive_integer(-1)


def test_check_positive_integer_passes_on_zero():
    thrown = None

    try:
        validation.check_positive_integer(0)
    except Exception as ex:
        thrown = ex
    assert thrown is None


def test_check_positive_integer_passes_on_positive_int():
    thrown = None

    try:
        validation.check_positive_integer(100)
    except Exception as ex:
        thrown = ex
    assert thrown is None


def test_check_not_empty_string_throws_on_non_string():
    with pytest.raises(errors.DataValidationError):
        validation.check_not_empty_string(None)


def test_check_not_empty_string_throws_on_empty_string():
    with pytest.raises(errors.DataValidationError):
        validation.check_not_empty_string('')


def test_check_not_empty_string_passes_on_non_empty_string():
    thrown = None

    try:
        validation.check_not_empty_string('foobar')
    except Exception as ex:
        thrown = ex
    assert thrown is None


@pytest.mark.parametrize('host', ['0.0.0.0', '127.0.0.1'])
def test_check_ip_address_and_port_passes_on_an_address(host):
    assert validation.check_ip_address_and_port(f'{host}:7012') == f'{host}:7012'


@pytest.mark.parametrize('host', ['server.example', 'localhost', 'server'])
def test_check_ip_address_and_port_throws_on_a_host_name(host):
    """A name can stand for several addresses."""
    with pytest.raises(errors.DataValidationError):
        validation.check_ip_address_and_port(f'{host}:7012')
