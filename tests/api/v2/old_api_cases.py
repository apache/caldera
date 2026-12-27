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

"""For test_replaces_old_api.py: for each thing that the old API did, the request that did it and the one of /api/v2 that does it now.

CASES holds what needs a person who knows both. The cases for the lists come from the recorded kinds of objects and the routes of the app.
"""

import base64
import re
from dataclasses import dataclass, field
from unittest import mock

import aiohttp

from app.api.v2 import make_app
from app.obfuscators.base64_basic import Obfuscation
from app.objects.secondclass.c_link import Link
from app.service.auth_svc import HEADER_API_KEY
from app.service.data_svc import EVERYTHING_ADVERSARY_ID
from app.utility.base_world import BaseWorld
from tests.api.v2.changes_page import KEYS, NAME
from tests.api.v2.old_api import COLLECTED, DIRECT, NEW_ID, OUTSIDE, ROUTES, read


@dataclass(frozen=True)
class Request:
    method: str
    path: str
    body: dict = None
    team: str | None = 'red'
    file: tuple = None  # its name and content, sent as a form does
    headers: dict = field(default_factory=dict)

    def content(self):
        """What the client needs besides the method and the path."""
        sent = dict(headers={**({HEADER_API_KEY: KEYS[self.team]} if self.team else {}), **self.headers})
        if self.file:
            form = aiohttp.FormData()
            form.add_field('file', self.file[1], filename=self.file[0])
            return dict(sent, data=form)
        return sent if self.body is None else dict(sent, json=self.body)


@dataclass(frozen=True)
class Case:
    """One thing that the old API did.

    :param old: The request that did it
    :param new: What does it now, more than one request if one can do only a part of it
    :param first: What a server gets before either of them
    :param moved: {path of a value in the old result: its path in the new one}
    :param different: {pattern of paths in the new result: why they are not as before}. See old_api.compare()
    :param ends: Why no request of /api/v2 itself does it
    :param gone: The old API of release 5.3.0 could do it, the one of today cannot
    """

    old: Request
    new: tuple = ()
    moved: dict = field(default_factory=dict)
    different: dict = field(default_factory=dict)
    ends: str = ''
    gone: bool = False
    first: Request | None = None


def old(method, index, **fields):
    return Request(method, '/api/rest', dict(index=index, **fields))


def v2(method, path, body=None):
    return Request(method, '/api/v2' + path, body)


def one(name):
    """The old API answers with a list, also for one object."""
    return {'answer/' + name: 'answer'}


def ability_file(name, old_folder, folder):
    """Where the parts of the file of an ability went, and what differs in them."""
    before, after = ('files/data/abilities/%s/%s.yml/%s/' % (place, name, name) for place in (old_folder, folder))
    moved = {before + part: after + in_v2 for part, in_v2 in (
        ('platforms/linux/sh', 'executors/sh'), ('technique/attack_id', 'technique_id'), ('technique/name', 'technique_name'))}
    return moved, {after + 'executors/sh/' + part: FILE_FORM for part in ('cleanup', 'name', 'platform')}


def own_facts(place):
    return {'%s/source/%s' % (place, part): 'an operation of v2 has copies of the facts of its source, which say that they are imported'
            for part in ('facts/*/created', 'facts/*/origin_type', 'relationships/*/created', 'relationships/*/origin_type', 'relationships/*/target/source')}


WHAT_IT_DID = {'answer': 'v2 shows the object, the old API says nothing'}
REFUSED = {'status': 'v2 says that it cannot be done', 'answer': 'the reason of v2 in place of a result'}
DELETED = {'status': 'v2 has the status for "done, nothing to show"', 'answer': 'the old API had a text for it'}
FILE_FORM = 'v2 writes the names of its own fields into the file, a start reads both forms'

ALL_ABILITIES = {'objects/adversaries/%s/atomic_ordering' % EVERYTHING_ADVERSARY_ID: 'v2 brings the profile that has all abilities up to date'}
DEFAULTS = {'%s/%s' % (place, name): 'without a value it is on in v2 and off in the old API' for place in ('answer', 'objects/operations/' + NEW_ID)
            for name in ('auto_close', 'use_learning_parsers')}
