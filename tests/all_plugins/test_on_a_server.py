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

import re
from importlib import import_module
from inspect import iscoroutinefunction, signature
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
import websockets
import yaml
from aiohttp.test_utils import make_mocked_request

from app.service.auth_svc import COOKIE_SESSION
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld
from app.utility.config_util import HASHED_OPTIONS, each_user
from tests.all_plugins.ask_pages import BLUE, RED, add_things, answers, ask, data_svc, is_refused, pages, plugin_of_page, usual_requests
from tests.all_plugins.plugin_files import ROOT, check_enough, plugin_of

CALLERS = [dict(), dict(KEY='wrong'), dict(Cookie='%s=made-up' % COOKIE_SESSION)]  # nobody who may use Caldera

# Who has to reach this without a login. Every other page of a plugin needs one.
OPEN = {
    ('POST', '/plugins/emu/beacons'): 'an agent reports here',
    ('GET', '/plugin/fieldmanual/gui'): 'opens the manual, which is the same for everybody',
}

# What does not work and is known. The test fails when it works again.
KNOWN = {
    ('GET', '/plugin/stockpile/gui'): 'the plugin has no page with that name, and nothing links to it',
}
NOT_ASKED = {
    ('GET', '/plugin/training/certificate/download'): 'takes a link that the server has made; test_certificates.py follows one',
}
KNOWN_LOST_FILES = {
    ('plugins/training/templates/' + page, '/training/' + name): 'the plugin serves this folder as /plugin/training/assets'
    for page, name in (*((page, 'css/%s.css' % style) for page in ('certificate_solution_guide.html', 'flag_solution_guide.html') for style in ('markdown', 'training')),
                       ('training.html', 'img/badges/defaultlock.png'))
}
KNOWN_LOST_SETTINGS = {
    'plugins/emu/conf/default.yml': 'its service puts the settings of core in their place; no code uses them',
    'plugins/stockpile/conf/default.yml': 'nothing reads it',
}


def web_files(folder: Path, plugins: list[str]) -> dict[str, str]:
    """The text of every page and script of these plugins, by its path in the folder."""
    return {path.relative_to(folder).as_posix(): path.read_text(encoding='utf-8') for name in plugins
            for pattern in ('gui/**/*.vue', 'templates/*.html', 'static/js/*.js') for path in sorted((folder / 'plugins' / name).glob(pattern))}


