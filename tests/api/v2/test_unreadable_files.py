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

import functools
import inspect
import pathlib

import yaml

from app.objects.c_ability import Ability
from app.objects.c_adversary import Adversary
from app.objects.c_objective import Objective
from app.objects.c_planner import Planner
from app.objects.c_source import Source
from app.objects.secondclass.c_executor import Executor
from app.utility.base_object import BaseObject
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld

# One object for each kind that the API changes in its file.
OBJECTS = dict(
    abilities=lambda: Ability(ability_id='unreadable', name='old', tactic='discovery', technique_id='T1', technique_name='test',
                              executors=[Executor(name='sh', platform='linux', command='run')]),
    adversaries=lambda: Adversary(adversary_id='unreadable', name='old'),
    objectives=lambda: Objective(id='unreadable', name='old'),
    planners=lambda: Planner(planner_id='unreadable', name='old', module='app.planners.atomic', params={}),
    sources=lambda: Source(id='unreadable', name='old', facts=[]),
)
HEALTHY = 'id: unreadable\nname: old\n'
INCOMPLETE = ([{}], [{'wrong': 1}])  # A list with an object that lacks the fields it has to have.
WRONG_VALUES = ({'wrong': 1}, ['wrong'], [None], *INCOMPLETE, None, 5)
# For each kind whose files had another form in an earlier version: fields in that form, and as they are shown.
OLDER_FORMS = dict(planners=[(dict(stopping_conditions=[{'a.b': 1}, {'name': 'c'}]), dict(stopping_conditions=[('a.b', '1'), ('name', 'c')])),
                             (dict(stopping_conditions=None), dict(stopping_conditions=[]))])
NO_MAPPING = ('[', '', 'text', '- entry')
DAMAGED = (*NO_MAPPING, 'id: unreadable\nplugin: [wrong]\nlimits: wrong\n')


