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

import logging
import os
from importlib import import_module

import marshmallow as ma

from app.objects.interfaces.i_object import FirstClassObjectInterface
from app.utility.base_object import BaseObject
from app.utility.older_interface import name_uses


class PluginSchema(ma.Schema):
    name = ma.fields.String(required=True)
    enabled = ma.fields.Boolean()
    address = ma.fields.String()
    description = ma.fields.String()
    data_dir = ma.fields.String()
    access = ma.fields.Integer()
    state = ma.fields.String(dump_only=True)
    live = ma.fields.List(ma.fields.String(), dump_only=True)
    enabled_next_start = ma.fields.Boolean(dump_only=True)

    @ma.post_load
    def build_plugin(self, data, **kwargs):
        return None if kwargs.get('partial') is True else Plugin(**data)


class Plugin(FirstClassObjectInterface, BaseObject):

    schema = PluginSchema()
    display_schema = PluginSchema(only=['name', 'description', 'enabled', 'address', 'state', 'live',
                                        'enabled_next_start'])

    LIVE_ACTIONS = ('on', 'off', 'reload')

    error = None  # why the last start failed; for the log and the red user who asked, never part of a schema
    started = False  # its enable hook was called, and what that added has not been taken away since, also when it failed
    leftovers = ()  # what a change could not undo; only a restart removes it
    broken_files = ()  # its files that were not loaded, or only in part, when it was turned on while the server runs, and why
    changing = False  # the plugin is starting, or a change of it is running
    supports = ()  # the `live` line of its hook.py: what it can do while the server runs

    @property
    def unique(self):
        return self.hash(self.name)

    @property
    def state(self) -> str:
        if self.leftovers:
            return 'needs_restart'
        if self.changing:
            return 'on' if self.enabled else 'off'
        if self.error and not self.enabled:
            return 'failed'
        if self.enabled != self.enabled_next_start or (self.started and not self.enabled):
            return 'needs_restart'
        return 'on' if self.enabled else 'off'

    @property
    def live(self) -> list:
        """What can be done without a restart. A missing setting counts as true."""
        if self.leftovers or self.get_config('plugins.live.enabled') not in (None, True):
            return []
        return [action for action in self.LIVE_ACTIONS if action in self.supports]

    @property
    def enabled_next_start(self) -> bool:
        return self.name == 'magma' or self.name in (self.get_config('plugins') or ())

    def __init__(self, name='virtual', description=None, address=None, enabled=False, data_dir=None, access=None):
        super().__init__()
        self.name = name
        self.description = description
        self.address = address
        self.enabled = enabled
        self.data_dir = data_dir
        self.access = access if access else self.Access.APP

    def store(self, ram):
        existing = self.retrieve(ram['plugins'], self.unique)
        if not existing:
            ram['plugins'].append(self)
            return self.retrieve(ram['plugins'], self.unique)
        else:
            existing.update('enabled', self.enabled)
        return existing

    def load_plugin(self):
        try:
            plugin = self._load_module()
            self.description = plugin.description
            self.address = plugin.address
            self.access = getattr(self._load_module(), 'access', self.Access.APP)
            self.supports = self.read_live(getattr(plugin, 'live', ()))
            return True
        except Exception as e:
            self._log_error('loading', e)
            return False

    async def enable(self, services):
        self.error, self.started = None, True
        try:
            if os.path.exists('plugins/%s/data' % self.name.lower()):
                self.data_dir = 'plugins/%s/data' % self.name.lower()
            plugin = self._load_module().enable
            await plugin(services)
            self.enabled = self.started  # false when the server gave up waiting and has undone this start
        except Exception as e:
            self.fail(e)
            self._log_error('enabling', e)
        if self.enabled:
            await name_uses(self.name)

    def fail(self, error: BaseException) -> None:
        self.error = '%s: %s' % (type(error).__name__, error)
        self.enabled = False

    async def destroy(self, services):
        if self.enabled:
            destroyable = self.get_hook('destroy')
            if destroyable:
                await destroyable(services)

    def get_hook(self, name: str):
        return getattr(self._load_module(), name, None)

    async def expand(self, services):
        try:
            if self.enabled:
                expansion = self.get_hook('expansion')
                if expansion:
                    await expansion(services)
        except Exception as e:
            self.error = '%s: %s' % (type(e).__name__, e)
            self._log_error('expanding', e)

    def _load_module(self):
        try:
            return import_module('plugins.%s.hook' % self.name)
        except Exception as e:
            self._log_error('importing', e)

    @classmethod
    def read_live(cls, live) -> tuple:
        """What a `live` line promises. Nothing when any part of it is wrong."""
        if not isinstance(live, (tuple, list)) or not all(action in cls.LIVE_ACTIONS for action in live):
            return ()
        # A reload is an off and an on
        return tuple(a for a in live if a != 'reload' or {'on', 'off'} <= set(live))

    def _log_error(self, action, error):
        # The server's log reads square brackets as formatting, and the text of an error can hold anything
        logging.error('Error %s plugin=%s, %s' % (action, self.name, error), extra=dict(markup=False))
