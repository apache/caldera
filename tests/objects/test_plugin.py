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

import types

import pytest

from app.objects.c_plugin import Plugin
from app.utility.base_world import BaseWorld


@pytest.fixture
def config(monkeypatch):
    config = {'plugins': ['chosen'], 'plugins.live.enabled': True}
    monkeypatch.setitem(BaseWorld._app_configuration, 'main', config)
    return config


class TestPlugin:
    @pytest.mark.parametrize('name, values, state', [
        ('chosen', dict(enabled=True), 'on'),
        ('other', dict(), 'off'),
        ('chosen', dict(), 'needs_restart'),
        ('other', dict(enabled=True), 'needs_restart'),
        ('chosen', dict(error='ValueError: no'), 'failed'),
        ('chosen', dict(enabled=True, error='ValueError: no'), 'on'),
        ('chosen', dict(enabled=True, started=True), 'on'),
        ('chosen', dict(started=True, error='ValueError: no'), 'failed'),
        ('other', dict(started=True), 'needs_restart'),
        ('other', dict(leftovers=['a task']), 'needs_restart'),
        ('other', dict(error='ValueError: no', leftovers=['a task']), 'needs_restart'),
        ('chosen', dict(changing=True), 'off'),
        ('other', dict(changing=True, enabled=True), 'on'),
        ('magma', dict(enabled=True), 'on'),
    ])
    def test_state(self, config, name, values, state):
        plugin = Plugin(name=name)
        for attribute, value in values.items():
            setattr(plugin, attribute, value)
        assert plugin.state == state

    @pytest.mark.parametrize('line, live', [
        (dict(), []),
        (dict(live=('on', 'off')), ['on', 'off']),
        (dict(live=['reload', 'off', 'on']), ['on', 'off', 'reload']),
        (dict(live=('on', 'reload')), ['on']),
        (dict(live=('on', 'of')), []),
        (dict(live='on'), []),
        (dict(live=True), []),
        (dict(live=[['on']]), []),
    ])
    def test_live_line(self, config, monkeypatch, line, live):
        plugin = Plugin(name='chosen')
        monkeypatch.setattr(plugin, '_load_module', lambda: types.SimpleNamespace(description='', address='', **line))
        assert plugin.load_plugin()
        assert plugin.live == live
        plugin.leftovers = ['a task']
        assert plugin.live == []

    @pytest.mark.parametrize('setting, live', [(True, ['on']), (None, ['on']), (False, []), ('false', []), ('no', []), (0, [])])
    def test_setting_turns_live_changes_off(self, config, setting, live):
        plugin = Plugin(name='chosen')
        plugin.supports = ('on',)
        config['plugins.live.enabled'] = setting
        assert plugin.live == live
        del config['plugins.live.enabled']
        assert plugin.live == ['on']

    def test_error_and_leftovers_are_not_shown(self, config):
        plugin = Plugin(name='chosen')
        plugin.error, plugin.leftovers = 'ValueError: secret', ['secret']
        assert plugin.display['state'] == 'needs_restart'
        assert 'secret' not in str(plugin.display)
        assert not {'error', 'leftovers'} & set(Plugin.schema.fields)

    async def test_text_of_an_error_is_not_read_as_formatting(self, config, caplog):
        async def enable(services):
            raise ValueError('[/red] not this time')
        plugin = Plugin(name='chosen')
        plugin._load_module = lambda: types.SimpleNamespace(enable=enable)
        await plugin.enable({})
        assert plugin.error == 'ValueError: [/red] not this time' and not plugin.enabled
        assert [record.markup for record in caplog.records] == [False]
