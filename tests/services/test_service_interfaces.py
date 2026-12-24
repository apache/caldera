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

"""Every service takes the parameters that its interface declares, in the same order and of the same kind, and what the interface
lets a caller leave out can be left out. What a service takes beyond its interface can be left out too. So a caller written against
the interface binds its arguments to the intended ones. The services and the interfaces are found in the code."""

import importlib
import inspect
from pathlib import Path

import pytest

from app.service.interfaces.i_rest_svc import RestServiceInterface
from app.service.rest_svc import RestService
from app.utility.base_service import BaseService

ROOT = Path(__file__).parents[2]
# Methods whose parameters differ for longer. Do not add one: a new or changed method follows its interface.
KNOWN = {
    'ContactService.handle_heartbeat': 'the interface declares no parameter; the service takes whatever an agent reports',
    'EventService.fire_event': 'the interface has one event, the service an exchange, a queue and a time',
    'EventService.observe_event': 'the interface has one event, the service an exchange and a queue, after the callback',
    'FileSvc.save_file': 'the service can also be told not to encrypt, and an encoding',
    'FileSvc.save_multipart_file_upload': 'the service can also be told not to encrypt',
    'LearningService.learn': 'the service can also be told the operation',
}
OTHER_EVENTS = {'EventService.fire_event', 'EventService.observe_event'}  # those of KNOWN that do not begin with the parameters of the interface
COLLECTS = (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD)


def subclasses(cls: type) -> set[type]:
    return {inner for sub in cls.__subclasses__() for inner in {sub, *subclasses(sub)}}


def declared_methods() -> dict[str, tuple]:
    """Every method that an interface declares for a service of core, with that of the service."""
    for path in sorted((ROOT / 'app' / 'service').glob('*.py')):
        importlib.import_module('.'.join(path.relative_to(ROOT).with_suffix('').parts))
    return {'%s.%s' % (service.__name__, name): (inspect.getattr_static(interface, name), inspect.getattr_static(service, name))
            for service in subclasses(BaseService) if service.__module__.startswith('app.service.')
            for interface in service.__mro__[1:] if inspect.isabstract(interface) for name in interface.__abstractmethods__}


def parameters(method) -> list[inspect.Parameter]:
    """The parameters that a caller gives, whether or not the method is static."""
    given = list(inspect.signature(getattr(method, '__func__', method)).parameters.values())
    return given[1:] if given and given[0].name in ('self', 'cls') else given


class TestInterfaces:

    @pytest.fixture(scope='class')
    def methods(self):
        return declared_methods()

    def test_the_services_are_found(self, methods):
        assert len({name.split('.')[0] for name in methods}) >= 11 and len(methods) >= 107
        assert sum(parameter.default is not parameter.empty for declared, _ in methods.values() for parameter in parameters(declared)) >= 31

    def test_every_service_keeps_the_parameters_of_its_interface(self, methods):
        shapes = {name: [[(parameter.name, parameter.kind) for parameter in parameters(method)] for method in pair] for name, pair in methods.items()}
        assert {name: pair for name, pair in shapes.items() if pair[0] != pair[1] and name not in KNOWN} == {}
        assert {name for name in KNOWN if shapes[name][0] == shapes[name][1]} == set(), 'No longer needed: take it off the list'
        # What a service has beyond its interface comes last, or a value given by its place reaches another parameter.
        assert {name for name, (declared, own) in shapes.items() if own[:len(declared)] != declared} == OTHER_EVENTS

    def test_every_service_takes_every_call_that_its_interface_allows(self, methods):
        """Also the methods that are KNOWN to have more parameters: a caller has to be able to leave those out."""
        wrong = {}
        for name, (declared, own) in methods.items():
            given, asked = ({parameter.name for parameter in parameters(method) if parameter.default is parameter.empty and parameter.kind not in COLLECTS}
                            for method in (declared, own))
            can_be_left_out = {parameter.name for parameter in parameters(own)} - asked
            optional = {parameter.name for parameter in parameters(declared) if parameter.default is not parameter.empty}
            if asked - given or optional - can_be_left_out:
                wrong[name] = sorted(asked - given | optional - can_be_left_out)
        assert wrong == {}

    def test_update_operation_takes_access_by_keyword_only(self):
        for cls in (RestServiceInterface, RestService):
            params = inspect.signature(cls.update_operation).parameters
            assert params['access'].kind is inspect.Parameter.KEYWORD_ONLY
            assert list(params) == ['self', 'op_id', 'state', 'autonomous', 'obfuscator', 'access']
