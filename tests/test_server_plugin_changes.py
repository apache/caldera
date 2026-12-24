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

"""What a user chooses for a plugin while the server runs is what the next start does, however the server ends.

server.py runs here from its first line until it has stopped again, in a new folder. After a change it is stopped, or killed
right after the answer, and started again. It then has to be the same as a new server with that choice in its settings file.
The addresses that change a plugin come from the running server, the `live` lines from the plugin class, the ways to name a
settings file from the parser of server.py, and the kinds of objects from the store.

What users made or changed stays through all of that, also when it names something of the plugin.
"""

import asyncio
import contextlib
import copy
import itertools
import logging
import re
import runpy
import shutil
import signal
import sys
import tarfile
from functools import partial
from pathlib import Path
from unittest import mock

import aiohttp
import pytest
import yaml
from aiohttp import web
from argon2 import PasswordHasher
from cryptography.fernet import Fernet

import server
from app.objects.c_adversary import DEFAULT_OBJECTIVE_ID
from app.objects.c_agent import Agent
from app.objects.c_operation import Operation
from app.objects.c_plugin import Plugin
from app.objects.secondclass.c_link import Link
from app.service.app_svc import AppService
from app.service.data_svc import DataService, EVERYTHING_ADVERSARY_ID
from app.service.event_svc import EventService
from app.service.file_svc import FileSvc
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld
from app.utility.config_util import HASHED_OPTIONS

ROOT = Path(server.__file__).resolve().parent
ABILITY = 'a0000000-0000-4000-8000-000000000001'
KEY = dict(KEY='ADMIN123')  # the red one of conf/default.yml
LIVE_LINES = [line for size in range(len(Plugin.LIVE_ACTIONS) + 1) for line in itertools.combinations(Plugin.LIVE_ACTIONS, size)]
ALL_LIVE = Plugin.LIVE_ACTIONS
HOOK = '''
from aiohttp import web

from app.objects.c_obfuscator import Obfuscator
from app.planners.atomic import LogicalPlanner  # noqa: F401

description = 'A test plugin'
address = '/plugin/demo/gui'
live = %r


async def page(request):
    return web.Response(text='demo')


async def enable(services):
    services.get('app_svc').application.router.add_route('GET', '/plugin/demo/gui', page)
    await services.get('data_svc').store(Obfuscator(name='demo', description='', module='plugins.demo.hook'))
'''
FILES = {
    'app/data_encoders/demo.py': "from app.objects.c_data_encoder import DataEncoder\n\n\nclass Demo(DataEncoder):\n"
                                 "    encode = decode = lambda self, data, **_: data\n\n\ndef load():\n    return Demo('demo', '')\n",
    'data/abilities/discovery/%s.yml' % ABILITY: '- {id: %s, name: demo, description: x, tactic: discovery, technique: {attack_id: T1033, name: x}, '
                                                 'platforms: {linux: {sh: {command: whoami}}}}\n' % ABILITY,
    'data/adversaries/demo.yml': '{id: demo, name: demo, description: x, atomic_ordering: [%s]}' % ABILITY,
    'data/objectives/demo.yml': '{id: demo, name: demo, description: x, goals: []}',
    'data/planners/another-name.yml': '{id: demo, name: demo, description: x, module: plugins.demo.hook}',  # a file need not be named after the id
    'data/sources/demo.yml': '{id: demo, name: demo, facts: [{trait: a.b, value: c}], '
                             'relationships: [{source: {trait: a.b, value: c}, edge: has, target: {trait: x.y, value: z}}]}',
    'data/payloads/demo.yml': '''
id: demo
name: Demo Payloads
standard_payloads:
  demo.txt: {description: x, id: b0000000-0000-4000-8000-000000000001}
special_payloads:
  demo.go: {description: x, id: b0000000-0000-4000-8000-000000000002, service: file_svc, function: find_file_path}
extensions:
  .demo: plugins.demo.hook.page
''',
    'data/payloads/empty.yml': 'id: empty\nname: No Payloads\nstandard_payloads:\nspecial_payloads:\nextensions:\n',
}
FROM_FILES = {'abilities': 'ability_id', 'adversaries': 'adversary_id', 'objectives': 'id', 'planners': 'planner_id', 'sources': 'id'}
MADE_BY_USERS = {'agents', 'operations', 'schedules'}  # kinds of objects that no file of a plugin holds


def _starts():
    """Each way to name the settings file -> that file."""
    found = {(): 'conf/local.yml'}
    for action in server._get_parser()._actions:
        if action.dest == 'environment':
            found[(action.option_strings[-1], 'other')] = 'conf/other.yml'
        elif '-E default' in (action.help or ''):
            found[(action.option_strings[-1],)] = 'conf/default.yml'
    return found


