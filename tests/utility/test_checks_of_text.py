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
"""A check whether a text has a certain form looks at the whole text: with something after it, the answer is no.

The checks are found in app/: the functions is_..., valid_... and validate_... that take one value and no object. A new one needs
a line in VALID, or in OTHER with the reason."""
import importlib
import inspect
import re
from pathlib import Path

import pytest

import app

ID = 'a3f1c2d4-5b6e-4f7a-8c9d-0e1f2a3b4c5d'
AFTER = ['\n', '\nmore', ' ', ' more', '/more']
VALID = {  # check -> a text that it accepts
    'api.v2.validation._is_host': '10.0.0.1',
    'api.v2.validation._is_host_and_port': 'example.org:80',
    'api.v2.validation._is_host_name': 'example.org',
    'learning.p_ip.Parser._is_valid_ip': '10.0.0.1',
    'objects.c_operation.Operation.is_valid_jitter': '2/8',
    'service.file_svc.FileSvc._validate_filename': 'file.txt',
    'service.file_svc.FileSvc.is_extension_xored': 'file.xored',
    'service.rest_svc.RestService._is_file_id': ID,
    'utility.base_world.BaseWorld.is_base64': 'YWJj',
    'utility.base_world.BaseWorld.is_uuid4': ID,
    'utility.config_util.is_plain_name': 'splunkd',
}
OTHER = {
    'api.v2.managers.operation_api_manager.OperationApiManager._is_step': 'takes an ability',
    'api.v2.security.is_handler_authentication_exempt': 'takes a function',
    'api.v2.validation._is_http_address': 'a path may follow the address',
    'api.v2.validation._is_integer': 'takes a number',
    'api.v2.validation._is_string': 'every text is one',
    'contacts.contact_ftp.FtpHandler._is_plain_name': 'the name of a file may have spaces and line breaks',
    'service.app_svc.AppService._is_note': 'takes a list',
    'service.file_svc.FileSvc._is_plain_file_name': 'the name of a file may have spaces',
    'utility.base_planning_svc.BasePlanningService._is_fact_bound': 'takes a fact',
    'utility.config_util._is_hashed': 'looks only at how the text starts',
    'utility.config_validator._Validator.valid_version': 'every text that is not blank is one',
    'utility.doctor.is_page_source': 'takes a path',
}


def _checks():
    """{name: function}"""
    found = {}
    for file in Path(app.__file__).parent.rglob('[!_]*.py'):
        path = '.'.join(file.relative_to(Path(app.__file__).parent).with_suffix('').parts)
        module = importlib.import_module('app.' + path)
        for owner in [module] + [cls for cls in vars(module).values() if inspect.isclass(cls) and cls.__module__ == module.__name__]:
            for name, item in vars(owner).items():
                function = item.__func__ if isinstance(item, staticmethod) else item if owner is module else None
                if inspect.isfunction(function) and function.__module__ == module.__name__ and re.match('_?(is|valid|validate)_', name) \
                        and len(inspect.signature(function).parameters) == 1:
                    found['.'.join([path, name] if owner is module else [path, owner.__name__, name])] = function
    return found


def test_tables_match_the_app():
    found = _checks()
    assert set(found) == set(VALID) | set(OTHER)
    assert len(VALID) >= 11  # the rules read an address themselves now, see test_ip_rule.py


@pytest.mark.parametrize('name', VALID)
async def test_check_looks_at_the_whole_text(name):
    async def accepts(text):
        answer = _checks()[name](text)
        return bool(await answer if inspect.isawaitable(answer) else answer)
    assert await accepts(VALID[name])
    assert [after for after in AFTER if await accepts(VALID[name] + after)] == []
