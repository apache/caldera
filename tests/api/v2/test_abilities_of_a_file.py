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

"""Creates abilities from a file. The file is judged as the request is that creates the same ability by hand, and a file that is
refused changes nothing.

The fields of an ability come from its schema, so a new field is tested without a change here. The tables hold what the schema
cannot tell:

- WRONG_OR_NOT: a value of each kind. For each field some of them are right and the others are wrong.
- JUDGED_AS_LEFT_OUT: values of a file that are judged another way than in a request, and why.
"""

import copy
import glob
import json
import os
from http import HTTPStatus
from pathlib import Path

import marshmallow as ma
import pytest
import yaml
from aiohttp import FormData

from app.api.v2.managers.ability_api_manager import MAX_ABILITY_FILE_SIZE
from app.objects.c_ability import Ability, AbilitySchema
from app.service.data_svc import DataService
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld

Access = BaseWorld.Access
KEYS = {Access.RED: {'KEY': 'ADMIN123'}, Access.BLUE: {'KEY': 'BLUEADMIN123'}}
URL = '/api/v2/abilities'

AS_STORED = '''---
- id: from-a-file
  name: Who am I
  description: Find the user
  tactic: discovery
  technique:
    attack_id: T1033
    name: System Owner/User Discovery
  platforms:
    darwin,linux:
      sh:
        command: 'whoami > #{payload}'
        cleanup: rm -f found
        payloads: [found.sh]
        uploads:
        parsers:
          plugins.stockpile.app.parsers.basic:
          - source: host.user.name
    windows:
      psh:
        command: $env:username
        timeout: 90
  requirements:
  - plugins.stockpile.app.requirements.paw_provenance:
    - source: host.user.name
  repeatable: true
  note: made by hand
'''
AS_SHOWN = dict(ability_id='from-the-api', name='Who are they', description='Find the users', tactic='discovery', technique_id='T1033',
                technique_name='System Owner/User Discovery', executors=[dict(name='sh', platform='linux', command='who', timeout=5)])

WRONG_OR_NOT = ('text', '', 'false', '5', 5, 1.5, True, [], ['text'], [5], [[]], {}, {'a': 'b'}, {'a': 5}, [{}], [{'a': 'b'}])
JUDGED_AS_LEFT_OUT = {
    ('ability_id', 5): 'the server reads a number in a file as the text of the id',
    ('ability_id', 1.5): 'the same, and the id cannot have a dot',
    ('ability_id', True): 'the same',
}


def everything():
    """What is stored: the files, and the abilities in memory with their team. The server looks up the team of a file only if that
    file exists, so the entry of another one says nothing."""
    files = {path: Path(path).read_bytes() for path in glob.glob('data/**', recursive=True, include_hidden=True) if os.path.isfile(path)}
    teams = json.loads(files.pop('data/owner_store', '{}'))
    files['teams'] = {path: team for path, team in teams.items() if path in files}
    return files, {ability.ability_id: (ability.display, ability.access) for ability in BaseService.get_service('data_svc').ram['abilities']}


def ability(object_id, **other):
    return dict(copy.deepcopy(AS_SHOWN), ability_id=object_id, name=object_id, **other)


@pytest.fixture
def send(api_v2_client, tmp_path, monkeypatch):
    """Sends a file, or the abilities for one, from an empty folder for the data."""
    monkeypatch.chdir(tmp_path)
    BaseService.get_service('data_svc').ram['abilities'].clear()

    async def send_file(content, access=Access.RED):
        if not isinstance(content, (str, bytes)):
            content = yaml.safe_dump(content, sort_keys=False)
        form = FormData()
        form.add_field('file', content, filename='abilities.yml')
        return await api_v2_client.post(URL + '/upload', data=form, headers=KEYS[access] if access else {})
    return send_file


@pytest.fixture
def refused(send):
    """Sends a file that has to be refused -> the message. Nothing may have changed."""
    async def send_wrong_file(content, status=HTTPStatus.BAD_REQUEST, **kwargs):
        before = everything()
        answer = await send(content, **kwargs)
        text = await answer.text()
        assert answer.status == status, text
        assert everything() == before
        return json.loads(text)['error'] if status in (HTTPStatus.BAD_REQUEST, HTTPStatus.REQUEST_ENTITY_TOO_LARGE) else text
    return send_wrong_file