class Installation:
    """A folder with the server and the plugin `demo` in it, which becomes the current one."""

    def __init__(self, folder, monkeypatch, live=ALL_LIVE, chosen=False, options=()):
        self.folder, self.monkeypatch, self.options, self.path = folder, monkeypatch, options, _starts()[options]
        for name in ('conf', 'static', *('data/' + kind for kind in FROM_FILES)):
            (folder / name).mkdir(parents=True)
        for name in ('default', 'agents', 'payloads'):
            shutil.copy(ROOT / 'conf' / (name + '.yml'), folder / 'conf')
        config = yaml.safe_load((folder / 'conf' / 'default.yml').read_text())
        config.update(host='127.0.0.1', port=0, exfil_dir='exfil', reports_dir='reports', requirements={}, plugins=['demo'] if chosen else [])
        (folder / self.path).write_text(yaml.safe_dump(config))
        for path, text in {'hook.py': HOOK % (live,), **FILES}.items():
            file = folder / 'plugins' / 'demo' / path
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(text)

    @staticmethod
    def _look():
        """What the server holds and serves."""
        app_svc, ram = BaseService.get_service('app_svc'), BaseService.get_service('data_svc').ram
        return dict(
            plugin=[(plugin.enabled, plugin.state, plugin.enabled_next_start) for plugin in ram['plugins'] if plugin.name == 'demo'],
            objects={kind: sorted('%s %s' % (type(obj).__name__, obj.display.get('name')) for obj in objects)
                     for kind, objects in ram.items() if kind != 'plugins'},
            pages=sorted(route.resource.canonical for route in app_svc.plugin_routes),
            payloads={section: sorted(entries or ()) for section, entries in BaseWorld.get_config(name='payloads').items()},
            special_payloads=sorted(BaseService.get_service('file_svc').special_payloads),
        )

    def set_choice(self, chosen):
        """Write the choice into the settings file by hand."""
        config = yaml.safe_load((self.folder / self.path).read_text())
        (self.folder / self.path).write_text(yaml.safe_dump(dict(config, plugins=['demo'] if chosen else [])))

    def run(self, use=None, killed=False):
        """Starts the server, calls `use` with a client session and stops it. A server that is killed saves nothing more. Returns
        what `use` returns, or without it what the server had when it was ready."""
        addresses, start, tasks, files = [], web.TCPSite.start, [], self.folder.parent / 'files'

        async def note_objects():
            self.at_contacts = {kind: list(objects) for kind, objects in BaseService.get_service('data_svc').ram.items()}

        async def note_address(site):
            await start(site)
            addresses.append(site._server.sockets[0].getsockname())

        async def work():
            try:
                for task in asyncio.all_tasks():
                    if task.get_coro().__qualname__ == '%s.%s' % (DataService.__name__, DataService._load.__name__):
                        await task  # the files are read beside the start
                found = self._look()
                if use:
                    async with aiohttp.ClientSession('http://%s:%s' % addresses[0], headers=KEY) as session:
                        found = await use(session)
                if killed:
                    shutil.copytree(self.folder, files)
                return found
            finally:
                asyncio.get_event_loop().call_soon(stop)

        def stop():
            raise KeyboardInterrupt

        def when_ready():
            tasks.append(asyncio.get_event_loop().create_task(work()))

        BaseService._services.clear()
        BaseWorld.clear_config()
        for name in [name for name in sys.modules if name.split('.')[0] == 'plugins']:
            del sys.modules[name]
        with self.monkeypatch.context() as patch:
            patch.chdir(self.folder)
            patch.setattr(sys, 'argv', ['server.py', *self.options])
            patch.setattr(sys, 'path', [str(self.folder), *sys.path])
            patch.setattr('app.ascii_banner.print_rich_banner', when_ready)
            patch.setattr(web.TCPSite, 'start', note_address)
            patch.setattr(AppService, 'register_contacts', mock.AsyncMock(side_effect=note_objects))
            patch.setattr(EventService, 'fire_event', mock.AsyncMock())
            for target, name in ((signal, 'signal'), (logging, 'captureWarnings'), (logging.Logger, 'setLevel')):
                patch.setattr(target, name, mock.Mock())  # they would outlast the test
            with contextlib.suppress(KeyboardInterrupt):
                runpy.run_path(str(ROOT / 'server.py'), run_name='__main__')
        assert tasks, 'the server was not ready'
        found = tasks[0].result()
        if killed:
            shutil.rmtree(self.folder)
            files.rename(self.folder)
        return found


