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
import os
from pathlib import Path

import marshmallow as ma
import pytest
import yaml

from app.objects.c_ability import Ability, AbilitySchema
from app.objects.c_adversary import STEP_PLATFORMS, Adversary, AdversarySchema, StepSchema
from app.objects.c_objective import Objective
from app.objects.c_planner import Planner
from app.objects.c_plugin import Plugin
from app.objects.c_source import Source
from app.utility.base_service import BaseService

ROOT = Path(__file__).parents[3]
PROFILE = 'kept'
# Core works out the first and sets the second from the place of the file, so they are not part of what a profile says.
KEPT_FIELDS = set(AdversarySchema().fields) - {'has_repeatable_abilities', 'plugin', 'adversary_id'}


def example(field, name):
    """A value for a schema field, with every field below it."""
    if isinstance(field, ma.fields.Nested):
        return example(field.schema, name)
    if isinstance(field, ma.Schema):
        return {key: example(child, key) for key, child in field.fields.items()}
    if isinstance(field, ma.fields.Dict):
        return {platform: example(field.value_field, name) for platform in STEP_PLATFORMS}
    if isinstance(field, ma.fields.List):
        return [example(field.inner, name)]
    for kind, value in ((ma.fields.Boolean, True), (ma.fields.Integer, 3), (ma.fields.Float, 1.5)):
        if isinstance(field, kind):
            return value
    assert isinstance(field, (ma.fields.String, ma.fields.Raw)), 'Give example() a value for %r.' % field
    return 'own %s: café "\\n" \\' % name


def field_names(schema, above=()):
    """The path of every field of a schema, and of the schemas inside it."""
    for name, field in schema.fields.items():
        yield (*above, name)
        while isinstance(field, (ma.fields.List, ma.fields.Dict)):
            field = field.inner if isinstance(field, ma.fields.List) else field.value_field
        if isinstance(field, ma.fields.Nested):
            yield from field_names(field.schema, (*above, name))


def known_steps():
    """A step with every field, one step for each field of the metadata alone, and the short forms."""
    full = dict(example(StepSchema(), 'step'), ability_id='known')
    steps = [full, *(dict(ability_id='known', metadata={name: value}) for name, value in full['metadata'].items()),
             'known', dict(ability_id='known')]
    for position, step in enumerate(steps):
        if isinstance(step, dict) and 'step_id' in step.get('metadata', {}):
            step['metadata'] = dict(step['metadata'], step_id='%s %d' % (step['metadata']['step_id'], position))
    return steps


def steps_with_unknown_fields():
    """Fields that this version does not know, also with the name of something that the legacy API shows of an ability."""
    names = [*sorted(set(AbilitySchema().fields) - set(StepSchema().fields)), 'step', 'id', 'later']
    return [*(dict(ability_id='known', **{name: example(ma.fields.String(), name)}) for name in names),
            dict(ability_id='known', metadata=dict(later=dict(deep=['kept'])))]


def routes(app):
    """Every route of the v2 API with the schema of its body, if it has one."""
    for route in app.router.routes():
        schemas = [entry['schema'] for entry in getattr(route.handler, '__schemas__', ()) if entry['location'] == 'json']
        yield route.method, route.resource.canonical, schemas[0] if schemas else None


def as_saved(shown):
    """Read what an answer shows of a profile. The legacy API shows the ability of every step, with a step object beside it."""
    abilities, objective = set(AbilitySchema().fields), shown.get('objective')
    steps = [entry.get('step', entry['ability_id']) if isinstance(entry, dict) and abilities <= set(entry) else entry
             for entry in shown['atomic_ordering']]
    return dict({name: shown.get(name) for name in KEPT_FIELDS}, atomic_ordering=steps,
                objective=objective['id'] if isinstance(objective, dict) else objective)


def profiles_in(answer):
    """The profile, wherever an answer shows it."""
    if isinstance(answer, dict):
        if 'atomic_ordering' in answer and PROFILE in (answer.get('adversary_id'), answer.get('id')):
            yield as_saved(answer)
        answer = list(answer.values())
    if isinstance(answer, list):
        for entry in answer:
            yield from profiles_in(entry)


def profile_with(steps):
    """A profile with a value in every field."""
    return dict({name: example(field, name) for name, field in AdversarySchema().fields.items() if name in KEPT_FIELDS},
                objective='own objective', atomic_ordering=steps)


