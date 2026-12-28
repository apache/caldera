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


class PluginSchema(ma.Schema):
    """A plugin as JSON. What it does now and at the next start (state, live, enabled_next_start) is only shown. Loading gives a Plugin."""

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
    """A plugin of the server: what its hook.py says about it, whether it is on, and what can be changed while the server runs."""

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
        """What a user sees of the plugin: 'on', 'off', 'failed' or 'needs_restart'.

        'needs_restart' means that a change has left something behind, or that the plugin will not be at the next start what it is now.
        """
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
        """True if the plugin will be on after the next start: the setting `plugins` names it, or it is magma."""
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
        """Import hook.py of the plugin, and take the description, address, access and `live` line from it. Its enable hook is not called.

        :return: True, or False after an error, which is logged
        """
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
        """Turn the plugin on by calling the enable hook of its hook.py. An error is logged and kept in `error`, and the plugin is off then.

        :param services: the services of the server by name, for the hook
        """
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

    def fail(self, error: BaseException) -> None:
        """Count the plugin as off, and keep error as the reason, which the server log and a red user can see."""
        self.error = '%s: %s' % (type(error).__name__, error)
        self.enabled = False

    async def destroy(self, services):
        """Call the destroy hook of the plugin, if it is on and has one, so that it can end its work when the server stops. Errors reach the caller.

        :param services: the services of the server by name, for the hook
        """
        if self.enabled:
            destroyable = self.get_hook('destroy')
            if destroyable:
                await destroyable(services)

    def get_hook(self, name: str):
        """Get the function of this name from hook.py, such as 'destroy'. None if there is none, or if hook.py cannot be imported."""
        return getattr(self._load_module(), name, None)

    async def expand(self, services):
        """Call the expansion hook of the plugin, if it is on and has one. At the start of the server this comes after the data was loaded.

        An error is logged and kept in `error`.

        :param services: the services of the server by name, for the hook
        """
        try:
            if self.enabled:
                expansion = self.get_hook('expansion')
                if expansion:
                    await expansion(services)
        except Exception as e:
            self.error = '%s: %s' % (type(e).__name__, e)
            self._log_error('expanding', e)

    def _load_module(self):
        """Import the hook.py of the plugin. Returns the module, or None after an error, which goes to the log."""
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
        """Write an error of this plugin to the log: action is what was done, for example 'loading', error is the exception."""
        # The server's log reads square brackets as formatting, and the text of an error can hold anything
        logging.error('Error %s plugin=%s, %s' % (action, self.name, error), extra=dict(markup=False))