@pytest.fixture(scope='module')
def install(tmp_path_factory):
    """Makes an Installation in a new folder. Everything that its server changes in this process is put back."""
    key, policy, modules = Fernet(Fernet.generate_key()), asyncio.get_event_loop_policy(), dict(sys.modules)
    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setattr('app.utility.config_util.PasswordHasher', partial(PasswordHasher, time_cost=1, memory_cost=8, parallelism=1))
        monkeypatch.setattr(FileSvc, '_get_encryptor', lambda self: key)  # each takes a second
        monkeypatch.setattr(BaseService, '_services', {})
        monkeypatch.setattr(BaseWorld, '_app_configuration', {})
        asyncio.set_event_loop_policy(type(policy)())
        try:
            yield lambda **kwargs: Installation(tmp_path_factory.mktemp('server') / 'caldera', monkeypatch, **kwargs)
        finally:
            asyncio.set_event_loop_policy(policy)
            for name in [name for name in sys.modules if name.split('.')[0] == 'plugins']:
                del sys.modules[name]
            sys.modules.update({name: module for name, module in modules.items() if name.split('.')[0] == 'plugins'})


@pytest.fixture(scope='module')
def new_server(install):
    """What a new server has that finds the plugin turned on or off in its settings file."""
    return {chosen: install(chosen=chosen).run() for chosen in (False, True)}


def _changes():
    """Every request that changes a plugin, as the running server has it: [(method, path, body, the choice it makes)]."""
    routes = {(route.method, route.resource.canonical) for route in BaseService.get_service('app_svc').application.router.routes()
              if re.search('/plugins(/|$)', route.resource.canonical) and route.method not in ('GET', 'HEAD', 'OPTIONS')}
    found = [(method, path.replace('{name}', 'demo'), body, choice) for method, path in sorted(routes)
             for body, choice in ([({}, None)] if path.endswith('/reload') else [(dict(enabled=choice), choice) for choice in (False, True)])]
    assert len(found) >= 3, found
    return found


def test_the_subjects_are_found(new_server):
    assert len(_starts()) >= 3 and len(LIVE_LINES) >= 8
    off, on = new_server[False], new_server[True]
    assert (off['plugin'], on['plugin']) == ([(False, 'off', False)], [(True, 'on', True)])
    kinds = {kind for kind in on['objects'] if on['objects'][kind] != off['objects'][kind]}
    assert kinds == set(on['objects']) - MADE_BY_USERS, 'Give the plugin of this test an object of each kind.'
    assert off['pages'] == [] != on['pages'] and off['special_payloads'] != on['special_payloads']
    assert len(on['payloads']) >= 3
    assert [section for section in on['payloads'] if on['payloads'][section] == off['payloads'][section]] == []


async def _make_change(session, number, was):
    """Sends the request with this number. Returns the request, the choice that the next start has to find, and how many
    requests there are."""
    requests = _changes()
    method, path, body, choice = requests[number]
    async with session.request(method, path, json=body) as answer:
        content = await answer.json()
        request = method, path, str(body), answer.status
    if answer.status != 200:
        return request, was, len(requests)
    expected = was if choice is None else choice
    assert (content['saved'], content['enabled_next_start']) == (True, expected)
    assert bool(content['reasons']) == (content['state'] == 'needs_restart'), content
    return request, expected, len(requests)


@pytest.mark.parametrize('killed', [False, True], ids=['stopped', 'killed'])
@pytest.mark.parametrize('chosen', [False, True], ids=['was-off', 'was-on'])
@pytest.mark.parametrize('live, options', [*((line, ()) for line in LIVE_LINES), *((ALL_LIVE, options) for options in _starts() if options)],
                         ids=lambda value: ' '.join(value) or 'none')
def test_the_next_start_does_what_was_chosen(install, new_server, live, options, chosen, killed):
    number, tried, wrong = 0, 1, {}
    while number < tried:
        installation = install(live=live, chosen=chosen, options=options)
        request, expected, tried = installation.run(partial(_make_change, number=number, was=chosen), killed)
        seen = installation.run()
        different = {part: (seen[part], new_server[expected][part]) for part in seen if seen[part] != new_server[expected][part]}
        if different:
            wrong[request] = different
        number += 1
    assert wrong == {}


def test_every_service_of_core_is_known_as_one(install):
    """A plugin that replaces a service of core cannot be turned off. The service for plugins has to know all of them."""
    found, unknown = [], []

    async def replace(session):
        services, plugin_svc = BaseService.get_services(), BaseService.get_service('plugin_svc')
        plugin, = BaseService.get_service('data_svc').ram['plugins']
        its_own = type('Service', (), dict(__module__='plugins.demo.hook'))()
        for name, service in list(services.items()):
            if type(service).__module__.startswith('app.'):
                found.append(name)
                services[name] = its_own
                try:
                    if not plugin_svc._replaced_core_services(plugin):
                        unknown.append(name)
                finally:
                    services[name] = service
    install(chosen=True).run(replace)
    assert len(found) >= 11, found
    assert unknown == []