EMPTY = {name: 'v2 leaves settings of the ability empty that the request does not name' for name in ('delete_payload', 'plugin', 'repeatable', 'singleton')}
FILLED_IN = 'v2 writes its own text when the request has none'
CHANGED_PARTS = {'plaintext_command': 'v2 also changes the text that a page shows as the command',
                 **{'%s/command' % place: 'v2 also changes the command where the link shows its executor' for place in ('executor', 'ability/executors/sh')}}
CHANGED_COMMAND = {**WHAT_IT_DID, **{'objects/operations/red/chain/red/' + part: reason for part, reason in CHANGED_PARTS.items()}}
CHANGED_ABILITY = {**CHANGED_COMMAND, 'objects/operations/red/chain/red/ability/description': FILLED_IN,
                   **{'objects/operations/red/chain/red/ability/' + name: reason for name, reason in EMPTY.items()}}
ADDED = (  # what is in another place and what differs when a possible step is added
    {'objects/operations/red/chain/potential-red': 'objects/operations/red/chain/' + NEW_ID},
    {'answer': 'v2 shows the whole command, the old API only its id',
     **{'objects/operations/red/chain/' + place: 'v2 gives the command an id of its own' for place in ('(order)', NEW_ID + '/id', NEW_ID + '/unique')},
     'objects/operations/red/chain/%s/ability/description' % NEW_ID: FILLED_IN,
     'objects/operations/red/chain/%s/ability/executors' % NEW_ID: 'v2 also has the command where the ability shows its executors'})

FACTS, GOALS = [dict(trait='a.b', value='1')], [dict(target='a.b', value='1', count=2, operator='>=')]
RULES = [dict(action='DENY', trait='a.b', match='x')]
STEP = dict(command='whoami', timeout=30, payloads=['a.txt'])
STEP_IN_V2 = dict(STEP, name='sh', platform='linux', cleanup=['true'])
ABILITY = dict(name='new', description='of a test', tactic='discovery', privilege='Elevated', repeatable=True, singleton=True, delete_payload=False)
OLD_ABILITY = dict(ABILITY, technique=dict(attack_id='T1', name='technique'), platforms=dict(linux=dict(sh=dict(STEP, cleanup='true'))))
V2_ABILITY = dict(ABILITY, technique_id='T1', technique_name='technique', executors=[STEP_IN_V2])
RUN = dict(name='new', group='red', jitter='3/9', state='paused', autonomous=0, obfuscator='base64', auto_close=0, visibility=60, use_learning_parsers=0)
OLD_RUN = dict(RUN, adversary_id=NAME, planner=NAME, source=NAME)
V2_RUN = dict(RUN, adversary=dict(adversary_id=NAME), planner=dict(id=NAME), source=dict(id=NAME))
TIMES = dict(sleep_min=5, sleep_max=6, watchdog=7)
AGENT = dict(TIMES, group='new', trusted=False, pending_contact='tcp')
HAND = dict(name='sh', platform='linux', command='whoami')
IN_BASE64 = BaseWorld.encode_string('whoami')
POSSIBLE = dict(paw='red', ability=dict(ability_id=NAME, name=NAME, tactic='discovery', technique_id='T0', technique_name=NAME))
NEW_FILE, CHANGED_FILE = ability_file('new', 'discovery', 'discovery'), ability_file(NAME, 'discovery', 'collection')

