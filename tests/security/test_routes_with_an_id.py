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

"""Asks each v2 route that has an id for the objects of every owner. A team gets its own objects and the shared ones.

The routes come from the app and the kinds of objects from the data service, so a new one is tested without a change here.
"""

import base64
import inspect
import pkgutil
import re
from importlib import import_module
from unittest import mock

import pytest

import app.objects
from app.api.v2 import make_app
from app.objects.c_ability import Ability
from app.objects.c_adversary import Adversary
from app.objects.interfaces.i_object import FirstClassObjectInterface
from app.objects.secondclass.c_executor import Executor
from app.objects.secondclass.c_link import Link
from app.objects.secondclass.c_variation import Variation
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld

Access = BaseWorld.Access
KEYS = {Access.RED: {'KEY': 'ADMIN123'}, Access.BLUE: {'KEY': 'BLUEADMIN123'}}
OWNERS = (Access.RED, Access.BLUE, Access.HIDDEN, Access.APP)
PARAMETER = r'{(\w+)(?::(?:[^{}]|{[^{}]*})*)?}'
ROUTES = sorted({route.resource.canonical for route in make_app(mock.MagicMock()).router.routes()
                 if route.method == 'GET' and re.search(PARAMETER, route.resource.canonical)})


def _store(ram, owner):
    """One object of each kind for an owner, with the id `id-of-<owner>` and a text of the owner -> {kind: the kinds}."""
    for module in pkgutil.iter_modules(app.objects.__path__):
        import_module('app.objects.%s' % module.name)
    object_id, text = 'id-of-%s' % owner.name, 'text of %s' % owner.name
    executor = Executor('sh', 'linux', command=text, variations=[Variation(text, text)])
    link = Link(command=base64.b64encode(text.encode()).decode(), paw=object_id, id=object_id, executor=executor,
                ability=Ability(ability_id=object_id, name=text))
    for cls in FirstClassObjectInterface.__subclasses__():
        if not cls.__module__.startswith('app.objects.'):
            continue
        parameters = inspect.signature(cls).parameters
        values = dict(name=text, description=text, host=text, executors=[executor] if cls.__name__ == 'Ability' else ['sh'])
        id_name = next(name for name in ('id', '%s_id' % cls.__name__.lower(), 'paw', 'name') if name in parameters)
        values[id_name] = object_id
        values.update({name: None for name, parameter in parameters.items() if name not in values and
                       parameter.default is parameter.empty and parameter.kind is not parameter.VAR_KEYWORD})
        made = type(cls.__name__, (cls,), dict.fromkeys(cls.__abstractmethods__)) if inspect.isabstract(cls) else cls
        obj = made(**{name: value for name, value in values.items() if name in parameters})
        obj.access = owner
        if cls.__name__ == 'Operation':
            obj.adversary, obj.chain = Adversary(name=text), [link]
        obj.store(ram)


@pytest.fixture
async def ask(api_v2_client):
    ram = BaseService.get_service('data_svc').ram
    for owner in OWNERS:
        _store(ram, owner)
    assert len(ram) >= 11 and all(len(objects) >= len(OWNERS) for objects in ram.values())

    async def ask(team, route, owner):
        path = re.sub(PARAMETER, 'id-of-%s' % owner.name, route)
        response = await api_v2_client.get('/api/v2' + path, headers=KEYS[team], json={})
        return response.status, await response.text()
    return ask


async def test_a_team_gets_what_it_can_use(ask):
    shown = set()
    for team in KEYS:
        for route in ROUTES:
            for owner in OWNERS:
                status, answer = await ask(team, route, owner)
                assert status < 500, (team, route, owner)
                if 'text of %s' % owner.name in answer:
                    assert owner in (team, Access.APP), (team, route, owner)
                    shown.add((route, team, owner))
    # these show what belongs to the own team and to everyone
    assert len({route for route, _, _ in shown}) >= 13 and len(ROUTES) >= 20
    assert len(shown) == len({route for route, _, _ in shown}) * 4