MINE = 'Mine'  # what users have, by name
LEFT_OUT = ('-P', '.')  # a start with other plugins only


def _of_users():
    """What users have in the store: {(kind, id): every field of it, and its team}. An operation, also that of a schedule, takes its
    facts from its own copy of the fact source only when no other is stored, so here are those that it takes. The state of an operation goes
    on by itself, and a fact source that is read again from its file has new relationships: they show when they were made and where they are
    in memory."""
    ram = BaseService.get_service('data_svc').ram
    found = {(kind, obj.display.get('id', obj.unique)): dict(obj.clean(obj.schema.dump(obj)), team=obj.access.name) for kind, objects in ram.items()
             for obj in objects if kind in MADE_BY_USERS or str(obj.display.get('name', '')).startswith(MINE)}
    for display in found.values():
        display.pop('state', None)
        own = display.get('task', display)
        if isinstance(own.get('source'), dict):
            stored = [source.schema.dump(source) for source in ram['sources'] if source.id == own['source']['id']]
            own['source'] = [(fact['trait'], fact['value'], fact['score']) for fact in (stored or [own['source']])[0]['facts']]
        for relationship in display.get('relationships', ()):
            del relationship['unique'], relationship['source']['created'], relationship['target']['created']
    return found


def _different(before, after):
    """{place: (before, after)} for each value that is not the same."""
    if isinstance(before, list) and isinstance(after, list) and len(before) == len(after):
        before, after = dict(enumerate(before)), dict(enumerate(after))
    if isinstance(before, dict) and isinstance(after, dict):
        return {(key, *place): values for key in {**before, **after}
                for place, values in _different(before.get(key), after.get(key)).items()}
    return {} if before == after else {(): (before, after)}


def _without_users(look):
    """What the server holds apart from that."""
    objects = {kind: [text for text in texts if kind not in MADE_BY_USERS and ' %s ' % MINE not in text] for kind, texts in look['objects'].items()}
    return dict(look, objects=objects, special_payloads=[name for name in look['special_payloads'] if MINE not in name],
                payloads={section: [name for name in names if MINE not in name] for section, names in look['payloads'].items()})


def _add_payloads(installation):
    """A user has a payload, and in each section of the payload settings an entry like the one of the plugin. Returns the settings."""
    path, demo = installation.folder / 'conf/payloads.yml', yaml.safe_load(FILES['data/payloads/demo.yml'])
    settings = {section: {name + MINE: value for name, value in demo[section].items()} for section in yaml.safe_load(path.read_text())}
    path.write_text(yaml.safe_dump(settings))
    (installation.folder / 'data/payloads').mkdir()
    (installation.folder / 'data/payloads/demo.txt').write_text(MINE)
    return settings


def _copy(installation):
    """A user has a file with the same id as each object of the plugin, and has changed the name."""
    for kind in FROM_FILES:
        for file in (installation.folder / 'plugins/demo/data' / kind).rglob('*.yml'):
            content = yaml.safe_load(file.read_text())
            for entry in content if isinstance(content, list) else [content]:
                entry['name'] = '%s of %s' % (MINE, kind)
            path = installation.folder / file.relative_to(installation.folder / 'plugins/demo')
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(yaml.safe_dump(content))


async def _use_the_plugin(session):
    """A user makes one object of each kind, each with everything of the plugin that it can name."""
    steps = [ABILITY, dict(ability_id=ABILITY, metadata=dict(step_id='one', executor_facts=dict(linux=[dict(trait='a.b', value='x')])))]
    task = dict(adversary=dict(adversary_id='demo'), planner=dict(id='demo'), source=dict(id='demo'), auto_close=False)
    for path, body in [
        ('abilities', dict(description='x', tactic='discovery', technique_id='T1', technique_name='x',
                           executors=[dict(name='sh', platform='linux', command='echo #{a.b} #{learned}')])),
        ('adversaries', dict(atomic_ordering=steps, objective='demo')),
        ('objectives', dict(goals=[dict(target='a.b', value='c', count=1)])),
        ('sources', dict(facts=[dict(trait='a.b', value='c')], adjustments={ABILITY: {'a.b': [dict(value='c', offset=1)]}})),
        ('operations', task),
        ('schedules', dict(schedule='0 0 1 1 *', task=dict(task, name=MINE + ' task'))),
    ]:
        own_id = dict(id='mine') if path in FROM_FILES else {}
        async with session.post('/api/v2/' + path, json=dict(body, name=MINE + ' of ' + path, **own_id)) as answer:
            assert answer.status == 200, (path, await answer.text())
    await _change_the_values(session)
    fact = dict(trait='learned', value=MINE)
    for path, body in [('facts', fact), ('relationships', dict(source=fact, edge='has', target=dict(trait='a.b', value='d')))]:
        async with session.post('/api/v2/' + path, json=body) as answer:
            assert answer.status == 200, (path, await answer.text())
    for path, body in [('agents', dict(sleep_max=77, bootstrap_abilities=[ABILITY])), ('main', dict(prop='objects.planners.default', value='demo'))]:
        async with session.patch('/api/v2/config/' + path, json=body) as answer:
            assert answer.status == 200, (path, await answer.text())
    await _do_a_step()
    assert {kind for kind, _ in _of_users()} >= {*FROM_FILES, *MADE_BY_USERS} - {'planners'}
    return _of_users(), await _beside_the_store()