CASES = {
    'delete an agent': Case(old('DELETE', 'agents', paw='red'), (v2('DELETE', '/agents/red'),), different=DELETED),
    'delete an operation': Case(old('DELETE', 'operations', id='red'), (v2('DELETE', '/operations/red'),), different=DELETED),
    'delete an ability': Case(old('DELETE', 'abilities', ability_id=NAME), (v2('DELETE', '/abilities/' + NAME),), different={**DELETED, **ALL_ABILITIES}),
    'delete an adversary': Case(old('DELETE', 'adversaries', adversary_id=NAME), (v2('DELETE', '/adversaries/' + NAME),), different=DELETED),
    'delete something that is not there': Case(
        old('DELETE', 'agents', paw='nobody'), (v2('DELETE', '/agents/nobody'),),
        different={**REFUSED, 'work/state_saved': 'v2 saves nothing when nothing has changed'}),

    'save a new ability': Case(
        old('PUT', 'abilities', id='new', **OLD_ABILITY), (v2('POST', '/abilities', dict(V2_ABILITY, ability_id='new')),),
        {**one('new'), **NEW_FILE[0]},
        {**NEW_FILE[1], **ALL_ABILITIES, 'objects/adversaries/%s/has_repeatable_abilities' % EVERYTHING_ADVERSARY_ID: 'the same, the new ability is one'}),
    'change an ability': Case(
        old('PUT', 'abilities', id=NAME, **dict(OLD_ABILITY, tactic='collection')), (v2('PATCH', '/abilities/' + NAME, dict(V2_ABILITY, tactic='collection')),),
        {**one(NAME), **CHANGED_FILE[0], 'files/data/abilities/discovery': 'files/data/abilities/collection'},
        {**CHANGED_FILE[1], 'files/data/abilities/discovery': 'v2 moves the file to the folder of the new tactic, the old API leaves it where it was',
         **{'files/data/abilities/collection/%s.yml/%s/%s' % (NAME, NAME, part): 'v2 also writes what is empty'
            for part in ('access', 'additional_info', 'buckets', 'id', 'plugin', 'requirements')}}),
    'save a new adversary': Case(
        old('PUT', 'adversaries', id='new', name='new', description='of a test', atomic_ordering=[dict(id=NAME)], objective=NAME, tags=['tag']),
        (v2('POST', '/adversaries', dict(adversary_id='new', name='new', description='of a test', atomic_ordering=[NAME], objective=NAME, tags=['tag'])),),
        {**one('new'), 'files/data/adversaries/new.yml/id': 'files/data/adversaries/new.yml/adversary_id'}),
    'change an adversary': Case(
        old('PUT', 'adversaries', id=NAME, name='new', description='of a test', atomic_ordering=[dict(id=NAME), dict(id=NAME)]),
        (v2('PATCH', '/adversaries/' + NAME, dict(name='new', description='of a test', atomic_ordering=[NAME, NAME])),), one(NAME),
        {'files/data/adversaries/example.yml/id': FILE_FORM}),
    'save several adversaries': Case(
        old('PUT', 'adversaries', bulk=[dict(id=name, name=name, description='of a test', atomic_ordering=[]) for name in ('one', 'two')]),
        tuple(v2('POST', '/adversaries', dict(adversary_id=name, name=name, description='of a test', atomic_ordering=[])) for name in ('one', 'two')),
        {'files/data/adversaries/%s.yml/id' % name: 'files/data/adversaries/%s.yml/adversary_id' % name for name in ('one', 'two')},
        {'files/data/adversaries/*.yml/objective': 'the old API writes the default objective into the file, v2 leaves it to the start'}),
    'save a new fact source': Case(old('PUT', 'sources', id='new', name='new', facts=FACTS, rules=RULES),
                                   (v2('POST', '/sources', dict(id='new', name='new', facts=FACTS, rules=RULES)),), one('new')),
    'change a fact source': Case(old('PUT', 'sources', id=NAME, name='new', facts=FACTS, rules=RULES),
                                 (v2('PUT', '/sources/' + NAME, dict(name='new', facts=FACTS, rules=RULES)),), one(NAME)),
    'save a new objective': Case(old('PUT', 'objectives', id='new', name='new', description='of a test', goals=GOALS),
                                 (v2('POST', '/objectives', dict(id='new', name='new', description='of a test', goals=GOALS)),), one('new')),
    'change an objective': Case(
        old('PUT', 'objectives', id=NAME, name='new', description='of a test', goals=GOALS),
        (v2('PATCH', '/objectives/' + NAME, dict(name='new', description='of a test', goals=GOALS)),), one(NAME),
        {'files/data/objectives/%s.yml/%s' % (NAME, part): 'v2 leaves in the file what the request does not name, the old API takes it out'
         for part in ('limits', 'percentage', 'run_every_step')}),
    'change a planner': Case(old('PUT', 'planners', name=NAME, stopping_conditions=FACTS), (v2('PATCH', '/planners/' + NAME, dict(stopping_conditions=FACTS)),),
                             different={**WHAT_IT_DID, 'work/state_saved': 'v2 also saves the state'}),

    'change an agent': Case(old('PUT', 'agents', paw='red', **AGENT), (v2('PATCH', '/agents/red', AGENT),)),
    'change the settings of agents': Case(
        old('PUT', 'agents', untrusted=80, implant_name='new', bootstrap_abilities=NAME, deadman_abilities='example,of the team', **TIMES),
        (v2('PATCH', '/config/agents', dict(TIMES, untrusted_timer=80, implant_name='new', bootstrap_abilities=[NAME], deadman_abilities=[NAME, 'of the team'])),)),
    'change a setting of the server': Case(
        old('POST', 'configuration', prop='ability_refresh', value='30'), (v2('PATCH', '/config/main', dict(prop='ability_refresh', value='30')),),
        different={'answer': 'v2 shows fewer settings', 'settings/main/ability_refresh': 'v2 makes a number of it'}, gone=True),

    'start an operation': Case(
        old('PUT', 'operations', **OLD_RUN), (v2('POST', '/operations', V2_RUN),), one(NEW_ID),
        {**own_facts('answer'), **own_facts('objects/operations/' + NEW_ID)}),
    'start an operation with nothing but a name': Case(
        old('PUT', 'operations', name='new'), (v2('POST', '/operations', dict(name='new')),), one(NEW_ID), DEFAULTS),
    'start an operation with an unknown planner': Case(
        old('PUT', 'operations', name='new', planner='nobody'),
        (v2('POST', '/operations', dict(name='new', planner=dict(id='nobody'))),), different={'answer': REFUSED['answer']}),
    'start an operation with an unknown fact source': Case(
        old('PUT', 'operations', name='new', source='nobody'),
        (v2('POST', '/operations', dict(name='new', source=dict(id='nobody'))),), different={'answer': REFUSED['answer']}),
    'start an operation with an unknown adversary': Case(
        old('PUT', 'operations', name='new', group='nobody', adversary_id='nobody'),
        (v2('POST', '/operations', dict(name='new', group='nobody', adversary=dict(adversary_id='nobody'))),),
        different={**REFUSED, 'objects/operations/' + NEW_ID: 'the old API starts an operation with an empty profile', 'work': 'v2 starts nothing'}),
    'start an operation every day': Case(
        old('PUT', 'schedule', operation=OLD_RUN, schedule=dict(hour=4, minute=5)), (v2('POST', '/schedules', dict(schedule='5 4 * * *', task=V2_RUN)),),
        different={**WHAT_IT_DID, **own_facts('objects/schedules/%s/task' % NEW_ID),
                   'objects/schedules/%s/task/host_group' % NEW_ID: 'the old API shows the agents of now, but each start looks for the agents of its time'}),
    'pause an operation': Case(old('POST', 'operation', op_id='red', state='paused'), (v2('PATCH', '/operations/red', dict(state='paused')),), different=WHAT_IT_DID),
    'finish an operation': Case(
        old('POST', 'operation', op_id='red', state='finished'), (v2('PATCH', '/operations/red', dict(state='finished')),),
        different={**WHAT_IT_DID, 'objects/operations/red/finish': 'the task that runs the operation writes the time when it has ended the work, and none runs here'}),
    'let an operation ask before each step': Case(
        old('POST', 'operation', op_id='red', autonomous=1), (v2('PATCH', '/operations/red', dict(autonomous=0)),), different=WHAT_IT_DID),
    'change how an operation hides its commands': Case(
        old('POST', 'operation', op_id='red', obfuscator='base64'), (v2('PATCH', '/operations/red', dict(obfuscator='base64')),), different=WHAT_IT_DID),

    'report of an operation': Case(old('POST', 'operation_report', op_id='red'), (v2('POST', '/operations/red/report'),)),
    'report of an operation with the output': Case(
        old('POST', 'operation_report', op_id='red', agent_output=True), (v2('POST', '/operations/red/report', dict(enable_agent_output=True)),)),
    'event logs of an operation': Case(
        old('POST', 'operation_report', op_id='red', format='event-logs', agent_output=True),
        (v2('POST', '/operations/red/event-logs', dict(enable_agent_output=True)),)),

    'possible steps': Case(old('POST', 'link', op_id='red'), (v2('GET', '/operations/red/potential-links'),), {'answer/links': 'answer'}),
    'possible steps of one agent': Case(old('POST', 'link', op_id='red', paw='red'), (v2('GET', '/operations/red/potential-links/red'),), {'answer/links': 'answer'}),
    'possible steps of an agent outside of the operation': Case(
        old('POST', 'link', op_id='red', paw=OUTSIDE), (v2('GET', '/operations/red/potential-links/' + OUTSIDE),), different=REFUSED),
    'add a possible step': Case(
        old('PUT', 'link', id='potential-red', status=-3, command=IN_BASE64, plaintext_command=IN_BASE64, executor=HAND, host='red', **POSSIBLE),
        (v2('POST', '/operations/red/potential-links', dict(POSSIBLE, executor=HAND)),), *ADDED),
    'add a possible step to an operation that hides its commands': Case(
        old('PUT', 'link', id='potential-red', status=-3, command=BaseWorld.encode_string(Obfuscation.sh(Link(command=IN_BASE64))),
            plaintext_command=IN_BASE64, executor=HAND, host='red', **POSSIBLE),
        (v2('POST', '/operations/red/potential-links', dict(POSSIBLE, executor=HAND)),), *ADDED,
        first=v2('PATCH', '/operations/red', dict(obfuscator='base64'))),
    'add a command by hand': Case(
        old('PUT', 'manual_command', operation='red', agent='red', executor='sh', command='whoami'),
        (v2('POST', '/operations/red/potential-links', dict(paw='red', executor=HAND)),),
        different={'answer': 'v2 shows the whole command, the old API only its id',
                   'objects/operations/red/chain/%s/plaintext_command' % NEW_ID: 'v2 also has the text that a page shows as the command',
                   **{'objects/operations/red/chain/%s/ability/%s' % (NEW_ID, name): reason for name, reason in EMPTY.items()}}),
    'add a command by hand for an agent outside of the operation': Case(
        old('PUT', 'manual_command', operation='red', agent=OUTSIDE, executor='sh', command='whoami'),
        (v2('POST', '/operations/red/potential-links', dict(paw=OUTSIDE, executor=HAND)),),
        different={**REFUSED, 'objects/operations/red': 'v2 adds nothing', 'work/state_saved': 'v2 saves nothing when nothing has changed'}),

    'change a command of an operation': Case(
        old('PUT', 'chain', link_id='red', status=-1, command=IN_BASE64),
        (v2('PATCH', '/operations/red/links/red', dict(status=-1, command='whoami', ability=POSSIBLE['ability'])),), different=CHANGED_ABILITY),
    'change a command of an operation without naming its ability': Case(
        old('PUT', 'chain', link_id='red', status=-1, command=IN_BASE64), (v2('PATCH', '/operations/red/links/red', dict(status=-1, command='whoami')),),
        different=CHANGED_COMMAND),
    'change a command of an operation with base64 as in the old API': Case(
        old('PUT', 'chain', link_id='red', status=-1, command=IN_BASE64),
        (v2('PATCH', '/operations/red/links/red', dict(status=-1, command=IN_BASE64, ability=POSSIBLE['ability'])),),
        different={**CHANGED_ABILITY, 'objects/operations/red/chain/red/command': 'v2 takes the command as plain text, so the agent would get the base64'}),
    'discard a command of an operation': Case(
        old('PUT', 'chain', link_id='red', status=-2), (v2('PATCH', '/operations/red/links/red', dict(status=-2)),), different=WHAT_IT_DID),
    'result of a command of an operation': Case(
        old('POST', 'result', link_id='red'), (v2('GET', '/operations/red/links/red/result'),), {'answer/output': 'answer/result'}),
    'give an agent a command': Case(
        old('POST', 'task', paw='red', ability_id=NAME, obfuscator='base64', facts=FACTS),
        (v2('POST', '/agents/red/links', dict(ability_id=NAME, obfuscator='base64', facts=FACTS)),)),
    'change a command of an agent': Case(
        old('PUT', 'chain', link_id=DIRECT, status=-1, command=IN_BASE64), (v2('PATCH', '/agents/red/links/' + DIRECT, dict(status=-1, command='whoami')),),
        different={**WHAT_IT_DID, **{'%s/links/%s/%s' % (place, DIRECT, part): reason for place in ('objects/agents/red', 'objects/operations/red/host_group/red')
                                     for part, reason in CHANGED_PARTS.items()}}),
    'discard a command of an agent': Case(
        old('PUT', 'chain', link_id=DIRECT, status=-2), (v2('PATCH', '/agents/red/links/' + DIRECT, dict(status=-2)),), different=WHAT_IT_DID),
    'result of a command of an agent': Case(
        old('POST', 'result', link_id=DIRECT), (v2('GET', '/agents/red/links/%s/result' % DIRECT),), {'answer/output': 'answer/result'}),

    'calls of the agents of a contact': Case(old('POST', 'contact', contact='HTTP'), (v2('GET', '/contacts/HTTP'),), {'answer/contacts': 'answer'}),
    'calls of a contact that nobody used': Case(old('POST', 'contact', contact='nobody'), (v2('GET', '/contacts/nobody'),), different=REFUSED),
    'commands that start an agent': Case(
        old('POST', 'agent_configuration'), (v2('GET', '/deploy_commands'),),
        {'answer/abilities/0': 'answer/abilities/' + NAME},
        {'answer/abilities/1': 'v2 has only the abilities that the setting `deployments` names, the old API has all',
         'answer/abilities/%s/name' % NAME: 'v2 also says the name of the ability'}),
    'commands of one ability': Case(
        old('POST', 'agent_configuration', ability_id=NAME), (v2('GET', '/deploy_commands/' + NAME),),
        {'answer/abilities/0': 'answer/abilities/' + NAME}, {'answer/abilities/%s/name' % NAME: 'v2 also says the name of the ability'}),

    'collected files': Case(
        old('POST', 'exfil_files'), (v2('GET', '/exfil_files'),),
        {'answer/exfil/red': 'answer/red'}),  # the old API takes the folder of all collected files for an agent
    'collected files of an operation': Case(
        old('POST', 'exfil_files', operation_id='red'), (v2('GET', '/exfil_files?operation_id=red'),),
        different={'answer/' + COLLECTED[1]: 'the old API leaves out a file of an agent of the operation that its contact puts into no folder of an operation'}),
    **{'a collected file %s' % name.partition('/')[2]: Case(
        Request('GET', '/file/download_exfil?file=' + base64.b64encode(('exfil/' + name).encode()).decode()), (v2('GET', '/exfil_files/' + name),))
        for name in COLLECTED},
    'upload a payload': Case(
        Request('POST', '/file/upload', file=('new.txt', b'content'), headers=dict(Directory='payloads')),
        (Request('POST', '/api/v2/payloads', file=('new.txt', b'content')),), different={
            'answer': 'v2 says under which name it is kept', 'files/data/payloads/new.txt': 'each API hides the content in the file in its own way, an agent gets the same'}),
    'a caller without a login': Case(
        Request('GET', '/api/agents', team=None), (Request('GET', '/api/v2/agents', team=None),),
        different={'status': 'the old API sends the caller to the login page, v2 says 401', 'answer': 'v2 says it as JSON'}),
    'a list, asked for as if it were a change': Case(old('PUT', 'data_encoders'), ends='whoever sent this wanted a list, and each list has a case of its own'),
    'a list with a condition': Case(
        old('POST', 'abilities', technique_name=NAME), ends='a list of v2 takes no condition on a field: ask for the whole list and choose from it'),
}