async def after_restart():
    """The abilities that a new start loads from the files."""
    data_svc = DataService()
    for path in glob.glob('data/abilities/**/*.yml', recursive=True):
        await data_svc.load_ability_file(path, Access.APP)
    return {ability.ability_id: ability.display for ability in data_svc.ram['abilities']}


class TestAbilitiesOfAFile:

    async def test_the_form_of_the_files_and_of_the_api(self, send):
        answer = await send(AS_STORED + yaml.safe_dump([AS_SHOWN]))
        assert answer.status == HTTPStatus.OK, await answer.text()
        stored, shown = await answer.json()
        assert (stored['ability_id'], stored['technique_id'], stored['repeatable']) == ('from-a-file', 'T1033', True)
        assert stored['additional_info'] == dict(note='made by hand')
        assert [(e['platform'], e['name'], e['command'], e['cleanup'], e['timeout']) for e in stored['executors']] == [
            ('darwin', 'sh', 'whoami > #{payload}', ['rm -f found'], 60), ('linux', 'sh', 'whoami > #{payload}', ['rm -f found'], 60),
            ('windows', 'psh', '$env:username', [], 90)]
        assert stored['executors'][0]['parsers'][0]['module'] == 'plugins.stockpile.app.parsers.basic'
        assert stored['requirements'] == [dict(module='plugins.stockpile.app.requirements.paw_provenance', relationship_match=[dict(source='host.user.name')])]
        assert (shown['ability_id'], shown['executors'][0]['command']) == ('from-the-api', 'who')
        assert sorted(glob.glob('data/abilities/**', recursive=True, include_hidden=True))[1:] == [
            'data/abilities/discovery', 'data/abilities/discovery/from-a-file.yml', 'data/abilities/discovery/from-the-api.yml']
        assert await after_restart() == {'from-a-file': stored, 'from-the-api': shown}

    @pytest.mark.parametrize('make_file', [
        lambda abilities: yaml.safe_dump(abilities),
        lambda abilities: yaml.safe_dump_all(abilities),
        lambda abilities: yaml.safe_dump_all([[each] for each in abilities] + [None]),
        lambda abilities: json.dumps(abilities),
    ], ids=['one list', 'documents', 'lists in documents', 'json'])
    async def test_several_abilities_keep_their_order(self, send, make_file):
        names = ['third', 'first', 'second']
        answer = await send(make_file([ability(name) for name in names]))
        assert answer.status == HTTPStatus.OK, await answer.text()
        assert [each['ability_id'] for each in await answer.json()] == names

    async def test_an_ability_without_an_id_gets_one(self, send):
        answer = await send({k: v for k, v in AS_SHOWN.items() if k != 'ability_id'})
        assert BaseWorld.is_uuid4((await answer.json())[0]['ability_id'])

    @pytest.mark.parametrize('access', KEYS)
    async def test_the_team_of_the_sender_gets_the_abilities(self, api_v2_client, send, access):
        assert (await send(AS_SHOWN, access=access)).status == HTTPStatus.OK
        for reader, key in KEYS.items():
            answer = await api_v2_client.get('%s/%s' % (URL, AS_SHOWN['ability_id']), headers=key)
            assert answer.status == (HTTPStatus.OK if reader == access else HTTPStatus.FORBIDDEN)
        assert json.loads(Path('data/owner_store').read_text()) == {'data/abilities/discovery/from-the-api.yml': access.name}

    async def test_nobody_sends_a_file_without_a_login(self, refused):
        await refused(AS_SHOWN, access=None, status=HTTPStatus.UNAUTHORIZED)

    @pytest.mark.parametrize('owner', KEYS)
    async def test_an_id_that_exists_is_refused(self, send, refused, owner):
        assert (await send([ability('old-1'), ability('old-2')], access=owner)).status == HTTPStatus.OK
        message = await refused([ability('new'), ability('old-2'), ability('old-1')])
        assert 'old-1, old-2' in message and 'new' not in message

    async def test_a_file_that_was_not_loaded_is_kept(self, refused):
        path = Path('data/abilities/discovery/damaged.yml')
        path.parent.mkdir(parents=True)
        path.write_text('[')
        assert 'damaged' in await refused([ability('new'), ability('damaged')])

    @pytest.mark.parametrize('tactic', ['discovery', 'impact'])
    async def test_an_id_that_is_twice_in_the_file_is_refused(self, refused, tactic):
        """Also if the two would get files in different folders."""
        assert 'same' in await refused([ability('same'), ability('other'), ability('same') | dict(tactic=tactic)])

    @pytest.mark.parametrize('wrong', [
        'text', ['text'], dict(name='no more'), ability('no/path'), ability('a') | dict(tactic='../..'), ability('a') | dict(executors=[]),
        ability('a', platforms={}), ability('a', technique=dict(attack_id='T1', name='two forms')), ability('a') | dict(name=None),
        ability('a') | dict(tactic=None),
    ], ids=str)
    async def test_a_wrong_ability_is_named_and_nothing_is_stored(self, refused, wrong):
        assert 'Ability 2 of the file' in await refused([ability('good-1'), wrong, ability('good-2')])

    @pytest.mark.parametrize('part', [
        dict(linux=None), dict(linux=['sh']), dict(linux=dict(sh='whoami')), dict(linux=dict(sh=dict(command=5))), dict(linux=dict(sh=dict(payloads='found.sh'))),
        dict(linux=dict(sh=dict(uploads=dict(a='b')))), dict(linux=dict(sh=dict(cleanup=['rm']))), dict(linux=dict(sh=dict(timeout='long'))),
        dict(linux=dict(sh=dict(parsers=['basic']))), ['linux'], None,
    ], ids=str)
    async def test_wrong_platforms_are_refused(self, refused, part):
        wrong = yaml.safe_load(AS_STORED)[0] | dict(platforms=part)
        assert 'Ability 2 of the file' in await refused([ability('good'), wrong])

    @pytest.mark.parametrize('content', [
        b'', b'---\n---\n', b'# only a remark', b'[]', b'- [', b'\xff\xfe\x00', b'a: \x1b', b'- !!python/tuple [a]', b'- !!python/name:os.getcwd', b'- name: 2026-13-45',
        b'- !!int ""', b'- !!bool text', b'- &a [*a]', b'- name: !!binary aGk=', b'- name: !!set {a, b}', b'- name: .nan',
        b'[' * 5000, b'- ' * 5000, b'\x89PNG\r\n\x1a\n', b'%PDF-1.7\n\xe2\xe3\xcf\xd3',
    ], ids=repr)
    async def test_what_is_no_file_of_abilities_is_refused(self, refused, content):
        assert await refused(content)

    @pytest.mark.parametrize('value', ['!!python/tuple [a]', '!!python/object/apply:os.listdir [.]', '!!python/object/new:list [[a]]'])
    async def test_yaml_cannot_make_other_objects(self, send, refused, value):
        """The file is good but for this value, which another reader of YAML turns into a list."""
        file = yaml.safe_dump([ability('tagged', buckets='value')])
        assert 'could not determine a constructor' in await refused(file.replace('buckets: value', 'buckets: ' + value))
        assert (await send(file.replace('buckets: value', 'buckets: [a]'))).status == HTTPStatus.OK

    async def test_a_part_that_is_used_again(self, send, refused):
        """YAML can give a part a name and use it again. That is accepted, but a small file does not become a large one."""
        again = '- id: again\n  name: again\n  tactic: discovery\n  platforms:\n    linux: &same\n      sh: {command: whoami}\n    darwin: *same\n'
        answer = await send(again)
        assert [e['platform'] for e in (await answer.json())[0]['executors']] == ['linux', 'darwin']
        for first, following, use in (('[text]', '[%s]', '*a%d'), ('[text]', '!!pairs [%s]', 'a: *a%d'), ('{a: b}', '{%s}', '? {0}: *a%d')):
            lines = ['- &a0 ' + first]
            for level in range(9):
                uses = ', '.join([(use % level).replace('{0}', 'k%d' % n) for n in range(9)])
                lines.append('- &a%d %s' % (level + 1, following % uses))
            await refused('\n'.join(lines), status=HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
        await refused('- &long %s\n' % ('x' * 5000) + '- *long\n' * (MAX_ABILITY_FILE_SIZE // 5000), status=HTTPStatus.REQUEST_ENTITY_TOO_LARGE)

    async def test_a_date_is_the_text_of_the_date(self, api_v2_client, send):
        """YAML has dates and a request has none, so an unquoted date is a text, wherever it is. The list of abilities still works."""
        answer = await send(yaml.safe_dump([ability('dated')]) + '  note: 2026-01-02\n  description: 2026-01-02\n  requirements:\n'
                            '  - module: a\n    relationship_match: [{source: 2026-01-02 03:04:05}]\n')
        assert answer.status == HTTPStatus.OK, await answer.text()
        listed, = await (await api_v2_client.get(URL, headers=KEYS[Access.RED])).json()
        assert (listed['description'], listed['additional_info']) == ('2026-01-02', dict(note='2026-01-02'))
        assert listed['requirements'] == [dict(module='a', relationship_match=[dict(source='2026-01-02 03:04:05')])]

    async def test_many_levels_are_refused(self, refused):
        file = yaml.safe_dump([ability('good'), ability('deep', note='levels')])
        for levels in (400, 5000):
            await refused(file.replace('note: levels', 'note: ' + '[' * levels + ']' * levels))

    async def test_the_limits(self, send, refused):
        largest = yaml.safe_dump([ability('large')])
        largest += '#' * (MAX_ABILITY_FILE_SIZE - len(largest))
        assert str(MAX_ABILITY_FILE_SIZE) in await refused(largest + '#', status=HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
        assert (await send(largest)).status == HTTPStatus.OK
        # The short form of a file gives each name of a list an executor of its own
        names = ','.join('name-%d' % number for number in range(100))
        wide = [ability('wide-%d' % number) for number in range(3)]
        for each in wide:
            each.pop('executors')
        wide[2]['platforms'] = {names: {names: dict(command='whoami')}}
        wide[0]['platforms'] = wide[1]['platforms'] = {'linux': {names: dict(command='x' * (MAX_ABILITY_FILE_SIZE // 150))}}
        for number in range(3):
            assert (await send(wide[number])).status == (HTTPStatus.OK if number < 2 else HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
        BaseService.get_service('data_svc').ram['abilities'].clear()
        for path in glob.glob('data/abilities/*/wide-*.yml'):
            os.remove(path)
        await refused(yaml.dump(wide[:2]), status=HTTPStatus.REQUEST_ENTITY_TOO_LARGE)

    async def test_a_request_without_a_file(self, api_v2_client, send):
        for kwargs, status in ((dict(data=dict(file='a text')), HTTPStatus.BAD_REQUEST), (dict(data=dict(other='a')), HTTPStatus.UNPROCESSABLE_ENTITY),
                               (dict(json=AS_SHOWN), HTTPStatus.UNPROCESSABLE_ENTITY), ({}, HTTPStatus.UNPROCESSABLE_ENTITY)):
            answer = await api_v2_client.post(URL + '/upload', headers=KEYS[Access.RED], **kwargs)
            assert answer.status == status, await answer.text()
        assert everything() == (dict(teams={}), {})

    @pytest.mark.parametrize('broken', ['app.api.v2.managers.ability_api_manager.os.replace', 'app.service.data_svc.Ability'])
    async def test_an_error_in_the_middle_takes_everything_back(self, refused, monkeypatch, broken):
        module, name = broken.rsplit('.', 1)
        calls, works = [], getattr(os, name) if name == 'replace' else Ability

        def fails_once(*args, **kwargs):
            calls.append(args)
            if len(calls) == 3:
                raise OSError('No space left on device')
            return works(*args, **kwargs)
        monkeypatch.setattr(broken, fails_once)
        await refused([ability(str(number)) for number in range(4)],
                      status=HTTPStatus.INTERNAL_SERVER_ERROR if name == 'replace' else HTTPStatus.BAD_REQUEST)
        assert len(calls) >= 3

    async def test_an_ability_with_the_name_of_the_route(self, api_v2_client, send):
        """The address for files does not hide an ability that has its last part as an id."""
        assert (await send(ability('upload'))).status == HTTPStatus.OK
        for method, body, status in (('GET', None, HTTPStatus.OK), ('PATCH', dict(name='new'), HTTPStatus.OK), ('DELETE', None, HTTPStatus.NO_CONTENT)):
            answer = await api_v2_client.request(method, URL + '/upload', json=body, headers=KEYS[Access.RED])
            assert answer.status == status, (method, await answer.text())


def fields_of(schema, path=()):
    """The path to each field of a schema, also to those of the objects in its lists."""
    for name, field in schema.load_fields.items():
        yield (*path, name)
        inner = getattr(field, 'inner', field)
        if isinstance(inner, ma.fields.Nested):
            yield from fields_of(inner.schema, (*path, name))


def example_of(field, name):
    """A valid value for a field, another one for each name."""
    if isinstance(field, ma.fields.Nested):
        return {key: example_of(each, key) for key, each in field.schema.load_fields.items()}
    if isinstance(field, ma.fields.List):
        return [example_of(field.inner, name)]
    if isinstance(field, ma.fields.Dict):
        return {'key-of-%s' % name: 'value-of-%s' % name}
    if isinstance(field, ma.fields.Boolean):
        return field.load_default is not True
    return 7 if isinstance(field, ma.fields.Integer) else 'value-of-%s' % name


def example():
    """An ability with a value for each field, except the team, which nobody can send."""
    return {name: example_of(field, name) for name, field in AbilitySchema().load_fields.items() if name != 'access'}


def with_value(path, value):
    changed = part = example()
    for name in path[:-1]:
        part = part[name][0] if isinstance(part[name], list) else part[name]
    part[path[-1]] = value
    return changed


FIELDS = [path for path in fields_of(AbilitySchema()) if path[0] != 'access']


class TestAFileIsJudgedLikeARequest:

    @staticmethod
    def shown(displayed):
        return {k: v for k, v in displayed.items() if k != 'ability_id'}

    @pytest.fixture
    def by_hand(self, api_v2_client, send):
        """Creates an ability with a request, takes it back -> the ability, or None if it was refused."""
        async def create(body):
            answer = await api_v2_client.post(URL, json=body, headers=KEYS[Access.RED])
            created = await answer.json() if answer.status == HTTPStatus.OK else None
            self.forget()
            return created
        return create

    @staticmethod
    def forget():
        BaseService.get_service('data_svc').ram['abilities'].clear()
        for path in glob.glob('data/abilities/**/*.yml', recursive=True):
            os.remove(path)

    async def test_every_field_of_an_ability_comes_back(self, send):
        """What the API shows of an ability can be sent as a file, and gives the same ability again. So does its own file."""
        assert len(FIELDS) >= 38
        sent = example()
        answer = await send(sent)
        assert answer.status == HTTPStatus.OK, await answer.text()
        first = (await answer.json())[0]
        assert self.shown({k: v for k, v in first.items() if k not in ('access', 'plugin')}) == self.shown({k: v for k, v in sent.items() if k != 'plugin'})
        for again in (json.dumps(first), Path(glob.glob('data/abilities/**/*.yml', recursive=True)[0]).read_text()):
            self.forget()
            answer = await send(again)
            assert answer.status == HTTPStatus.OK, await answer.text()
            assert (await answer.json())[0] == first

    async def test_a_word_for_yes_or_no_is_not_kept_as_a_text(self, send):
        """The answer of the server shows no difference, but every text that is not empty counts as a yes."""
        fields = [name for name, field in AbilitySchema().load_fields.items() if isinstance(field, ma.fields.Boolean)]
        assert len(fields) >= 3
        words = {word: meaning for meaning, all_words in ((True, ma.fields.Boolean.truthy), (False, ma.fields.Boolean.falsy))
                 for word in all_words if isinstance(word, str)}
        answer = await send([ability('word-%d' % number) | dict.fromkeys(fields, word) for number, word in enumerate(words)])
        assert answer.status == HTTPStatus.OK, await answer.text()
        stored = {each.ability_id: each for each in BaseService.get_service('data_svc').ram['abilities']}
        for number, meaning in enumerate(words.values()):
            assert [getattr(stored['word-%d' % number], name) for name in fields] == [meaning] * len(fields)

    @pytest.mark.parametrize('path', FIELDS, ids='.'.join)
    async def test_every_value_is_judged_the_same(self, send, by_hand, path):
        different = []
        for value in WRONG_OR_NOT:
            body = with_value(path, value)
            expected = await by_hand(body)
            before = everything()
            answer = await send([ability('good'), body])
            if answer.status == HTTPStatus.OK:
                result = (await answer.json())[1]
            else:
                assert answer.status == HTTPStatus.BAD_REQUEST, (value, await answer.text())
                assert everything() == before, value
                result = None
            self.forget()
            if (path[0], value) in [key for key in JUDGED_AS_LEFT_OUT if type(key[1]) is type(value)]:
                continue
            if (result and self.shown(result)) != (expected and self.shown(expected)):
                different.append((value, expected, result))
        assert different == []