async def _change_the_values(session):
    """A user changes the fact source of the plugin while the operation runs, and the relationship that the operation has from it."""
    for path, body in [('sources/demo', dict(id='demo', facts=[dict(trait='a.b', value='new')])),
                       ('relationships', dict(criteria=dict(origin='demo'), updates=dict(edge='had')))]:
        async with session.patch('/api/v2/' + path, json=body) as answer:
            assert answer.status == 200, (path, await answer.text())


async def _do_a_step():
    """An agent has done the ability of the plugin in the operation."""
    data_svc = BaseService.get_service('data_svc')
    ability, = await data_svc.locate('abilities', dict(ability_id=ABILITY))
    operation, = await data_svc.locate('operations')
    agent = await data_svc.store(Agent(paw=MINE, group=MINE, platform='linux', executors=['sh']))
    link = Link(command='', paw=agent.paw, ability=copy.copy(ability), executor=next(ability.executors), status=0)
    link.finish = BaseWorld.get_current_timestamp()
    for links in (agent.links, operation.chain):
        links.append(link)
    operation.agents.append(agent)


async def _use_of_values(operation):
    """The values that the operation uses, its report, and the commands it can give for the ability of the user. Left out of the report
    are the abilities that it calls skipped, because one of the plugin is not known any more when the plugin is off, and what is not the
    same for a fact in the stored fact source and in the copy that the operation has: when that was made, and the origin (imported or seeded)."""
    data_svc, file_svc, planning_svc = map(BaseService.get_service, ('data_svc', 'file_svc', 'planning_svc'))
    abilities = [copy.copy(ability) for ability in await data_svc.locate('abilities') if ability.name.startswith(MINE)]
    links = await planning_svc.generate_and_trim_links(operation.agents[0], operation, abilities)
    report = {name: value for name, value in (await operation.report(file_svc, data_svc)).items() if not name.startswith('skipped')}
    for fact in report['facts']:
        del fact['created'], fact['origin_type']
    return dict(facts=[(fact.trait, fact.value, fact.score) for fact in await operation.all_facts()], report=report,
                relationships=sorted((item.source.value, item.edge, item.target.value) for item in await operation.all_relationships()),
                commands=sorted(BaseWorld.decode_bytes(link.command) for link in links))


async def _beside_the_store():
    """What users have in other places: what was learned, what an operation does with it and with the values it was given, the files of
    payloads, and the settings apart from the choice of plugins and the payload settings of the plugin."""
    knowledge_svc, settings = BaseService.get_service('knowledge_svc'), copy.deepcopy(BaseWorld._app_configuration)
    del settings['main']['plugins']
    settings['payloads'] = {section: {name: value for name, value in entries.items() if MINE in name} for section, entries in settings['payloads'].items()}
    return dict(
        facts=sorted((fact.trait, fact.value) for fact in await knowledge_svc.get_facts(dict(value=MINE))),
        relationships=[relationship.flat_display for relationship in await knowledge_svc.get_relationships({})],
        operations=[await _use_of_values(operation) for operation in BaseService.get_service('data_svc').ram['operations']],
        files={path.name: path.read_text() for path in Path('data/payloads').glob('*')},
        settings=settings,
    )


async def _look_at_both(session):
    return _without_users(Installation._look()), (_of_users(), await _beside_the_store())


def _turn_off(installation, how, killed, with_notes=True):
    """The server runs with the plugin and saves its state, also when it is killed after that. The next start is without it.
    Older versions did not note the plugin of every object, and kept its payload settings in the file for those of users."""
    payloads = {}

    async def before_the_end(session):
        if how == 'address':
            async with session.patch('/api/v2/plugins/demo', json=dict(enabled=False)) as answer:
                assert (await answer.json())['state'] == 'needs_restart'
        if not with_notes:
            for objects in BaseService.get_service('data_svc').ram.values():
                for obj in objects:
                    vars(obj).pop('plugin', None)
            payloads.update(copy.deepcopy(BaseWorld.get_config(name='payloads')))
        await BaseService.get_service('app_svc').save_state()
    installation.run(before_the_end, killed)
    if payloads:
        assert payloads['standard_payloads']
        (installation.folder / 'conf' / 'payloads.yml').write_text(yaml.safe_dump(payloads))
    if how == 'settings file':
        installation.set_choice(False)
    elif how == 'folder':
        shutil.move(installation.folder / 'plugins' / 'demo', installation.folder.parent)
    elif how == 'left out':
        installation.options = LEFT_OUT