@pytest.fixture
async def server(api_v2_client, api_cookies, tmp_path, monkeypatch):
    """The test server on an empty data folder, so that no file of this checkout is changed."""
    monkeypatch.chdir(tmp_path)
    for name in ('adversaries', 'results'):
        os.makedirs(os.path.join('data', name))
    data_svc = BaseService.get_service('data_svc')
    for obj in (Ability(ability_id='known', name='known'), Objective(id='default', name='default'), Objective(id='own objective', name='own'),
                Source(id='basic', name='basic'),
                Planner(planner_id='able', name='able', description='', module='test', supports_steps=True)):
        await data_svc.store(obj)

    class Server:
        app = api_v2_client.app._subapps[0]

        def __init__(self):
            self.data_svc = data_svc

        async def ask(self, method, path, body=None):
            answer = await api_v2_client.request(method, path.format_map(dict.fromkeys(('adversary_id', 'id', 'paw', 'name', 'operation_id',
                                                 'planner_id', 'ability_id', 'link_id'), PROFILE)), cookies=api_cookies, json=body)
            text = await answer.text()
            return answer.status, json.loads(text) if 'json' in answer.content_type and text else text

        async def load_files(self):
            await data_svc._load_adversaries(Plugin(name='test', data_dir='data', access=data_svc.Access.RED))

        async def restart(self):
            kinds = list(data_svc.ram)
            await data_svc.save_state()
            data_svc.ram.update({kind: [] for kind in kinds})
            await data_svc.restore_state()

        async def shown(self):
            """The profile as every place shows it that shows it at all."""
            found = {}
            for method, path, _ in routes(self.app):
                if method == 'GET' or (method == 'POST' and '{' in path):
                    found[method, path] = await self.ask(method, path, {} if method == 'POST' else None)
            for index in data_svc.ram:
                found['legacy POST', index] = await self.ask('POST', '/api/rest', dict(index=index))
                found['legacy GET', index] = await self.ask('GET', '/api/%s' % index)
            found['legacy POST', 'operation_report'] = await self.ask('POST', '/api/rest', dict(index='operation_report', op_id=PROFILE))
            if os.path.exists('data/adversaries/%s.yml' % PROFILE):
                with open('data/adversaries/%s.yml' % PROFILE) as f:
                    found['file', 'adversaries'] = 200, yaml.safe_load(f)
            shown = {place: list(profiles_in(answer)) for place, (status, answer) in found.items() if status == 200}
            return {place: profiles for place, profiles in shown.items() if profiles}
    return Server()


def with_phases(profile):
    """The same profile with its steps under the name that they had in older versions, one phase for each step."""
    steps = {number: [step] for number, step in enumerate(profile['atomic_ordering'], 1)}
    return {name: value for name, value in dict(profile, phases=steps).items() if name != 'atomic_ordering'}


async def ways_to_save(server, steps, sent=dict, stored=dict):
    """Save the profile in every way that stores one; gives the way and the status of the answer. sent and stored make the form
    of what is saved and of the file that is there before."""
    profile, legacy = sent(dict(profile_with(steps), adversary_id=PROFILE)), sent(dict(profile_with(steps), id=PROFILE))

    async def before(*old_steps):
        await server.data_svc.remove('adversaries', dict(adversary_id=PROFILE))
        if os.path.exists('data/adversaries/%s.yml' % PROFILE):
            os.remove('data/adversaries/%s.yml' % PROFILE)
        if old_steps:
            with open('data/adversaries/%s.yml' % PROFILE, 'w') as f:
                yaml.safe_dump(stored(dict(id=PROFILE, name='old', atomic_ordering=list(old_steps))), f, sort_keys=False)
            await server.load_files()

    for method, path, schema in routes(server.app):
        if schema and method != 'DELETE' and isinstance(schema, AdversarySchema):
            await before(*(() if method == 'POST' else ('known',)))
            yield (method, path), (await server.ask(method, path, profile))[0]
    for way, body in (('one', legacy), ('bulk', dict(bulk=[legacy]))):
        await before('known')
        yield ('legacy PUT', way), (await server.ask('PUT', '/api/rest', dict(body, index='adversaries')))[0]
    await before(*steps)
    shown = (await server.ask('POST', '/api/rest', dict(index='adversaries', adversary_id=PROFILE)))[1][0]['atomic_ordering']
    yield ('legacy PUT', 'as shown'), (await server.ask('PUT', '/api/rest', dict(
        profile_with(shown), index='adversaries', id=PROFILE)))[0]
    await before()
    with open('data/adversaries/%s.yml' % PROFILE, 'w') as f:
        yaml.safe_dump(legacy, f, sort_keys=False)
    await server.load_files()
    yield ('file', 'load'), 200
    await server.restart()
    yield ('state', 'restore'), 200


async def ways_to_start(server):
    """Start or plan an operation with the profile in every way there is; gives the way and the status of the answer."""
    operation = dict(id=PROFILE, name='test', state='paused', planner=dict(id='able'), source=dict(id='basic'), adversary=dict(adversary_id=PROFILE))
    schedule = dict(id=PROFILE, schedule='0 0 * * *', task=operation)
    bodies = dict(OperationSchema=operation, ScheduleSchema=schedule)
    for method, path, schema in routes(server.app):
        if schema and method != 'DELETE' and not isinstance(schema, AdversarySchema) and 'atomic_ordering' in {
                name for names in field_names(schema) for name in names}:
            yield (method, path), (await server.ask(method, path, bodies[type(schema).__name__]))[0]
    legacy = dict(name='legacy', adversary_id=PROFILE, planner='able', source='basic', group='nobody', state='finished')
    yield ('legacy PUT', 'operations'), (await server.ask('PUT', '/api/rest', dict(legacy, index='operations')))[0]
    yield ('legacy PUT', 'schedule'), (await server.ask('PUT', '/api/rest', dict(
        index='schedule', operation=legacy, schedule=dict(hour=1, minute=0))))[0]
    await server.restart()
    yield ('state', 'restore'), 200


