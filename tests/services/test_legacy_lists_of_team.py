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

"""A list of the rest service, which plugins ask, shows a team what it can use: its own objects and the shared ones. Of any
other object that one of them names, the list has only the id.

The kinds of objects come from the data service and the fields from their schemas, so a new kind or field is tested without
a change here.
"""

import inspect
import json
import pkgutil
from importlib import import_module

import marshmallow as ma
import pytest

import app.objects
from app.objects.interfaces.i_object import FirstClassObjectInterface
from app.objects.secondclass.c_executor import Executor
from app.service.data_svc import DataService
from app.service.rest_svc import RestService
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld

Access = BaseWorld.Access
OWNERS = (Access.RED, Access.BLUE, Access.HIDDEN, Access.APP)


def _classes():
    for module in pkgutil.iter_modules(app.objects.__path__):
        import_module('app.objects.%s' % module.name)
    return [cls for cls in FirstClassObjectInterface.__subclasses__() if cls.__module__.startswith('app.objects.')]


CLASSES = _classes()


def _id_name(cls):
    """The name that a class has for its id: `id`, `<class>_id`, `paw` or, if it has none of these, `name`."""
    names = inspect.signature(cls).parameters
    return next(name for name in ('id', '%s_id' % cls.__name__.lower(), 'paw', 'name') if name in names)


def _store(ram, cls, owner, object_id, names=None):
    """Put an object of an owner in the data service, with a text of the owner in it. If `names` is an id, all other texts
    in the object and all its lists of texts name that id."""
    values = {'name': object_id, 'description': 'text of %s' % owner.name, _id_name(cls): object_id}
    parameters = inspect.signature(cls).parameters
    values.update({name: None for name, parameter in parameters.items() if name not in values and
                   parameter.default is parameter.empty and parameter.kind is not parameter.VAR_KEYWORD})
    if 'executors' in parameters:
        values['executors'] = [Executor('sh', 'linux')]
    if inspect.isabstract(cls):
        cls = type(cls.__name__, (cls,), dict.fromkeys(cls.__abstractmethods__))
    obj = cls(**{name: value for name, value in values.items() if name in parameters})
    for name, field in cls.schema.load_fields.items():
        if names and name not in (*values, 'access') and name in vars(obj):
            if isinstance(field, ma.fields.List) and isinstance(field.inner, (ma.fields.String, ma.fields.Raw)):  # Raw: a profile step
                setattr(obj, name, [names])
            elif isinstance(field, ma.fields.String):
                setattr(obj, name, names)
    obj.access = owner
    before = {kind: len(objects) for kind, objects in ram.items()}
    obj.store(ram)
    return next(kind for kind, objects in ram.items() if len(objects) > before[kind])


@pytest.fixture
def rest_svc(init_base_world, monkeypatch):
    """The service, with an object of each kind and owner. All objects of an owner have the same id."""
    monkeypatch.setattr(BaseService, '_services', {})
    ram = DataService().ram
    for cls in CLASSES:
        for owner in OWNERS:
            _store(ram, cls, owner, 'id-of-%s' % owner.name)
    assert len(CLASSES) >= 11 and all(ram.values())
    return RestService()


@pytest.mark.parametrize('team', OWNERS[:-1])
@pytest.mark.parametrize('cls', CLASSES, ids=lambda cls: cls.__name__)
async def test_a_list_shows_what_the_team_can_use(rest_svc, cls, team):
    ram, access = rest_svc.get_service('data_svc').ram, dict(access=(team, Access.APP))
    for owner in OWNERS:
        kind = _store(ram, cls, team, 'names-%s' % owner.name, names='id-of-%s' % owner.name)
    shown = json.dumps(await rest_svc.display_objects(kind, access), default=str)
    assert all('names-%s' % owner.name in shown for owner in OWNERS)
    assert [owner for owner in OWNERS if 'text of %s' % owner.name in shown and owner not in (team, Access.APP)] == []


@pytest.mark.parametrize('team', OWNERS[:-1])
async def test_an_adversary_is_shown_with_what_its_team_can_see(rest_svc, team):
    """Its abilities and objective have their texts. An objective that the team cannot use stays an id, and so does the ability
    of a step that is kept as an object."""
    ram, [cls] = rest_svc.get_service('data_svc').ram, [cls for cls in CLASSES if cls.__name__ == 'Adversary']
    for owner in OWNERS:
        _store(ram, cls, team, 'names-%s' % owner.name, names='id-of-%s' % owner.name)
    for access, visible in ((dict(access=(team, Access.APP)), (team, Access.APP)), ({}, OWNERS)):  # {} is for code in the server
        shown = {adv['name']: adv for adv in await rest_svc.display_objects('adversaries', access)}
        for owner in OWNERS:
            adversary, text = shown['names-%s' % owner.name], 'text of %s' % owner.name
            assert [ability['description'] for ability in adversary['atomic_ordering']] == [text] * (owner in visible)
            objective = adversary['objective']
            assert objective['description'] == text if owner in visible else objective == 'id-of-%s' % owner.name
        for adversary in ram['adversaries']:
            adversary.atomic_ordering = [dict(ability_id=ability_id, metadata={}) for ability_id in adversary.atomic_ordering]
        shown = {adv['name']: adv for adv in await rest_svc.display_objects('adversaries', access)}
        for owner in OWNERS:
            [ability], text = shown['names-%s' % owner.name]['atomic_ordering'], 'text of %s' % owner.name
            assert ability['ability_id'] == 'id-of-%s' % owner.name and (ability['description'] == text) == (owner in visible)
        for adversary in ram['adversaries']:
            adversary.atomic_ordering = adversary.ability_ids