def _turn_on(installation, how):
    if how == 'folder':
        shutil.move(installation.folder.parent / 'demo', installation.folder / 'plugins')
    installation.options = ()
    installation.set_choice(True)


@pytest.mark.parametrize('killed', [False, True], ids=['stopped', 'killed'])
@pytest.mark.parametrize('how', ['address', 'settings file', 'folder', 'left out'])
@pytest.mark.usefixtures('minutes_stand_still')
class TestWhatUsersHave:
    """However the plugin came to be off: nothing of it is there after the start, all that users have is, and the plugin is
    whole again when it is on."""

    @staticmethod
    def check(seen, expected, mine):
        assert _different(expected, seen[0]) == {}
        for before, after in zip(mine, seen[1]):
            assert _different(before, after) == {}

    @pytest.mark.parametrize('with_notes', [True, False], ids=['', 'older state'])
    def test_what_they_made_with_it_stays(self, install, new_server, how, killed, with_notes, caplog):
        installation = install(live=(), chosen=True)
        payload_settings = _add_payloads(installation)
        settings = {name: yaml.safe_load((installation.folder / path).read_text()) for name, path in [('main', installation.path), ('agents', 'conf/agents.yml')]}
        mine = installation.run(_use_the_plugin)
        changed = {place[:2] for name in settings for place in _different({name: settings[name]}, {name: mine[1]['settings'][name]})}
        assert changed == {('main', name) for name in ('plugins', 'users', 'objects.planners.default', *HASHED_OPTIONS)} | {
            ('agents', 'sleep_max'), ('agents', 'bootstrap_abilities')}
        assert all(mine[1].values()) and all(payload_settings.values())
        assert mine[1]['operations'][0]['commands'] == ['echo %s %s' % (value, MINE) for value in ('d', 'new')]  # learned, and given since the operation started
        _turn_off(installation, how, killed, with_notes)
        seen = installation.run(_look_at_both)
        saved = yaml.safe_load((installation.folder / 'conf/payloads.yml').read_text())
        if with_notes or how != 'folder':
            self.check(seen, dict(new_server[False], plugin=[] if how in ('folder', 'left out') else new_server[False]['plugin']), mine)
            assert saved == payload_settings
        else:  # nothing tells any more what is from the data files of the plugin, so it stays, apart from the planner, which names its code
            on, off = new_server[True], new_server[False]
            stays = {kind: (on if kind in {*FROM_FILES} - {'planners'} else off)['objects'][kind] for kind in on['objects']}
            self.check(seen, dict(off, plugin=[], objects=stays, payloads=on['payloads']), mine)
            assert {section: {**saved[section], **entries} for section, entries in payload_settings.items()} == saved
        _turn_on(installation, how)
        self.check(installation.run(_look_at_both), new_server[True], mine)
        assert yaml.safe_load((installation.folder / 'conf/payloads.yml').read_text()) == payload_settings
        warnings = [record.getMessage() for record in caplog.records if record.levelno >= logging.WARNING and record.name != 'asyncio']  # left by other tests
        assert [text for text in warnings if 'plugins/demo/' in text] == []

    @pytest.mark.parametrize('older', [False, True], ids=['', 'older state'])
    def test_their_changed_copies_stay(self, install, new_server, how, killed, older):
        installation, mine = install(live=(), chosen=True), {}
        _copy(installation)

        async def make_mine(session):
            for kind, objects in BaseService.get_service('data_svc').ram.items():
                for obj in objects:
                    if obj.display.get('name', '').startswith(MINE):
                        if older and kind == 'objectives':  # an older version kept the first note
                            obj.plugin = 'demo'
                        obj.access = BaseWorld.Access.RED if older and kind != 'planners' else obj.access  # known from the saved state only
            mine.update(_of_users())
        installation.run(make_mine)
        assert {kind for kind, _ in mine} == set(FROM_FILES)
        _turn_off(installation, how, killed)
        seen, (of_users, _) = installation.run(_look_at_both)
        assert _different(new_server[False]['objects'], seen['objects']) == {}
        assert _different(mine, of_users) == {}
        _turn_on(installation, how)
        assert _different(mine, installation.run(_look_at_both)[1][0]) == {}