def _list_cases():
    """A case for the list of each kind of object and for one object of it. The old API took any field of an object as a condition."""
    recorded, names = read(ROUTES), dict(agents='red', operations='red', obfuscators='base64')
    unsorted = ('adversaries', 'objectives', 'obfuscators', 'planners', 'sources')  # the objects of the test are not in the order of their names
    ids = {found[1]: found[2] for route in make_app(mock.MagicMock()).router.routes()
           if route.method == 'GET' and (found := re.fullmatch(r'/(\w+)/{(\w+)[^/]*}', route.resource.canonical))}
    for kind in recorded['kinds']:
        name = names.get(kind, NAME)
        if kind not in ids:
            yield 'all %s' % kind, Case(old('POST', kind), ends='nobody was found who asks for it')
            continue
        inside = {'atomic_ordering': 'the old API shows whole abilities, v2 their ids', 'objective': 'the old API shows the whole objective, v2 its id'} \
            if kind == 'adversaries' else {}
        yield 'all %s' % kind, Case(old('POST', kind), (v2('GET', '/' + kind),), different={
            **{'answer/*/' + part: reason for part, reason in inside.items()},
            **({'answer/(order)': 'v2 sorts a list by name, the old API does not sort it'} if kind in unsorted else {})})
        yield 'one of the %s' % kind, Case(old('POST', kind, **{ids[kind]: name}), (v2('GET', '/%s/%s' % (kind, name)),), one(name), {
            'answer/' + part: reason for part, reason in inside.items()})
    for plugin, kinds in recorded['kinds_of_plugins'].items():
        for kind in kinds:
            yield 'all %s' % kind, Case(old('POST', kind), ends='it goes with the plugin %s to an address of that plugin' % plugin)


CASES.update(_list_cases())