class TestUnreadableFiles:
    """A file can be damaged by hand while the server runs. Changing its object then ends in an answer that tells what is wrong,
    and a refused change leaves the file and the object as they were."""

    # Older than this test. The test fails once one of them is repaired, so that the entry goes away.
    KNOWN_ISSUES = {'adversaries': list(NO_MAPPING),  # These three read the file without a check: the answer is an error 500.
                    'planners': list(NO_MAPPING),
                    'sources': list(NO_MAPPING)}

    @staticmethod
    def _has_required_fields(field):
        schema = getattr(getattr(field, 'inner', field), 'schema', None)
        return any(inner.required for inner in schema.load_fields.values()) if schema else False

    @staticmethod
    def _get_update_routes(client):
        """Get the URL and the kind of every PATCH route of an object that has a file, read from the routes of the app."""
        for route in client.app.router.routes():
            handler = getattr(route.handler, '__self__', None)
            if route.method == 'PATCH' and 'update_on_disk_object' in inspect.unwrap(route.handler).__code__.co_names:
                yield handler.ram_key, route.resource.canonical.replace('{%s}' % handler.id_property, 'unreadable')

    async def test_refused_change_changes_nothing(self, api_v2_client, api_cookies, monkeypatch, tmp_path):
        monkeypatch.chdir(tmp_path)
        data_svc = BaseService.get_service('data_svc')
        routes = dict(self._get_update_routes(api_v2_client))
        assert set(routes) == set(OBJECTS), 'Give each kind an example in OBJECTS.'
        failed = {}
        for kind, url in routes.items():
            path = pathlib.Path('data', kind, 'discovery' if kind == 'abilities' else '', 'unreadable.yml')
            path.parent.mkdir(parents=True)
            for content in (HEALTHY, *DAMAGED, None):  # None: the file is gone.
                data_svc.ram[kind].clear()
                obj = OBJECTS[kind]()
                obj.access = BaseWorld.Access.RED
                await data_svc.store(obj)
                path.unlink(missing_ok=True)
                if content is not None:
                    path.write_text(content)
                before = obj.display
                resp = await api_v2_client.patch(url, cookies=api_cookies, json=dict(name='new'))
                assert content != HEALTHY or resp.status == 200, (kind, 'The change itself is refused, so this test would prove nothing.')
                after = path.read_text() if path.exists() else None
                unchanged = after == content and [o.display for o in data_svc.ram[kind]] == [before]
                if resp.status >= 500 or (resp.status >= 400 and not unchanged):
                    failed.setdefault(kind, []).append(content)
        assert failed == self.KNOWN_ISSUES

    async def test_refused_value_changes_nothing(self, api_v2_client, api_cookies, monkeypatch, tmp_path):
        """Every field of every kind gets values of another form. A refused one leaves the file and the object as they were, and
        whatever the answer is, the next start can read the file. An object in a list needs all that it has to have."""
        monkeypatch.chdir(tmp_path)
        data_svc = BaseService.get_service('data_svc')
        failed, refused, incomplete = set(), 0, set()
        for kind, url in self._get_update_routes(api_v2_client):
            path = pathlib.Path('data', kind, 'discovery' if kind == 'abilities' else '', 'unreadable.yml')
            path.parent.mkdir(parents=True)
            data_svc.ram[kind].clear()
            obj = OBJECTS[kind]()
            obj.access = BaseWorld.Access.RED
            await data_svc.store(obj)
            path.write_text(HEALTHY)
            assert (await api_v2_client.patch(url, cookies=api_cookies, json=dict(name='old'))).status == 200
            first, before = path.read_text(), obj.display
            fields = {field.data_key or name: field for name, field in obj.schema.load_fields.items()}
            for field in fields:
                for wrong in WRONG_VALUES:
                    status = (await api_v2_client.patch(url, cookies=api_cookies, json={field: wrong})).status
                    if wrong in INCOMPLETE and self._has_required_fields(fields[field]):
                        incomplete.add((kind, field))
                        if status == 200:
                            failed.add((kind, field, str(wrong)))
                    if status == 200:
                        data_svc.ram[kind].clear()
                    elif path.read_text() != first or [o.display for o in data_svc.ram[kind]] != [before]:
                        failed.add((kind, field, str(wrong)))
                    refused += status != 200
                    load = data_svc.load_ability_file if kind == 'abilities' else functools.partial(data_svc.load_yaml_file, type(obj))
                    try:
                        await load(str(path), BaseWorld.Access.RED)
                    except Exception:
                        failed.add((kind, field, str(wrong)))
                    path.write_text(first)
                    data_svc.ram[kind].clear()
                    await load(str(path), BaseWorld.Access.RED)
                    before = data_svc.ram[kind][0].display
        assert failed == set()
        assert refused >= 206 and len(incomplete) >= 3, (refused, incomplete)

    async def test_file_of_an_earlier_version_can_be_changed(self, api_v2_client, api_cookies, monkeypatch, tmp_path):
        """Another field is changed. What the file had in the older form stays, also after the next start."""
        monkeypatch.chdir(tmp_path)
        data_svc = BaseService.get_service('data_svc')
        routes = dict(self._get_update_routes(api_v2_client))
        converted = {kind for kind in routes if type(OBJECTS[kind]()).convert_file_data.__func__ is not BaseObject.convert_file_data.__func__}
        assert converted == set(OLDER_FORMS), 'Give each kind that converts its files an example in OLDER_FORMS.'
        for kind, forms in OLDER_FORMS.items():
            path = pathlib.Path('data', kind, 'unreadable.yml')
            path.parent.mkdir(parents=True)
            for older, shown in forms:
                path.write_text(yaml.safe_dump(dict(id='unreadable', name='old', **older)))
                object_class = type(OBJECTS[kind]())
                data_svc.ram[kind].clear()
                await data_svc.load_yaml_file(object_class, str(path), BaseWorld.Access.RED)
                resp = await api_v2_client.patch(routes[kind], cookies=api_cookies, json=dict(description='new'))
                assert resp.status == 200, (kind, older, await resp.text())
                for _ in ('now', 'after the next start'):
                    obj, = data_svc.ram[kind]
                    assert obj.description == 'new'
                    assert {name: [(fact.trait, fact.value) for fact in getattr(obj, name)] for name in shown} == shown
                    data_svc.ram[kind].clear()
                    await data_svc.load_yaml_file(object_class, str(path), BaseWorld.Access.RED)
