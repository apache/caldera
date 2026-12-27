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

"""For test_replaces_old_api.py: what a request answers and what it changes, written down so that the answers of two addresses can be
compared.

A server with the same objects and the same time gets one request. Everything is a flat table then: the path of a value, such as
'objects/agents/red/sleep_min', and the value. The id of an object stands in its path, so it does not matter where a list has it.
"""

import json
import re
import sys
from datetime import datetime, timedelta, timezone
from fnmatch import fnmatchcase
from itertools import chain
from pathlib import Path
from unittest import mock

import yaml

from app.data_encoders import base64_basic
from app.objects.c_ability import Ability
from app.objects.c_agent import Agent
from app.objects.c_obfuscator import Obfuscator
from app.objects.c_operation import Operation
from app.objects.c_planner import Planner
from app.objects.c_plugin import Plugin
from app.objects.c_source import Source
from app.objects.secondclass.c_executor import Executor
from app.objects.secondclass.c_fact import Fact
from app.service.app_svc import AppService
from app.service.file_svc import FILE_ENCRYPTION_FLAG, USER_PAYLOAD_ENCRYPTION_FLAG
from app.utility.base_world import BaseWorld
from tests.api.v2.changes_page import NAME, Server

ROUTES = Path(__file__).with_name('old_api_routes.json')
ANSWERS = Path(__file__).with_name('old_api_answers.json')
# The end of a page of the manual: a table with the new request for each older one. It has to name the older addresses.
MANUAL, TABLE = 'plugins/fieldmanual/sphinx-docs/The-REST-API.md', '\n## From the older API to this one\n'

GONE = '(gone)'
ORDER = '(order)'
NEW_ID = '<new id>'
UUID = re.compile('[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}')
IDS = ('id', 'paw', 'ability_id', 'adversary_id', 'planner_id', 'unique', 'name')  # what tells the objects of one list apart, the first that they have

OUTSIDE = 'outside'  # an agent that is in no operation
DIRECT = 'direct'  # a command that the agent red got without an operation
OUTPUT = 'uid=0(root)'
COLLECTED = ('red-red/red/of a contact with folders for operations.txt', 'red/of a contact without them.txt',
             f'{OUTSIDE}-{OUTSIDE}/other/of an agent that is in no operation.txt')


def read(path):
    return json.loads(path.read_text())


def without_table(name, text):
    """The text of a file without that table. The name starts at the folder of core."""
    return text.partition(TABLE)[0] if name == MANUAL else text


class Clock(datetime):
    """The time stands still until a test moves it, so that every run gives the same answers."""

    moment = None

    @classmethod
    def now(cls, tz=None):
        return cls.moment

    @classmethod
    def advance(cls, **time):
        cls.moment += timedelta(**time)

    @classmethod
    def start(cls, monkeypatch):
        cls.moment = cls(2026, 1, 1, 9, 0, tzinfo=timezone.utc)
        modules = [module for name, module in sys.modules.items() if name.startswith('app.') and getattr(module, 'datetime', None) is datetime]
        modules.append(sys.modules[Server.__module__])
        assert {Agent.__module__, BaseWorld.__module__} <= {module.__name__ for module in modules}
        for module in modules:
            monkeypatch.setattr(module, 'datetime', cls)