def test_an_own_payload_setting_with_the_name_of_one_of_the_plugin_stays(install, new_server):
    """The user has given it another value. The plugin is off: when it is on, its own value takes that place."""
    installation = install(chosen=False)
    path, demo = installation.folder / 'conf/payloads.yml', yaml.safe_load(FILES['data/payloads/demo.yml'])
    settings = {section: {name: dict(value, id=MINE) if isinstance(value, dict) else value + MINE for name, value in demo[section].items()}
                for section in yaml.safe_load(path.read_text())}
    path.write_text(yaml.safe_dump(settings))
    assert installation.run()['payloads'] == new_server[True]['payloads']
    assert yaml.safe_load(path.read_text()) == settings


@pytest.mark.parametrize('change', [False, True])
def test_a_changed_copy_stays_while_the_server_runs(install, change):
    installation = install(chosen=not change)
    _copy(installation)

    async def switch(session):
        before = _of_users()
        async with session.patch('/api/v2/plugins/demo', json=dict(enabled=change)) as answer:
            assert (await answer.json())['state'] == ('on' if change else 'off')
        return before, _of_users()
    before, after = installation.run(switch)
    assert {kind for kind, _ in before} == set(FROM_FILES)
    assert _different(before, after) == {}


def test_an_operation_uses_the_values_it_was_given_while_the_server_runs(install):
    """All that it has from the plugin is the fact source, so the plugin can be changed."""
    installation = install(chosen=True)
    (installation.folder / 'data/planners/mine.yml').write_text('{id: mine, name: %s, description: x, module: app.planners.atomic}' % MINE)

    async def change(session):
        ability = dict(name=MINE, description='x', tactic='discovery', technique_id='T1', technique_name='x',
                       executors=[dict(name='sh', platform='linux', command='echo #{a.b}')])
        task = dict(name=MINE, adversary=dict(adversary_id=''), planner=dict(id='mine'), source=dict(id='demo'), auto_close=False)
        for path, body in [('abilities', ability), ('operations', task)]:
            async with session.post('/api/v2/' + path, json=body) as answer:
                assert answer.status == 200, (path, await answer.text())
        data_svc = BaseService.get_service('data_svc')
        operation, = data_svc.ram['operations']
        operation.agents.append(await data_svc.store(Agent(paw=MINE, platform='linux', executors=['sh'])))
        await _change_the_values(session)
        found = {'before': await _use_of_values(operation)}
        for method, path, body, _ in [*_changes(), ('DELETE', '/api/v2/sources/demo', None, None)]:
            async with session.request(method, path, json=body) as answer:
                assert answer.status in (200, 204), await answer.text()
            found[method, path, str(body)] = await _use_of_values(operation)
        assert await data_svc.locate('sources', dict(id='demo')) == []
        return found
    with mock.patch.object(Operation, 'minutes_used', 0):
        found = installation.run(change)
    before = found.pop('before')
    assert (before['facts'], before['commands'], before['relationships']) == ([('a.b', 'new', 1)], ['echo new'], [('c', 'had', 'z')])
    assert {change: _different(before, after) for change, after in found.items()} == dict.fromkeys(found, {})


@pytest.mark.parametrize('how', ['address', 'folder'])
def test_an_operation_that_used_the_plugin_can_end(install, how):
    installation = install(live=(), chosen=True)
    installation.run(_use_the_plugin)
    _turn_off(installation, how, killed=False)

    async def end(session):
        operation, = BaseService.get_service('data_svc').ram['operations']
        if how == 'folder':  # its planner is gone, so a user ends it
            async with session.patch('/api/v2/operations/' + operation.id, json=dict(state='finished')) as answer:
                assert answer.status == 200, await answer.text()
        else:
            operation.auto_close = True
            await asyncio.wait_for(operation.run(BaseService.get_services()), 10)
        return operation.state, operation.stopped_because
    assert installation.run(end) == ('finished', '')


@pytest.mark.parametrize('how', ['address', 'folder'])
def test_the_contacts_and_jobs_start_with_what_they_need(install, how):
    """The data files are read beside them. An operation needs an objective, and the profile with all abilities names only those there are."""
    installation = install(live=(), chosen=True)
    objectives = installation.folder / 'plugins/demo/data/objectives'
    text = (objectives / 'demo.yml').read_text()
    (objectives / (DEFAULT_OBJECTIVE_ID + '.yml')).write_text(text.replace('id: demo', 'id: ' + DEFAULT_OBJECTIVE_ID))
    installation.run()
    _turn_off(installation, how, killed=False)
    installation.run()
    found = installation.at_contacts
    assert [(objective.id, objective.name) for objective in found['objectives']] == [(DEFAULT_OBJECTIVE_ID, 'default')]
    profile, = [adversary for adversary in found['adversaries'] if adversary.adversary_id == EVERYTHING_ADVERSARY_ID]
    assert set(profile.ability_ids) == {ability.ability_id for ability in found['abilities']}