class TestPluginsOnAServer:

    async def test_every_plugin_starts(self, server, plugin_names):
        plugins = BaseService.get_service('app_svc').get_loaded_plugins()
        assert sorted(plugin.name for plugin in plugins) == plugin_names
        assert {plugin.name: (plugin.state, plugin.error) for plugin in plugins if (plugin.state, plugin.error) != ('on', None)} == {}

    async def test_every_plugin_has_its_settings(self, server, copy_of_caldera, plugin_names):
        """After the start the settings that a plugin ships are there, each file as one section."""
        shipped = {path.relative_to(copy_of_caldera).as_posix(): next(yaml.safe_load_all(path.read_text()))
                   for name in plugin_names for path in copy_of_caldera.glob('plugins/%s/conf/*.yml' % name)}
        check_enough('settings_files', (file.split('/')[1] for file in shipped))
        lost = {file for file, settings in shipped.items() if not any(set(settings) <= set(section) for section in BaseWorld._app_configuration.values())}
        assert lost == {file for file in KNOWN_LOST_SETTINGS if file.split('/')[1] in plugin_names}

    async def test_every_page_needs_a_login(self, server):
        refused = {page: [await is_refused(server, *page, headers) for headers in CALLERS] for page in pages()}
        check_enough('pages', map(plugin_of_page, refused))
        assert {page for page in refused if not all(refused[page])} == {*OPEN, *KNOWN} & set(pages())

    async def test_every_websocket_needs_permission(self, server, monkeypatch):
        """Whatever listens at the port of the websockets, for core or for a plugin, is out of reach for the same callers."""
        await BaseService.get_service('event_svc').observe_event(AsyncMock())  # so that core has one too
        handler = (await BaseService.get_service('contact_svc').get_contact('websocket')).handler
        ends = {}
        async with websockets.serve(handler.handle, '127.0.0.1', 0) as opened:
            for handle in handler.handles:
                monkeypatch.setattr(handle, 'run', AsyncMock())
                for number, headers in enumerate(CALLERS):
                    address = 'ws://127.0.0.1:%d/%s' % (opened.sockets[0].getsockname()[1], handle.tag)
                    async with websockets.connect(address, additional_headers=headers, proxy=None) as connection:
                        await connection.wait_closed()
                    ends[handle.tag, number] = connection.close_code
        assert ends and {way for way, code in ends.items() if code != websockets.CloseCode.POLICY_VIOLATION} == set()

    @pytest.mark.usefixtures('quiet')
    async def test_every_page_opens_and_does_its_work(self, server):
        """A page to look at opens without anything asked for. Every page accepts at least one request about things that exist."""
        looked_at = [page for page, route in pages().items() if route.method == 'GET' and '{' not in page[1] and page not in NOT_ASKED]
        failed = {page: answer for page in looked_at if (answer := await ask(server, *page, None, RED))[0] >= 500}
        check_enough('pages_to_look_at', map(plugin_of_page, looked_at))
        await add_things()
        asked = {page: await answers(server, page) for page in pages() if page not in NOT_ASKED}
        check_enough('pages', map(plugin_of_page, [*asked, *(page for page in NOT_ASKED if page in pages())]))
        works = {pages()[page] for page, found in asked.items() if any(status < 400 for status, _ in found)}  # a route may take GET and POST
        failed.update({page: found[0] for page, found in asked.items() if pages()[page] not in works})
        assert set(failed) == set(KNOWN) & set(pages()), failed

    async def test_every_address_that_a_page_uses_exists(self, server, copy_of_caldera, plugin_names):
        """`this.$api.post('/plugin/a/b')` and `apiV2('POST', '/plugin/a/b')` say how. For any other address one way to ask is enough."""
        call = re.compile(r"""(?:\$api\.(\w+)\(\s*|apiV2\(\s*['"](\w+)['"],\s*)?['"`]/?((?:plugins?|api)/[^'"`\s]+)['"`]""")
        files = web_files(copy_of_caldera, plugin_names)
        calls = {(file, (found[1] or found[2] or '').upper(), re.sub(r'\$\{.*?\}', 'x', found[3]).split('?')[0])
                 for file, text in files.items() for found in call.finditer(text)}
        check_enough('web_files', (file.split('/')[1] for file in files))
        check_enough('requests', (file.split('/')[1] for file, *_ in calls))
        router = BaseService.get_service('app_svc').application.router
        assert [(file, method, path) for file, method, path in sorted(calls) if not any(
            [(await router.resolve(make_mocked_request(way, '/' + path))).http_exception is None for way in ([method] if method else ['GET', 'POST'])])] == []

    async def test_every_file_that_a_page_names_exists(self, server, plugin_names):
        """The pictures, styles and scripts of a page, and what its code imports. In a name with a part that the page fills in, the
        part can be anything, so one file that fits is enough."""
        served = re.compile(r"""['"`(](/[\w\-./${}]+\.(?:png|svg|jpe?g|gif|ico|css|js|woff2?))['"`)]""")
        imported = re.compile(r"""\bfrom\s+['"]([@.][^'"]*)['"]""")
        router = BaseService.get_service('app_svc').application.router
        resources = (*router.resources(), *{route.resource for route in BaseService.get_service('app_svc').plugin_routes})
        folders = {info['prefix']: Path(info['directory']) for info in (resource.get_info() for resource in resources) if 'directory' in info}
        named, lost = [], set()
        for file, text in web_files(ROOT, plugin_names).items():
            text = re.sub(r'\$\{.*?\}', '*', text)
            for name in {found[1] for found in served.finditer(text)}:
                named.append(file)
                if not any(next(folder.glob(name.removeprefix(prefix + '/')), None) for prefix, folder in folders.items() if name.startswith(prefix + '/')):
                    lost.add((file, name))
            for name in {found[1] for found in imported.finditer(text)}:
                named.append(file)
                path = ROOT / 'plugins/magma/src' / name[2:] if name.startswith('@/') else (ROOT / file).parent / name
                if not any(path.with_name(path.name + ending).is_file() for ending in ('', '.js', '.vue')):
                    lost.add((file, name))
        check_enough('named_files', (file.split('/')[1] for file in named))
        assert lost == {(file, name) for file, name in KNOWN_LOST_FILES if file.split('/')[1] in plugin_names}


class TestSecretSettings:
    """The secrets are those of core: its passwords, keys and tokens, and the passwords of its users."""

    @pytest.fixture
    def secrets(self):
        """What no page may show, by the name of the setting. Filled when the settings are made."""
        return {}

    @pytest.fixture
    def change_settings(self, shipped_secrets, secrets):
        """Each secret gets a text that is nowhere else, before the plugins start: a plugin can read a setting then and show it later."""
        def mark(settings):
            used = {name: settings[name] for name in HASHED_OPTIONS}  # The login needs them, so they stay as they are.
            used.update({'password of %s' % user: password for _, user, password in each_user(settings['users'])})
            assert len(used) >= 4 and all(value.startswith('$argon2') for value in used.values())  # Else a page could have the same text.
            marked = {name: 'setting-%d.' % number for number, name in enumerate(('app.contact.shown', *(name for name in shipped_secrets if name not in used)))}
            assert len(marked) >= 8
            secrets.update({**used, **marked, 'users': 'password-of-'})
            return dict(settings, **marked, users={group: {user: 'password-of-%s.' % user for user in names} for group, names in settings['users'].items()})
        return mark

    @pytest.mark.usefixtures('quiet')
    @pytest.mark.parametrize('team, key', [(BaseWorld.Access.RED, RED), (BaseWorld.Access.BLUE, BLUE)], ids=['red', 'blue'])
    async def test_no_page_shows_one(self, server, plugin_names, secrets, team, key):
        """Whatever a page answers a user of either team, also when it refuses: asked about things of that team, and then about things that do not exist."""
        await add_things(team)
        found = [(page, *answer) for page in pages() for answer in await answers(server, page, key)]
        found += [(page, *await ask(server, *page, fields, key)) for page in pages() for fields in usual_requests(page, 'unknown')]
        assert {page for page, status, _ in found if status >= 500} == set(), 'What these pages show is not seen'
        texts = [(page, text) for page, _, text in found]
        check_enough('pages', map(plugin_of_page, {page for page, _ in texts}))
        shown = {(*page, name) for page, text in texts for name, value in secrets.items() if value in text}
        if 'debrief' in plugin_names:
            assert ('GET', '/plugin/debrief/graph', 'app.contact.shown') in shown  # the settings that are not secret
        assert {name for *_, name in shown} <= {'app.contact.shown'}, shown