async def add_objects(server):
    """What the old API is used for and the server of the other tests does not have."""
    red, services = BaseWorld.Access.RED, server.services
    server.get('schedules', NAME).task.id = 'task'
    BaseWorld.set_config('agents', 'deployments', [NAME])  # an ability that is there, else v2 has nothing to show
    for operation in await server.data_svc.locate('operations'):
        for link in (*operation.chain, *operation.potential_links):  # each command has parts of its own, as on a running server
            link.executor = Executor(name='sh', platform='linux', command='id')
            link.ability = Ability(ability_id=NAME, name=NAME, tactic='discovery', technique_id='T0', technique_name=NAME, executors=[link.executor])
    planner = Planner(planner_id='the default', name='atomic', module='app.planners.atomic', params={}, description=NAME)
    own = Ability(ability_id='of the team', name='of the team', tactic='discovery', technique_id='T0', technique_name=NAME,
                  executors=[Executor(name='sh', platform='linux', command='hostname')])
    agent = Agent(paw=OUTSIDE, group=OUTSIDE, host=OUTSIDE, platform='linux', executors=['sh'])
    for_all = (planner, Obfuscator(name='base64', description='', module='app.obfuscators.base64_basic'), base64_basic.load(),
               Plugin(name=NAME, description=NAME), Source(id='the default', name='basic'))
    of_red = (own, agent, Source(id='red', name='red', facts=[Fact(trait=NAME, value='learned')]))
    for obj, access in [*((obj, BaseWorld.Access.APP) for obj in for_all), *((obj, red) for obj in of_red)]:
        obj.access = access
        await server.data_svc.store(obj)
    for kind in chain.from_iterable(read(ROUTES)['kinds_of_plugins'].values()):
        await server.data_svc.apply(kind)
        server.data_svc.ram[kind].append(Source(id=NAME, name=NAME))
    await server.data_svc.create_or_update_everything_adversary()
    direct = server.make_link(DIRECT, 'red')
    direct.access = red
    server.get('agents', 'red').links.append(direct)
    server.get('operations', 'red').chain[0].collect = None  # v2 lets nobody change the command after that
    for link in (direct, server.get('operations', 'red').chain[0]):
        link.output = True
        services['file_svc'].write_result_file(link.id, BaseWorld.encode_string(json.dumps(dict(stdout=OUTPUT, stderr='', exit_code='0'))))
    Path('data/facts/red.yml').write_text(yaml.safe_dump(dict(id='red', name='red', facts=[])))
    for name in COLLECTED:
        path = Path(BaseWorld.get_config('exfil_dir'), name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(OUTPUT)
    for team in ('red', 'blue'):
        services['contact_svc'].report['HTTP'].append(dict(paw=team, instructions=['id'], date=BaseWorld.get_current_timestamp()))
        services['contact_svc'].report_access[team].add(BaseWorld.Access[team.upper()])


def flatten(value, path=''):
    """A nested value -> {path: value without parts}."""
    if isinstance(value, list) and len(value) > 0:
        names = _names_of(value)
        parts = dict(zip(names or range(len(value)), value))
        order = {f'{path}/{ORDER}': list(names)} if names and len(names) > 1 else {}
    elif isinstance(value, dict) and value:
        parts, order = value, {}
    else:
        return {path: value}
    return {**order, **{p: v for name, part in parts.items() for p, v in flatten(part, f'{path}/{name}' if path else str(name)).items()}}


def _names_of(items):
    """The ids of the objects in a list, None if it holds something else."""
    if all(isinstance(item, dict) for item in items):
        name = next((name for name in IDS if all(item.get(name) for item in items)), None)
        found = [str(item[name]) for item in items] if name else []
        return found if len(found) == len(set(found)) == len(items) else None


class Recorder:
    """Sends one request to a server and tells what came of it."""

    def __init__(self, server, monkeypatch):
        self.server, self.saves = server, mock.AsyncMock()
        monkeypatch.setattr(AppService, 'save_state', self.saves)
        Clock.advance(minutes=1)  # what a request marks with the time is not what was there before

    async def ask(self, *requests, first=None):
        """Send one or more requests -> {path: value} of the status, the answer and everything that is not as it was before.
        What `first` changes, a request that comes before these, is not told."""
        if first:
            async with self.server.client.request(first.method, first.path, **first.content()) as response:
                assert response.ok, await response.text()
            self.saves.reset_mock()
        self.before = await self._look()
        self.known_ids = set(match.group() for match in UUID.finditer(json.dumps(self.before)))
        status, answers = [], []
        for request in requests:
            async with self.server.client.request(request.method, request.path, allow_redirects=False, **request.content()) as response:
                status.append(response.status)
                answers.append(await (response.json() if response.content_type == 'application/json' else response.text()))
        after = await self._look()
        changes = {path: after.get(path, GONE) for path in {**self.before, **after} if path not in after or after[path] != self.before.get(path, GONE)}
        result = {'status': max(status), **flatten(dict(answer=answers if len(requests) > 1 else answers[0])), **self._join_gone(changes, after)}
        return dict(sorted((self._neutral(path), self._neutral(value)) for path, value in result.items()))

    async def _look(self):
        """Everything that a request can change."""
        objects = {kind: {obj_id: shown for obj_id, shown in map(self._describe, stored)} for kind, stored in self.server.data_svc.ram.items()}
        for kind in ('facts', 'relationships'):
            found = await getattr(self.server.services['knowledge_svc'], 'get_' + kind)(criteria=dict())
            objects['known ' + kind] = {'%s %s' % (obj.unique, obj.access.name): obj.display for obj in found}
        files = {str(path): self._read(path) for path in sorted(Path('.').rglob('*')) if path.is_file()}
        return json.loads(json.dumps(flatten({
            'objects': objects, 'files': files, 'settings': BaseWorld._app_configuration,
            'work': dict(operations_started=Operation.run.call_count, state_saved=self.saves.called)}), default=str))

    @staticmethod
    def _describe(obj):
        """The id of a stored object, and what its schema and its simple attributes say."""
        attributes = {name: value for name, value in vars(obj).items() if isinstance(value, (str, int, float, type(None))) and name != '_changed_at'}
        shown = {**{name.lstrip('_'): value for name, value in attributes.items()}, **obj.display, 'access': obj.access.name}
        return str(next(getattr(obj, name) for name in IDS if hasattr(obj, name))), shown

    @staticmethod
    def _read(path):
        text = path.read_text(errors='replace')
        if text.startswith((FILE_ENCRYPTION_FLAG, USER_PAYLOAD_ENCRYPTION_FLAG.decode())):
            return text[:text.index('%', 1) + 1]  # what follows is another text each time
        return yaml.safe_load(text) if path.suffix == '.yml' else text

    @staticmethod
    def _join_gone(changes, after):
        """One line in the place of all lines of an object or file that is not there any more."""
        joined, places = {}, {'/'.join(path.split('/')[:n]) for path in after for n in range(1, path.count('/') + 2)}
        for path, value in changes.items():
            parts = path.split('/')
            joined[next(('/'.join(parts[:n]) for n in range(1, len(parts)) if value == GONE and '/'.join(parts[:n]) not in places), path)] = value
        return joined

    def _neutral(self, value):
        """Without what is another value in each run."""
        if isinstance(value, list):
            return [self._neutral(item) for item in value]
        if isinstance(value, str):
            return UUID.sub(lambda match: match.group() if match.group() in self.known_ids else NEW_ID, value).replace(str(Path.cwd()), '<folder>')
        return value


def compare(old, new, moved, different):
    """The differences between two results that nobody has explained, and the explanations that explain nothing.

    :param old: What the old API does, {path: value}
    :param new: What its replacement does
    :param moved: {path in the old answer: path in the new one}
    :param different: {pattern of paths of the new answer: why they differ}
    """
    unexplained, unused, old = {}, set(different), dict(old)
    for source, target in moved.items():
        found = {path: path.replace(source, target, 1) for path in old if path == source or path.startswith(source + '/')}
        if not found:
            unused.add(source)
        for path, place in found.items():
            value = old.pop(path)
            if value != GONE or place not in old:
                old[place] = value
    # What has other values below it now is not gone.
    old, new = ({path: value for path, value in result.items() if value != GONE or not any(other.startswith(path + '/') for other in result)} for result in (old, new))
    for path in sorted({**old, **new}):
        pair = old.get(path, '(not there)'), new.get(path, '(not there)')
        if pair[0] != pair[1]:
            reasons = {pattern for pattern in different if fnmatchcase(path, pattern) or fnmatchcase(path, pattern + '/*')}
            unused -= reasons
            if not reasons:
                unexplained[path] = pair
    return unexplained, unused