def test_the_name_of_a_plugin_can_have_capitals(install):
    """The settings file can have them where the folder has none."""
    installation = install(chosen=True)

    async def remove_others(session):
        before = Installation._look()
        await BaseService.get_service('data_svc').remove_data_of_other_plugins(['Demo'])
        return before, Installation._look()
    before, after = installation.run(remove_others)
    assert _different(before, after) == {}


def test_a_fresh_start_has_nothing_of_the_plugin(install, new_server):
    installation = install(live=(), chosen=True)
    installation.run()
    _turn_off(installation, 'address', killed=False, with_notes=False)
    installation.options = ('--fresh',)
    assert _different(new_server[False], installation.run()) == {}


OWN_COLLECTION = '''

from app.objects.c_adversary import Adversary
from app.objects.interfaces.i_object import FirstClassObjectInterface
from app.utility.base_object import BaseObject


class Own(FirstClassObjectInterface, BaseObject):
    unique = 'own'
    display = dict(name='own')

    def store(self, ram):
        ram['own'].append(self)


class OwnProfile(Adversary):
    pass


async def expansion(services):
    await services.get('data_svc').apply('own')
'''


class TestCodeThatIsGone:
    """The saved state can hold objects of the plugin's own classes."""

    def make(self, install, held_by=None):
        installation = install(live=(), chosen=True)
        hook = installation.folder / 'plugins/demo/hook.py'
        hook.write_text(hook.read_text() + OWN_COLLECTION)

        async def store(session):
            data_svc, own = BaseService.get_service('data_svc'), sys.modules['plugins.demo.hook'].Own()
            await data_svc.store(own)
            if held_by:
                data_svc.ram[held_by][0].held = own
        installation.run(store)
        return installation, hook

    @staticmethod
    async def count(session):
        return len(BaseService.get_service('data_svc').ram.get('own', ()))

    @pytest.mark.parametrize('how', ['address', 'settings file', 'left out'])
    def test_they_stay_as_long_as_there_is_code(self, install, how):
        installation, _ = self.make(install)
        _turn_off(installation, how, killed=False)
        assert installation.run(self.count) == 1
        _turn_on(installation, how)
        assert installation.run(self.count) == 1

    @pytest.mark.parametrize('how', ['folder', 'settings file'])
    def test_the_server_starts_without_them(self, install, how, caplog):
        """They are left out, the log says so, and nothing is lost: the state as it was can be put back."""
        installation, hook = self.make(install)
        saved = installation.folder / 'data' / 'object_store'
        _turn_off(installation, how, killed=False)
        before, code = saved.read_bytes(), hook.parent if hook.exists() else installation.folder.parent / 'demo'
        if how == 'settings file':  # its code cannot be loaded, and nobody asks for the plugin
            code = hook.read_text()
            hook.write_text('import missing_package\n' + code)
        assert installation.run(self.count) == 0
        line, = [record.getMessage() for record in caplog.records if 'own of demo' in record.getMessage()]
        backup, = (installation.folder / 'data' / 'backup').iterdir()
        assert backup.name in line
        with tarfile.open(backup) as tarball:
            assert tarball.extractfile('data/object_store').read() == before
        installation.run()
        assert len(list(backup.parent.iterdir())) == 1
        if how == 'settings file':
            hook.write_text(code)
        _turn_on(installation, how)
        saved.write_bytes(before)
        assert installation.run(self.count) == 1

    def test_one_in_a_collection_of_core_is_left_out_too(self, install, caplog):
        """With the same line in the log. The line names nothing that comes from the files of the plugin, as the encoder does."""
        installation, _ = self.make(install)

        async def store(session):
            await BaseService.get_service('data_svc').store(sys.modules['plugins.demo.hook'].OwnProfile(adversary_id='own', name=MINE))
            BaseService.get_service('data_svc').ram['own'].clear()
        installation.run(store)
        _turn_off(installation, 'folder', killed=False)
        _, (of_users, _) = installation.run(_look_at_both)
        assert of_users == {}
        line, = [record.getMessage() for record in caplog.records if 'Left out' in record.getMessage()]
        backup, = (installation.folder / 'data' / 'backup').iterdir()
        assert 'adversaries of demo' in line and 'data_encoders' not in line and backup.name in line

    @pytest.mark.parametrize('chosen, held_by', [(True, None), (False, 'planners')], ids=['chosen plugin', 'held by something else'])
    def test_the_state_stays_as_it_is(self, install, chosen, held_by):
        """The server does not start, as nobody has decided to go on without the objects or they cannot be left out."""
        installation, hook = self.make(install, held_by)
        installation.set_choice(chosen)
        saved = installation.folder / 'data' / 'object_store'
        before = saved.read_bytes()
        hook.write_text('import missing_package\n' + hook.read_text())
        with pytest.raises(ModuleNotFoundError, match='missing_package'):
            installation.run()
        assert saved.read_bytes() == before