class TestProfileStepsAreKept:
    """What a profile says comes out as it went in, whichever way it takes."""

    async def test_every_field_survives_every_way(self, server):
        steps = known_steps()
        assert len(list(field_names(StepSchema()))) >= 7
        # The legacy API has always read a dictionary with nothing but an id as that id.
        only_ids = ['known' if step == dict(ability_id='known') else step for step in steps]
        saved, places = {}, set()
        async for way, status in ways_to_save(server, steps):
            shown = await server.shown()
            places |= set(shown)
            expected = profile_with(only_ids if way in (('legacy PUT', 'one'), ('legacy PUT', 'bulk')) else steps)
            saved[way] = [status, *(place for place, profiles in shown.items() if any(profile != expected for profile in profiles))]
        assert saved == {way: [200] for way in saved}
        started = {}
        async for way, status in ways_to_start(server):
            shown = await server.shown()
            places |= set(shown)
            started[way] = [status, *(place for place, profiles in shown.items() if any(profile != profile_with(steps) for profile in profiles))]
        assert started == {way: [200] for way in started}
        assert len(saved) >= 8 and len(started) >= 6 and len(places) >= 16, (list(saved), list(started), sorted(places))

    async def test_a_field_that_this_version_does_not_know_is_kept_and_not_run(self, server):
        steps = steps_with_unknown_fields()
        async for way, status in ways_to_save(server, steps):
            shown = await server.shown()
            assert (way, status, [place for place, profiles in shown.items() if profiles != [profile_with(steps)]]) == (way, 200, [])
        async for way, status in ways_to_start(server):
            assert status == 400 or way == ('state', 'restore'), way
        assert server.data_svc.ram['operations'] == server.data_svc.ram['schedules'] == []

    @pytest.mark.parametrize('sent, stored', [(with_phases, dict), (dict, with_phases), (with_phases, with_phases)])
    async def test_steps_can_have_their_old_name(self, server, sent, stored):
        """PATCH does not know the old name yet: it leaves the steps as they were, and refuses new ones for a file with the old name."""
        steps, saved = known_steps()[:-1], {}  # the last one is a short form that the older API reads in another way
        async for way, status in ways_to_save(server, steps, sent, stored):
            shown = await server.shown()
            saved[way] = [status, *(place for place, profiles in shown.items() if profiles != [profile_with(steps)])]
        assert {way for way in saved if saved[way] != [200]} == {way for way in saved if way[0] == 'PATCH'}, saved
        assert len(saved) >= 8

    async def test_every_shipped_profile_comes_back_as_it_was_written(self, server):
        paths = sorted([*ROOT.glob('data/adversaries/*.yml'), *ROOT.glob('plugins/*/data/adversaries/**/*.yml')])
        assert len(paths) > 20, 'Check out the plugins first (git submodule update --init).'
        wrong = []
        for path in paths:
            for written in yaml.safe_load_all(path.read_text()):
                profile_id = written.get('id') or written['adversary_id']
                for ability_id in Adversary(atomic_ordering=written.get('atomic_ordering') or []).ability_ids:
                    await server.data_svc.store(Ability(ability_id=ability_id, name=ability_id))
                if written.get('objective'):
                    await server.data_svc.store(Objective(id=written['objective'], name=written['objective']))
                with open('data/adversaries/%s.yml' % profile_id, 'w') as f:
                    yaml.safe_dump(written, f)
                await server.load_files()
                url = '/api/v2/adversaries/%s' % profile_id
                for way in ('load', 'PUT', 'PATCH', 'legacy PUT'):
                    status, whole = await server.ask('GET', url)
                    if way == 'legacy PUT':
                        shown = (await server.ask('POST', '/api/rest', dict(index='adversaries', adversary_id=profile_id)))[1][0]
                        status, _ = await server.ask('PUT', '/api/rest', dict(shown, index='adversaries', id=profile_id, objective=whole['objective']))
                    elif way != 'load':
                        status, _ = await server.ask(way, url, whole)
                    after = (await server.ask('GET', url))[1]
                    wrong += [(path.name, way, status, name) for name in KEPT_FIELDS
                              if status != 200 or (written.get(name) and after[name] != written[name])]
                await server.data_svc.remove('adversaries', dict(adversary_id=profile_id))
                os.remove('data/adversaries/%s.yml' % profile_id)
        assert wrong == []
