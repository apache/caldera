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

"""Every ability file that a plugin brings can also be sent to the server. The server makes the same ability of it as at its start."""

import pathlib

from aiohttp import FormData

from app.objects.c_plugin import Plugin
from app.utility.base_service import BaseService
from tests.all_plugins.ask_pages import RED
from tests.all_plugins.plugin_files import PLUGINS, ROOT, check_enough, plugin_files


class TestFilesOfAbilities:

    async def test_every_file_gives_the_same_ability(self, api_v2_client, tmp_path, monkeypatch):
        plugin_files()  # skips the test if there are no plugins
        files = sorted(ROOT.resolve().glob('plugins/*/data/abilities/**/*.yml'))
        check_enough('abilities', (path.relative_to(ROOT.resolve()).parts[1] for path in files))
        monkeypatch.chdir(tmp_path)
        (tmp_path / 'plugins').symlink_to(ROOT.resolve() / 'plugins')  # a file can name a payload
        data_svc, wrong = BaseService.get_service('data_svc'), []
        monkeypatch.setitem(data_svc.ram, 'plugins', [Plugin(name=name, enabled=True) for name in PLUGINS])

        async def take_abilities():
            found = [{**ability.display, 'plugin': ''} for ability in data_svc.ram['abilities']]
            data_svc.ram['abilities'].clear()
            for path in pathlib.Path('data').glob('abilities/**/*.yml'):
                path.unlink()
            return found
        await take_abilities()
        for path in files:
            await data_svc.load_ability_file(str(path), data_svc.Access.RED)
            loaded = await take_abilities()
            form = FormData()
            form.add_field('file', path.read_bytes(), filename=path.name)
            answer = await api_v2_client.post('/api/v2/abilities/upload', data=form, headers=RED)
            sent = await take_abilities()
            if answer.status != 200 or not loaded or sent != loaded:
                wrong.append((str(path.relative_to(ROOT.resolve())), answer.status, (await answer.text())[:300]))
        assert wrong == []
