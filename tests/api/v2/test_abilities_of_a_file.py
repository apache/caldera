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
- JUDGED_AS_LEFT_OUT: the kinds of values in a file that are judged another way than in a request, and why.
- IN_THE_SHORT_FORM: the parts of a command that look another way under `platforms`.
"""

import asyncio
import copy
import functools
import glob
import io
import json
import os
import sys
import threading
import tracemalloc
from asyncio.events import Handle
from contextlib import contextmanager
from http import HTTPStatus
from pathlib import Path
from unittest import mock

import marshmallow as ma
import pytest
import yaml
from aiohttp import FormData

from app.api.v2.managers.ability_api_manager import MAX_ABILITY_FILE_SIZE, AbilityApiManager
from app.objects.c_ability import Ability, AbilitySchema
from app.objects.c_plugin import Plugin
from app.objects.secondclass.c_executor import ExecutorSchema
from app.service.data_svc import DataService
from app.service.file_svc import FileSvc
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld
from app.utility.config_util import MAX_NAME_BYTES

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

WRONG_OR_NOT = ('text', '', 'false', '5', 5, 0, 1.5, True, False, [], ['text'], [5], [[]], {}, {'a': 'b'}, {'a': 5}, [{}], [{'a': 'b'}])
JUDGED_AS_LEFT_OUT = {
    ('ability_id', int): 'the server reads a number in a file as the text of the id',
    ('ability_id', bool): 'the same',
}
IN_THE_SHORT_FORM = {
    'cleanup': lambda commands: commands[0],
    'parsers': lambda parsers: {parsers[0]['module']: [config for parser in parsers for config in parser['parserconfigs']]},
}


def everything():
    """What is stored: the files, the abilities in memory with their team, and those in the profile with all abilities. The server
    looks up the team of a file only if that file exists, so the entry of another one says nothing."""
    files = {path: Path(path).read_bytes() for path in glob.glob('data/**', recursive=True, include_hidden=True) if os.path.isfile(path)}
    teams = json.loads(files.pop('data/owner_store', '{}'))
    files['teams'] = {path: team for path, team in teams.items() if path in files}
    ram = BaseService.get_service('data_svc').ram
    in_profiles = {ability_id for adversary in ram['adversaries'] for ability_id in adversary.ability_ids}
    return files, {ability.ability_id: (ability.display, ability.access) for ability in ram['abilities']}, in_profiles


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


class EndOfRound(Exception):
    pass


async def look_for_changed_files():
    """One round of the job that loads changed ability files again. It comes within a minute after every upload."""
    async def sleep(seconds, *args):
        if asyncio.current_task() is job and seconds:
            waits.append(seconds)
            if len(waits) > 1:
                raise EndOfRound
        await real_sleep(0 if asyncio.current_task() is job else seconds, *args)

    job, real_sleep, waits = asyncio.current_task(), asyncio.sleep, []
    with mock.patch('asyncio.sleep', sleep), pytest.raises(EndOfRound):
        await BaseService.get_service('app_svc').watch_ability_files()


async def after_restart():
    """The abilities that a new start loads from the files."""
    with mock.patch.dict(BaseService._services):  # the service of the server that runs stays there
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

    async def test_the_longest_names(self, send):
        long = ability('i' * (MAX_NAME_BYTES - len('.yml'))) | dict(tactic='t' * MAX_NAME_BYTES)
        answer = await send([long, ability('short')])
        assert answer.status == HTTPStatus.OK, await answer.text()
        assert set(await after_restart()) == {long['ability_id'], 'short'}
        assert Path('data/abilities', long['tactic'], long['ability_id'] + '.yml').is_file()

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

    @pytest.mark.parametrize('access', KEYS)
    async def test_what_is_loaded_again_stays_with_its_team(self, send, access):
        """Also what is not in memory, as after a start with a damaged file that somebody has repaired since, and a file with a new name."""
        assert (await send([ability('one'), ability('two')], access=access)).status == HTTPStatus.OK
        before = everything()
        del BaseService.get_service('data_svc').ram['abilities'][0]
        await look_for_changed_files()
        assert everything() == before
        os.rename('data/abilities/discovery/two.yml', 'data/abilities/discovery/new-name.yml')
        await look_for_changed_files()
        files, *in_memory = everything()
        assert in_memory == list(before[1:])
        assert files['teams'] == dict.fromkeys(('data/abilities/discovery/one.yml', 'data/abilities/discovery/new-name.yml'), access.name)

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
        assert 'more than once: same' in await refused([ability('same'), ability('other'), ability('same') | dict(tactic=tactic)])

    @pytest.mark.parametrize('wrong', [
        'text', ['text'], dict(name='no more'), ability('no/path'), ability('a') | dict(tactic='../..'), ability('a') | dict(executors=[]),
        ability('a', platforms={}), ability('a', technique=dict(attack_id='T1', name='two forms')), ability('a') | dict(name=None),
        ability('a') | dict(tactic=None), ability('a') | dict(tactic='a' * (MAX_NAME_BYTES + 1)), ability('a' * MAX_NAME_BYTES),
    ], ids=lambda wrong: '%.80s' % (wrong,))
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

    async def test_a_request_without_one_file(self, api_v2_client, send):
        two = FormData()
        for number in range(2):
            two.add_field('file', yaml.safe_dump(ability('file-%d' % number)), filename='%d.yml' % number)
        for kwargs, status in ((dict(data=dict(file='a text')), HTTPStatus.BAD_REQUEST), (dict(data=dict(other='a')), HTTPStatus.UNPROCESSABLE_ENTITY),
                               (dict(data=two), HTTPStatus.BAD_REQUEST),
                               (dict(json=AS_SHOWN), HTTPStatus.UNPROCESSABLE_ENTITY), ({}, HTTPStatus.UNPROCESSABLE_ENTITY)):
            answer = await api_v2_client.post(URL + '/upload', headers=KEYS[Access.RED], **kwargs)
            assert answer.status == status, await answer.text()
        assert everything() == (dict(teams={}), {}, set())

    async def test_values_that_are_taken_over_count(self, send, refused, monkeypatch):
        """With `<<` an object has the values of another one, too. A short file does not need much memory because of that."""
        answer = await send('- &first %s\n- {<<: *first, ability_id: second, name: second}\n' % json.dumps(AS_SHOWN))
        assert [each['ability_id'] for each in await answer.json()] == [AS_SHOWN['ability_id'], 'second']
        monkeypatch.setattr('app.api.v2.managers.ability_api_manager.MAX_ABILITY_FILE_SIZE', 2 ** 15)
        chain = '- &a0 {k0: 0}\n' + ''.join('- &a%d {<<: *a%d, k%d: 0}\n' % (number, number - 1, number) for number in range(1, 1100))
        assert len(chain) < 2 ** 15
        tracemalloc.start()
        try:
            await refused(chain, status=HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
            assert tracemalloc.get_traced_memory()[1] < 300 * len(chain)  # about what an ordinary file of this size needs, three times that of this one
        finally:
            tracemalloc.stop()

    async def test_a_code_that_names_a_payload(self, send, refused, monkeypatch):
        """Each command gets the text of the payload, so it counts each time. The folders are searched once for a file."""
        folder, searched, walk = Path('data/payloads'), [], os.walk
        folder.mkdir(parents=True)
        for name, size in (('long.txt', MAX_ABILITY_FILE_SIZE // 10), ('too-long.txt', MAX_ABILITY_FILE_SIZE + 1), ('short.txt', 1)):
            (folder / name).write_text('x' * size)
        answer = await send(short_form(code='long.txt'))
        assert [len(each['code']) for each in (await answer.json())[0]['executors']] == [MAX_ABILITY_FILE_SIZE // 10] * 4
        names = ','.join('name-%d' % number for number in range(10))
        await refused([ability('good'), short_form() | dict(platforms={'linux': {names: dict(code='long.txt')}})], status=HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
        with monkeypatch.context() as patch:
            patch.setattr(FileSvc, '_read', None)  # it is refused before it is read
            await refused(short_form(code='too-long.txt'), status=HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
        monkeypatch.setattr(os, 'walk', lambda *args, **kwargs: searched.append(args) or walk(*args, **kwargs))
        times = []
        for number, commands in enumerate((1, 50)):
            searched.clear()
            platforms = {'linux': {'sh-%d' % command: dict(code='short.txt' if command % 2 else 'text %d' % command) for command in range(commands + 1)}}
            assert (await send(short_form() | dict(ability_id=str(number), platforms=platforms))).status == HTTPStatus.OK
            times.append(len(searched))
        assert times[0] == times[1] > 0

    async def test_two_files_at_the_same_time(self, send, monkeypatch):
        """Both have one ability with the same id. One file is stored as a whole, and nothing of the other one."""
        async def make_together(*args):
            made = await make(*args)
            both_made.wait(timeout=60)
            return made
        make, both_made = AbilityApiManager._make_abilities, threading.Barrier(2)
        monkeypatch.setattr(AbilityApiManager, '_make_abilities', make_together)
        files = {Access.RED: [ability('red-%d' % n) for n in range(3)] + [ability('same')],
                 Access.BLUE: [ability('blue')] + [ability('same') | dict(tactic='impact')] + [ability('blue-%d' % n) for n in range(5)]}
        answers = dict(zip(files, await asyncio.gather(*(send(file, access=access) for access, file in files.items()))))
        assert sorted(answer.status for answer in answers.values()) == [HTTPStatus.OK, HTTPStatus.BAD_REQUEST]
        winner, = [access for access, answer in answers.items() if answer.status == HTTPStatus.OK]
        paths = {'data/abilities/%s/%s.yml' % (each['tactic'], each['ability_id']) for each in files[winner]}
        stored, abilities, _ = everything()
        assert stored.keys() == paths | {'teams'} and stored['teams'] == dict.fromkeys(paths, winner.name)
        assert {name: access for name, (_, access) in abilities.items()} == {each['ability_id']: winner for each in files[winner]}

    async def test_an_ability_that_is_created_meanwhile(self, api_v2_client, send, monkeypatch):
        """Another request creates one while a file is stored that has it, too. So the profile with all abilities is filled at that moment."""
        async def create_another(stored, path):
            if stored.ability_id == 'two':
                assert (await api_v2_client.post(URL, json=ability('three'), headers=KEYS[Access.RED])).status == HTTPStatus.OK
            return await store(stored, path)
        data_svc = BaseService.get_service('data_svc')
        store = data_svc.store_with_file
        monkeypatch.setattr(data_svc, 'store_with_file', create_another)
        answer = await send([ability('one'), ability('two'), ability('three')])
        assert answer.status == HTTPStatus.BAD_REQUEST and 'exist already: three' in await answer.text()
        files, abilities, in_profiles = everything()
        assert files.keys() == {'data/abilities/discovery/three.yml', 'teams'} and abilities.keys() == in_profiles == {'three'}

    async def test_what_is_not_stored_yet_is_not_loaded(self, send, monkeypatch):
        """The job that loads changed files looks into every folder, also into the hidden one of an upload."""
        async def look_first(*args):
            await look_for_changed_files()
            seen.append((len(glob.glob('data/abilities/.upload-*/*')), len(BaseService.get_service('data_svc').ram['abilities'])))
            return await store(*args)
        seen, store = [], AbilityApiManager._store_all_or_none
        monkeypatch.setattr(AbilityApiManager, '_store_all_or_none', look_first)
        assert (await send([ability('one'), ability('two')])).status == HTTPStatus.OK
        assert seen == [(2, 0)]

    async def test_a_server_that_stops_takes_everything_back(self, send, monkeypatch):
        """It cancels the requests that are not done."""
        async def stop(*args):
            asyncio.current_task().cancel()
            return await store(*args)
        assert (await send(ability('old'))).status == HTTPStatus.OK
        before, data_svc = everything(), BaseService.get_service('data_svc')
        store = data_svc.store_with_file
        monkeypatch.setattr(data_svc, 'store_with_file', stop)
        with pytest.raises(asyncio.CancelledError):
            await AbilityApiManager(data_svc, BaseService.get_service('file_svc')).create_abilities_of_file(
                io.BytesIO(yaml.safe_dump([ability('one'), ability('two')]).encode()), dict(access=(Access.RED,)))
        assert everything() == before

    @pytest.mark.parametrize('owner, name, call, status', [
        (os, 'replace', 3, HTTPStatus.INTERNAL_SERVER_ERROR), (DataService, '_create_ability', 3, HTTPStatus.BAD_REQUEST),
        (Ability, 'store', 4 + 3, HTTPStatus.BAD_REQUEST)], ids=['disk', 'loader', 'memory'])  # each file is read before the first is stored
    async def test_an_error_in_the_middle_takes_everything_back(self, refused, monkeypatch, owner, name, call, status):
        calls, works = [], getattr(owner, name)

        def fails_once(*args, **kwargs):
            calls.append(args)
            if len(calls) == call:
                raise OSError('No space left on device')
            return works(*args, **kwargs)
        monkeypatch.setattr(owner, name, fails_once)
        await refused([ability(str(number)) for number in range(4)], status=status)
        assert len(calls) >= call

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


def changed(value):
    """Another value of the same kind."""
    if isinstance(value, bool):
        return not value
    if isinstance(value, dict):
        return dict(value, more='more')
    if isinstance(value, list):
        return [*value, value[0] if isinstance(value[0], dict) else changed(value[0])]
    return value + type(value)(2)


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

    async def test_a_change_of_a_file_is_loaded_again(self, send):
        """The server that runs makes the same of each change as a new start."""
        assert (await send(example())).status == HTTPStatus.OK
        path, = map(Path, glob.glob('data/abilities/**/*.yml', recursive=True))
        text, in_memory, changes, needs_a_start = path.read_text(), BaseService.get_service('data_svc').ram['abilities'], 0, set()
        for *parents, name in FIELDS:
            data, = yaml.safe_load(text)
            part = functools.reduce(lambda part, parent: part[parent][0] if isinstance(part[parent], list) else part[parent], parents, data)
            if name in part:
                part[name] = changed(part[name])
                path.write_text(yaml.safe_dump([data]))
                await look_for_changed_files()
                changes += 1
                if {each.ability_id: each.display for each in in_memory} != await after_restart():
                    needs_a_start.add((*parents, name)[0])
                path.write_text(text)
                await look_for_changed_files()
        assert needs_a_start == set() and changes >= 37

    async def test_a_request_with_one_field_keeps_the_others(self, api_v2_client, send):
        shown, = await (await send(example())).json()
        names = [name for name in example() if name not in ('ability_id', 'plugin')]
        assert len(names) >= 13
        for name in names:
            answer = await api_v2_client.patch('/api/v2/abilities/' + shown['ability_id'], json={name: changed(example()[name])}, headers=KEYS[Access.RED])
            assert answer.status == HTTPStatus.OK, await answer.text()
            before, shown = shown, await answer.json()
            assert {key for key in before.keys() | shown.keys() if before.get(key) != shown.get(key)} <= {name}
            assert name == 'executors' or before[name] != shown[name]  # the second one for the same shell takes the place of the first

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
        different, left_out = [], set()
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
            if (result and self.shown(result)) != (expected and self.shown(expected)):
                if (path[0], type(value)) in JUDGED_AS_LEFT_OUT:
                    left_out.add((path[0], type(value)))
                else:
                    different.append((value, expected, result))
        assert different == []
        assert left_out == {key for key in JUDGED_AS_LEFT_OUT if key[0] == path[0]}  # each of them is still needed


@contextmanager
def longest_turn():
    """The work of the event loop until another request gets its turn: the most calls of functions at a stretch. A time would depend on
    how busy the computer is."""
    def count(frame, event, _):
        if event in ('call', 'c_call'):
            turn['now'] = 0 if frame.f_code is Handle._run.__code__ and event == 'call' else turn['now'] + 1
            turn['calls'] = max(turn.values())

    turn = dict(now=0, calls=0)
    sys.setprofile(count)  # only this thread, which has the event loop
    try:
        yield turn
    finally:
        sys.setprofile(None)


def large_values(field, name, size, payload):
    """Values for a field that need up to `size` bytes in a file and more elsewhere."""
    if isinstance(field, ma.fields.String):
        return [payload, '\n ' * (size // 3), 'ä' * (size // 2), 'a: ' * (size // 3)]
    if isinstance(field, ma.fields.Dict):
        return [{'k%d' % number: '' for number in range(size // 12)}]
    if isinstance(field, ma.fields.List):
        part = '' if isinstance(field.inner, ma.fields.String) else example_of(field.inner, name)
        return [[part] * (size // len(json.dumps([part, '']))), *([value] for value in large_values(field.inner, name, size, payload))]
    return []


def field_at(path):
    schema = AbilitySchema()
    for name in path:
        field = schema.load_fields[name]
        inner = getattr(field, 'inner', field)
        schema = getattr(inner, 'schema', None)
    return field


def short_form(**executor):
    changed = ability('short')
    changed.pop('executors')
    return changed | dict(platforms={'linux,darwin': {'sh,bash': executor}})


def large_files(size, payload):
    """name -> abilities. Both forms of a file have a large value in each field that can have one."""
    for path in FIELDS:
        for number, value in enumerate(large_values(field_at(path), path[-1], size, payload)):
            yield '%s %d' % ('.'.join(path), number), [with_value(path, value)]
    for name, field in ExecutorSchema().load_fields.items():
        for number, value in enumerate(large_values(field, name, size, payload)):
            if name not in ('name', 'platform'):  # the keys of the short form, see below
                yield 'short form, %s %d' % (name, number), [short_form(**{name: IN_THE_SHORT_FORM.get(name, lambda same: same)(value)})]


def many_parts(count):
    yield 'abilities', [ability(str(number)) for number in range(count)]
    yield 'commands', [short_form() | dict(platforms={'linux': {str(number): {} for number in range(count)}})]
    yield 'names', [short_form() | dict(platforms={'linux': {','.join(map(str, range(count))): {}}})]
    yield 'codes', [short_form() | dict(platforms={'linux': {str(number): dict(code='code %d' % number) for number in range(count)}})]


class TestLargeFiles:

    async def test_none_goes_beyond_the_limit_or_keeps_others_waiting(self, send, monkeypatch):
        """What is stored never needs more bytes than the limit, and one turn of the event loop has about as much work as for a small file,
        also when the server loads the changed files again."""
        limit, payload = 2 ** 13, 'large.txt'
        Path('data/payloads').mkdir(parents=True)
        Path('data/payloads', payload).write_text('x' * (limit // 3))
        files = [(limit, *each) for each in large_files(limit - 2000, payload)] + [(size, *each) for size in (limit, 4 * limit, 16 * limit) for each in many_parts(80)]
        with longest_turn() as small:
            assert (await send(ability('small'))).status == HTTPStatus.OK
            await look_for_changed_files()
        answers, problems = {}, []
        for limit, name, abilities in files:
            monkeypatch.setattr('app.api.v2.managers.ability_api_manager.MAX_ABILITY_FILE_SIZE', limit)
            TestAFileIsJudgedLikeARequest.forget()
            file = json.dumps(abilities, ensure_ascii=False).encode()
            with longest_turn() as large:
                answer = await send(file)
                await look_for_changed_files()
            stored = sum(os.path.getsize(path) for path in glob.glob('data/abilities/**', recursive=True, include_hidden=True) if os.path.isfile(path))
            answers.setdefault(answer.status, []).append(name)
            if stored > limit or large['calls'] > 2 * small['calls']:
                problems.append((name, answer.status, len(file), stored, large['calls']))
        assert problems == []
        assert {name.split()[0] for name in answers.pop(HTTPStatus.BAD_REQUEST)} == {'ability_id', 'tactic'}  # names of files and folders
        assert answers.keys() == {HTTPStatus.OK, HTTPStatus.REQUEST_ENTITY_TOO_LARGE}, answers
        assert {name for name, _ in many_parts(1)} <= set(answers[HTTPStatus.OK])  # at one of the sizes, so that they are stored, too
        assert len(answers[HTTPStatus.OK]) >= 70 and len(answers[HTTPStatus.REQUEST_ENTITY_TOO_LARGE]) >= 70, answers


class TestTheShortFormIsReadAsAtTheStart:

    PLACES = {'data/payloads/of-a-user.txt': b'text', 'plugins/demo/payloads/of-a-plugin.txt': b' text\n', 'plugins/demo/data/payloads/deeper/in-data.txt': b'text',
              'plugins/off/payloads/turned-off.txt': b'text', 'plugins/demo/no-payload.txt': b'text', 'data/payloads/no-text.bin': b'\xff\xfe', 'data/payloads/empty.txt': b''}

    @pytest.fixture
    def names(self, send):
        """The payloads, and names that no file has."""
        data_svc = BaseService.get_service('data_svc')
        data_svc.ram['plugins'][:] = [Plugin(name='demo', enabled=True), Plugin(name='off', enabled=False)]
        for path, content in (*self.PLACES.items(), ('data/payloads/' + FileSvc.add_xored_extension('hidden.txt'), b'\x11\x00')):
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            Path(path).write_bytes(content)
        yield [Path(path).name for path in self.PLACES] + ['hidden.txt', ' of-a-user.txt ', 'no file', ' ', '']
        data_svc.ram['plugins'].clear()

    @staticmethod
    async def both(send, file):
        """The abilities that a start of the server makes of a file, and those of an upload; None if it does not take the file."""
        abilities, results = BaseService.get_service('data_svc').ram['abilities'], []
        path = Path('data/abilities/discovery/sent.yml')
        path.parent.mkdir(parents=True, exist_ok=True)
        file['id'] = file.pop('ability_id')
        path.write_text(yaml.safe_dump([file]))
        await BaseService.get_service('data_svc').load_ability_file(str(path), Access.RED)
        results.append([each.display for each in abilities] or None)
        TestAFileIsJudgedLikeARequest.forget()
        answer = await send(file)
        assert answer.status in (HTTPStatus.OK, HTTPStatus.BAD_REQUEST), await answer.text()
        results.append(await answer.json() if answer.status == HTTPStatus.OK else None)
        TestAFileIsJudgedLikeARequest.forget()
        return results

    async def test_a_value_can_be_the_name_of_a_payload(self, send, names):
        fields = {name: example_of(field, name) for name, field in ExecutorSchema().load_fields.items() if name not in ('name', 'platform')}
        texts = [name for name, value in fields.items() if value in ('value-of-%s' % name, ['value-of-%s' % name])]
        assert len(texts) >= 7
        different, refused = [], []
        for name in names:
            for field in texts:
                value = [name] if isinstance(fields[field], list) and field not in IN_THE_SHORT_FORM else name
                at_the_start, sent = await self.both(send, short_form(**{field: value}))
                if sent is None:
                    refused.append((field, name))
                if sent != at_the_start:
                    different.append((field, name, at_the_start, sent))
        assert different == []
        assert refused == [('code', 'no-payload.txt'), ('code', 'no-text.bin')]

    async def test_a_request_keeps_the_name_of_a_payload(self, api_v2_client, names):
        """Only `code` in the short form can name a payload. A request has the form that the API shows, and there each text stays as
        it is sent, also `code`: a page sends back the text of the code that it got."""
        schema = ExecutorSchema()
        texts = {name: [] if isinstance(field, ma.fields.List) else '' for name, field in schema.load_fields.items()
                 if isinstance(getattr(field, 'inner', field), ma.fields.String) and name not in ('name', 'platform')}
        assert len(texts) >= 7 and 'code' in texts
        different, tried = [], 0
        for number, name in enumerate(names):
            executor = dict(name='sh', platform='linux', **{field: [name] if empty == [] else name for field, empty in texts.items()})
            url = '%s/%d' % (URL, number)
            body = dict(AS_SHOWN, name=str(number), executors=[executor])
            for method, address, sent in (('POST', URL, dict(body, ability_id=str(number))), ('PUT', url, body), ('PATCH', url, dict(executors=[executor])),
                                          ('PUT', url + '-new', dict(body, name=url))):
                answer = await api_v2_client.request(method, address, json=sent, headers=KEYS[Access.RED])
                assert answer.status == HTTPStatus.OK, await answer.text()
                shown = await answer.json()
                for each in shown, (await after_restart())[shown['ability_id']]:
                    different += [(method, field, name, each['executors'][0][field]) for field in texts if each['executors'][0][field] != executor[field]]
                tried += 1
        assert different == [] and tried == 4 * len(names)

    @pytest.mark.parametrize('object_id', [0, 5, True, False, '0', 'text'])
    async def test_an_id_that_is_no_text(self, send, object_id):
        at_the_start, sent = await self.both(send, ability(object_id) | dict(name='a'))
        assert sent == at_the_start and sent[0]['ability_id'] == str(object_id)