class TestDataOfPlugins:
    """What the data files of a plugin name has to exist, and has to be what core asks for."""

    async def test_every_ability_payload_and_objective_that_is_named(self, server):
        """An ability id of 32 digits is made by the atomic plugin from what it downloads, so it cannot be here. A tool that
        users bring themselves is no payload of a plugin; then the description of the ability has to name it."""
        ram, wrong = data_svc().ram, []
        known, objectives = {ability.ability_id for ability in ram['abilities']}, {objective.id for objective in ram['objectives']}
        files = {path.name.removesuffix('.xored') for path in ROOT.glob('plugins/*/payloads/**/*')} | {path.name for path in ROOT.glob('plugins/*/data/payloads/**/*')}
        file_svc = BaseService.get_service('file_svc')
        payloads = {(ability, file_svc.get_payload_name_from_uuid(payload)[0] if file_svc.is_uuid4(payload) else payload)
                    for ability in ram['abilities'] for executor in ability.executors for payload in executor.payloads}
        check_enough('profiles', (adversary.plugin for adversary in ram['adversaries']))
        check_enough('abilities', (ability.plugin for ability in ram['abilities']))
        check_enough('payloads', (ability.plugin for ability in ram['abilities'] for executor in ability.executors for _ in executor.payloads))
        for adversary in ram['adversaries']:
            wrong += [(adversary.name, ability_id) for ability_id in adversary.ability_ids if ability_id not in known and len(ability_id) != 32]
            wrong += [(adversary.name, adversary.objective)] if adversary.objective not in objectives else []
        wrong += [(ability.ability_id, payload) for ability, payload in payloads
                  if payload not in files and payload not in file_svc.special_payloads and Path(payload).stem not in ability.description]
        assert wrong == []

    async def test_every_example_profile_of_the_manual_can_be_used(self, server):
        """A reader sends the example as it is, and gets back the steps that it names."""
        examples = {path.name: yaml.safe_load(path.read_text(encoding='utf-8')) for path in ROOT.glob('plugins/fieldmanual/sphinx-docs/**/*.yml')}
        examples = {name: example for name, example in examples.items() if isinstance(example, dict) and 'atomic_ordering' in example}
        assert len(examples) >= 3
        known = {ability.ability_id for ability in data_svc().ram['abilities']}
        for name, example in examples.items():
            async with server.post('/api/v2/adversaries', json=example, headers=RED) as answer:
                assert answer.status == 200, (name, await answer.text())
                assert (await answer.json())['atomic_ordering'] == example['atomic_ordering'], name
            assert {step if isinstance(step, str) else step['ability_id'] for step in example['atomic_ordering']} <= known, name

    async def test_every_module_that_a_data_file_names(self, server):
        abilities, planners = data_svc().ram['abilities'], data_svc().ram['planners']
        named = {('Parser', 'parse', parser.module) for ability in abilities for executor in ability.executors for parser in executor.parsers}
        named |= {('Requirement', 'enforce', requirement.module) for ability in abilities for requirement in ability.requirements}
        named |= {('LogicalPlanner', 'execute', planner.module) for planner in planners if planner.plugin}
        named |= {('Obfuscation', 'run', obfuscator.module) for obfuscator in data_svc().ram['obfuscators']}
        for kind in ('Parser', 'Requirement', 'LogicalPlanner', 'Obfuscation'):
            check_enough(kind, (plugin_of(module) for name, _, module in named if name == kind and module.startswith('plugins.')))
        wrong = []
        for kind, method, module in sorted(named):
            try:
                found = getattr(getattr(import_module(module), kind), method)
            except (ModuleNotFoundError, AttributeError):
                found = None
            if not found or iscoroutinefunction(found) != (kind in ('Requirement', 'LogicalPlanner')) or kind == 'Parser' and 'blob' not in signature(found).parameters:
                wrong.append((kind, method, module))
        assert wrong == []
