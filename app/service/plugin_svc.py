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
import ast
import asyncio
import functools
import glob
import importlib
import importlib.util
import inspect
import os
import pickle
import sys
import warnings
from collections import deque

import yaml
from aiohttp import web

from app.objects.c_plugin import Plugin
from app.service.interfaces.i_plugin_svc import PluginServiceInterface
from app.utility.base_service import BaseService
from app.utility.config_util import write_config_file
from app.utility.older_interface import name_uses
from app.utility.time_limit import run_with_limit

CONTAINERS = (dict, list, tuple, set, frozenset, deque)
STORES = ('ram', 'fact_ram', 'report')  # attributes of services that hold what users and agents stored, not code


class PluginChangeError(Exception):
    """A plugin was not changed as asked. `details` is for the red user who asked."""

    def __init__(self, message, **details):
        """Take the message for the log and the user, and as details what else the answer has, such as `plugin` or `reasons`."""
        super().__init__(message)
        self.details = details


class PluginChangeRefused(PluginChangeError):
    """Nothing was touched."""


class PluginChangeFailed(PluginChangeError):
    """The change was tried and undone as far as possible. The state of the plugin says what is left."""


def plugin_of(thing):
    """Name of the plugin whose code this object, class, function, module or dotted name comes from, else None."""
    if isinstance(thing, functools.partial):
        thing = thing.func
    if isinstance(thing, str):
        names = [thing]
    elif inspect.ismodule(thing):
        names = [thing.__name__]
    else:
        names = [getattr(thing, '__module__', None), type(thing).__module__, type(getattr(thing, '__self__', None)).__module__]
    for name in names:
        parts = name.split('.') if isinstance(name, str) else []
        if len(parts) > 1 and parts[0] == 'plugins':
            return parts[1]


class PluginService(PluginServiceInterface, BaseService):
    """Turns plugins on and off and reloads them while the server runs, one change at a time."""

    HOOK_LIMIT = 60  # seconds for one hook of a plugin
    GRACE = 5  # seconds for running code to end by itself, and again after it was cancelled
    SHUTDOWN_WAIT = 5  # Docker gives a container 10 seconds to stop, and the state has to be saved in that time

    def __init__(self, config_path: str = None):
        """Start without a running change. Create this service after the others of core, because it takes all that exist now for core services.

        :param config_path: settings file that keeps the list of enabled plugins
        """
        self.log = self.add_service('plugin_svc', self)
        self._config_path = config_path
        self._named_at_start = frozenset(self.get_config('plugins') or ())  # what the settings file asked for
        self._core_services = tuple(self.get_services())  # so create this one after the other services of core
        self._lock = asyncio.Lock()
        self._changing = None  # the plugin that is changing
        self._task = None  # the change that is running; asyncio itself does not keep it alive
        self._closing = False
        self._saved = True  # False while the settings file does not hold the choices made

    async def switch(self, plugin: Plugin, enabled: bool) -> dict:
        """Turn a plugin on or off while the server runs, and save the choice for the next start. PluginServiceInterface says what a plugin has to do for this.

        :param plugin: the Plugin
        :param enabled: True to turn it on, False to turn it off
        :return: dictionary with `saved`, `reasons` why a restart is needed or a file was not loaded, and `not_loaded` if objects were left out
        :raises PluginChangeRefused: nothing was changed
        :raises PluginChangeFailed: the change was tried and undone as far as possible
        """
        not_loaded = await self._one_at_a_time(plugin, functools.partial(self._switch, plugin, enabled))
        return self._result(plugin, not_loaded, plugin.broken_files if enabled else ())

    async def reload(self, plugin: Plugin) -> dict:
        """Turn a plugin off and on again with the code that is on disk now.

        :param plugin: the Plugin
        :return: dictionary as from switch()
        :raises PluginChangeRefused: nothing was changed
        :raises PluginChangeFailed: the change was tried and undone as far as possible
        """
        not_loaded = await self._one_at_a_time(plugin, functools.partial(self._reload, plugin))
        return self._result(plugin, not_loaded, plugin.broken_files)

    def _result(self, plugin, not_loaded, broken_files):
        """Put together what a user is told after a change of a plugin.

        :param plugin: Plugin that was changed
        :param not_loaded: names of its objects that core did not take, or None
        :param broken_files: its files that could not be loaded, with the reasons
        :return: mapping with `saved` (the settings file has the choice), `reasons` (what is open), and `not_loaded` if there is something
        """
        return dict(saved=self._saved, reasons=[*self._restart_reasons(plugin), *broken_files], **(dict(not_loaded=not_loaded) if not_loaded else {}))

    async def close(self) -> None:
        """Refuse further changes, and wait up to SHUTDOWN_WAIT seconds for one that is running. The app service calls this when the server stops."""
        self._closing = True
        try:
            await asyncio.wait_for(self._lock.acquire(), self.SHUTDOWN_WAIT)
        except asyncio.TimeoutError:
            self.log.warning('Shutting down while plugin=%s is still changing', self._changing and self._changing.name)

    async def _one_at_a_time(self, plugin, change):
        """Run a change of a plugin, unless another one is running. It goes on to its end even if the caller is cancelled.

        :param plugin: Plugin to change; it is marked as changing meanwhile
        :param change: coroutine function without arguments that does the change
        :return: what change returns
        :raises PluginChangeRefused: the server is stopping, another change is running, or the plugin is still starting
        :raises PluginChangeFailed: the change stopped half-way because of an error
        :raises PluginChangeError: change itself has raised it
        """
        if self._closing:
            raise PluginChangeRefused('Caldera is shutting down', plugin=plugin.name)
        if self._lock.locked():
            raise PluginChangeRefused('Another plugin change is running',
                                      **(dict(plugin=self._changing.name) if self._red_may_see(self._changing) else {}))
        if plugin.changing:
            raise PluginChangeRefused('The plugin is still starting', plugin=plugin.name)
        await self._lock.acquire()  # it is free, so this does not wait
        self._changing, plugin.changing = plugin, True

        async def run():
            """Run the change and free the lock at the end. An error that is no PluginChangeError marks the plugin as needing a restart."""
            try:
                return await change()
            except PluginChangeError:
                raise
            except Exception as e:  # nobody knows how far it came
                self.log.error('Error changing plugin=%s' % plugin.name, exc_info=True, extra=dict(markup=False))
                plugin.leftovers = ['the change stopped half-way: %s: %s' % (type(e).__name__, e)]
                raise PluginChangeFailed('The change stopped half-way', reasons=[*plugin.leftovers, *plugin.broken_files])
            finally:
                self._changing, self._task, plugin.changing = None, None, False
                self._lock.release()
        # A task of the server, so that a browser that goes away does not stop the change half-way
        self._task = task = asyncio.create_task(run())
        return await asyncio.shield(task)

    async def _switch(self, plugin, enabled):
        """Turn a plugin on or off now if it can do that while the server runs, and save the choice for the next start either way.

        :param plugin: Plugin to switch
        :param enabled: True to turn it on, False to turn it off
        :return: names of its objects that core did not take; None if it was not turned on now
        :raises PluginChangeRefused: a rule or something that uses the plugin does not allow it; nothing has changed
        :raises PluginChangeFailed: the plugin did not start; the choice is not saved
        """
        if enabled:
            self._refuse_for(self._needs_someone_at_the_server(plugin), 'The plugin cannot be turned on from a web page')
        else:
            self._refuse_for(self._must_stay_on(plugin), 'The plugin must stay on')
        not_loaded = None
        if enabled and not plugin.enabled and 'on' in plugin.live and 'on' in self._supports_on_disk(plugin):
            not_loaded = await self._turn_on(plugin)
        elif not enabled and (plugin.enabled or plugin.started) and 'off' in plugin.live:
            self._refuse_for(self._in_use(plugin), 'The plugin is in use')
            plugin.leftovers = await self._stop(plugin)
        plugin.error = None
        self._save_choice(plugin, enabled)
        return not_loaded

    async def _reload(self, plugin):
        """Stop a plugin and start it with the code that is on disk now. If that does not start, the old code runs again.

        :param plugin: Plugin to reload
        :return: names of its objects that core did not take; None if stopping it left something behind, so that it was not started
        :raises PluginChangeRefused: the plugin cannot be reloaded now; nothing has changed
        :raises PluginChangeFailed: the new code did not start; the message says if the old code runs again
        """
        if not plugin.enabled:
            self._refuse_for(['it is not on'], 'The plugin cannot be reloaded')
        if 'reload' not in plugin.live:
            self._refuse_for([self._why_not_live(plugin, 'reloaded')], 'The plugin cannot be reloaded')
        self._refuse_for(self._must_stay_on(plugin), 'The plugin must stay on')
        self._refuse_for(self._in_use(plugin), 'The plugin is in use')
        self._refuse_for(self._held_by_saved_state(plugin), 'The plugin cannot be reloaded')
        self._refuse_for(self._syntax_errors(self._source_files(plugin)), 'The new code has an error')
        if 'reload' not in self._supports_on_disk(plugin):
            self._refuse_for(['its code on disk does not say any more that it can be reloaded while Caldera runs'],
                             'The plugin cannot be reloaded')

        plugin.leftovers = await self._stop(plugin)
        if plugin.leftovers:
            return
        old_modules = self._take_modules(plugin)
        try:
            return await self._start(plugin)
        except PluginChangeFailed as new:
            self._put_modules(plugin, old_modules)
            if plugin.leftovers:
                raise
            try:
                await self._start(plugin)
            except PluginChangeFailed as old:
                plugin.leftovers = plugin.leftovers or ['its old code could not be started again']
                raise PluginChangeFailed('Neither the new nor the old code could be started',
                                         reasons=new.details['reasons'] + old.details['reasons'])
            raise PluginChangeFailed('The new code could not be started, so the old code runs again',
                                     reasons=list(dict.fromkeys([*new.details['reasons'], *plugin.broken_files])))

    async def _turn_on(self, plugin):
        """Start the plugin. When it can be reloaded, with the code that is on disk now."""
        read_again = 'reload' in plugin.live
        held = self._held_by_saved_state(plugin) if read_again else []
        if held:
            read_again = False
            self.log.warning('Starting plugin=%s with the code that was read before: %s' % (plugin.name, held[0]),
                             extra=dict(markup=False))
        if read_again:
            self._refuse_for(self._syntax_errors(self._source_files(plugin)), 'The new code has an error')
        if plugin.started:  # it failed while the server started, and nobody has cleaned up after it
            plugin.leftovers = self._replaced_core_services(plugin) or await self._stop(plugin)
            if plugin.leftovers:
                return
        if not read_again:
            return await self._start(plugin)
        old_modules = self._take_modules(plugin)
        try:
            return await self._start(plugin)
        except PluginChangeFailed:
            self._put_modules(plugin, old_modules)
            raise

    async def _start(self, plugin):
        """Start the plugin, or raise PluginChangeFailed after undoing everything. Returns which of its objects core did not
        take, because something that a red user cannot see has their id."""
        app_svc, data_svc, file_svc = (self.get_service(name) for name in ('app_svc', 'data_svc', 'file_svc'))
        await self._detach(plugin)  # such as objects of it that the saved state has brought back
        self._remove_services(plugin)
        shared = (self.get_services(), file_svc.special_payloads, file_svc.packers)
        before = [dict(table) for table in shared]
        application = web.Application()

        async def enable(services):
            """Import hook.py of the plugin and run its enable hook with services, all services by name.

            :raises PluginChangeFailed: hook.py lacks a description or address, or does not say that the plugin can be turned on while the server runs
            """
            if 'plugins.%s.hook' % plugin.name not in sys.modules and 'on' not in self._supports_on_disk(plugin):
                raise PluginChangeFailed('its code on disk was replaced and does not say any more that it can be turned on '
                                         'while Caldera runs')  # what ran before may have taken a minute to end
            importlib.import_module('plugins.%s.hook' % plugin.name)  # Plugin only logs what goes wrong here
            if not plugin.load_plugin():
                raise PluginChangeFailed('its hook.py has no description or no address')
            if 'on' not in plugin.supports:  # only now the code has run and can have changed what the file says
                raise PluginChangeFailed('its code does not say that it can be turned on while Caldera runs')
            await plugin.enable(services)
            if plugin.enabled:
                await name_uses(plugin.name)

        async def run(hook):
            """Run a hook of the plugin and check what it did.

            :param hook: coroutine function that takes all services by name
            :raises PluginChangeFailed: the plugin has noted an error, or it replaced a service, special payload or packer that was there before
            """
            await self._run_hook(hook, application)
            if plugin.error:
                raise PluginChangeFailed(plugin.error)
            replaced = [str(k) for table, old in zip(shared, before) for k in old if table.get(k) is not old[k]]
            if replaced:
                raise PluginChangeFailed('it replaces what is already there: %s' % ', '.join(replaced))

        try:
            await run(enable)
            kept = await data_svc.load_plugin_data(plugin)
            taken = [obj for obj in kept if getattr(obj, 'plugin', None)]
            if taken:
                plugins = {p.name: p for p in data_svc.ram['plugins']}
                raise PluginChangeFailed('it replaces what is already there: %s' % ', '.join(sorted({
                    '%s "%s" belongs to plugin "%s"' % (type(obj).__name__.lower(), obj.name, obj.plugin)
                    if self._red_may_see(obj, plugins.get(obj.plugin)) else 'something that you cannot see' for obj in taken})))
            not_loaded = sorted('%s "%s"' % (type(obj).__name__.lower(), obj.unique) for obj in kept if not self._red_may_see(obj))
            for name in not_loaded:
                self.log.warning('Plugin=%s: its %s is not loaded, something else has this id' % (plugin.name, name), extra=dict(markup=False))
            await run(plugin.expand)
            await data_svc.create_or_update_everything_adversary()
            app_svc.use_plugin_templates(plugin.name, True)
            await run_with_limit(functools.partial(app_svc.plugin_routes.swap, plugin.name, application),
                                 self.HOOK_LIMIT, self.GRACE)
            return not_loaded
        except Exception as e:
            broken_files = plugin.broken_files  # _stop() forgets them
            reason = ('; '.join([str(e), *e.details.get('reasons', ())]) if isinstance(e, PluginChangeError)
                      else '%s: %s' % (type(e).__name__, e))
            self.log.error('Error starting plugin=%s, %s' % (plugin.name, reason), extra=dict(markup=False))
            for table, old in zip(shared, before):
                table.update(old)
            plugin.leftovers = await self._stop(plugin, undo=True)
            for table, old in zip(shared, before):
                for key in [k for k, value in table.items() if k not in old and plugin_of(value) is None]:
                    del table[key]
            plugin.error = reason
            raise PluginChangeFailed('The plugin could not be started', reasons=[reason, *plugin.leftovers, *broken_files])

    async def _stop(self, plugin, undo=False):
        """Take the plugin away. Returns what is left behind; only a restart removes that.

        :param undo: the plugin did not start, so no operation goes on with values that this start has brought
        """
        app_svc, leftovers, started = self.get_service('app_svc'), [], plugin.enabled or plugin.started
        application = app_svc.plugin_routes.application(plugin.name) or web.Application()
        # No other task runs from the check "in use" until swap() has taken the pages away and starts to wait
        await self._detach(plugin, undo)
        plugin.enabled, plugin.started, plugin.error = False, False, None
        left = await app_svc.plugin_routes.swap(plugin.name)
        if left:
            leftovers.append('%d of its requests did not end' % left)
        app_svc.use_plugin_templates(plugin.name, False)
        destroy = plugin.get_hook('destroy') if started else None  # else its code has not been allowed to run
        if destroy:
            try:
                await self._run_hook(destroy, application)
            except Exception as e:
                leftovers.append('its destroy hook failed: %s: %s' % (type(e).__name__, e))
        self._remove_services(plugin)  # only now, because destroy and the last requests may need them
        left = await self._end_tasks(plugin)
        if left:
            leftovers.append('%d of its background tasks did not end' % left)
        await self._detach(plugin, undo)  # what its last requests and tasks have added
        leftovers += ['core still holds its code in %s' % place for place in self._places_with_its_code(plugin)]
        for leftover in leftovers:
            self.log.warning('Left behind by plugin=%s: %s' % (plugin.name, leftover), extra=dict(markup=False))
        return leftovers

    async def _run_hook(self, hook, application):
        """Run a hook of a plugin with a time limit of HOOK_LIMIT seconds. An error of the hook goes on to the caller.

        :param hook: coroutine function that takes all services by name
        :param application: web.Application that gets the routes the hook adds
        :raises TimeLimitExceeded: the hook did not end in time
        """
        run = functools.partial(self.get_service('app_svc').run_plugin_hook, hook, application)
        await run_with_limit(run, self.HOOK_LIMIT, self.GRACE)

    async def _detach(self, plugin, undo=False):
        """Take away what core holds of the plugin, apart from its pages and services. Does not wait."""
        data_svc, file_svc = self.get_service('data_svc'), self.get_service('file_svc')
        await data_svc.remove_plugin_data(plugin, undo)
        lists = [data_svc.ram['obfuscators'], data_svc.ram['data_encoders'], self.get_service('event_svc').global_listeners]
        lists += [c.handler.handles for c in self.get_service('contact_svc').contacts if hasattr(getattr(c, 'handler', None), 'handles')]
        for entries in lists:
            entries[:] = [entry for entry in entries if plugin.name not in self._owners(entry)]
        requirements = self.get_service('planning_svc')._cached_requirement_modules
        for table in (file_svc.special_payloads, file_svc.packers, requirements):
            for key in [k for k, value in table.items() if plugin_of(value) == plugin.name]:
                del table[key]
        await data_svc.create_or_update_everything_adversary()

    @staticmethod
    def _owners(entry):
        """Return the names of the plugins whose code an entry of a list in core uses; None is among them for code of core."""
        # An obfuscator names its code in `module`, a handler of the websocket contact holds it in `callback`
        return {plugin_of(entry), plugin_of(getattr(entry, 'module', None)), plugin_of(getattr(entry, 'callback', None))}

    def _remove_services(self, plugin):
        """Take the services that the plugin has registered out of the services of the server."""
        for name in [n for n, service in self.get_services().items() if plugin_of(service) == plugin.name]:
            self.remove_service(name)

    async def _end_tasks(self, plugin):
        """End the tasks that run code of the plugin. Returns how many did not end."""
        its_own, inside = self._tasks_of(plugin)
        for task in its_own:
            task.cancel()
        left = its_own | inside
        if left:
            _, left = await asyncio.wait(left, timeout=self.GRACE)
        for task in left:
            task.cancel()
        if left:
            await asyncio.wait(left, timeout=self.GRACE)
        return len(set().union(*self._tasks_of(plugin)))  # looked up again, because a task that ends may start another one

    def _tasks_of(self, plugin):
        """Find the running tasks that are in code of the plugin.

        :param plugin: Plugin to look for
        :return: two sets: tasks that the plugin's own code began, and tasks of core or a library that are in its code now
        """
        its_own, inside = set(), set()
        for task in asyncio.all_tasks() - {asyncio.current_task()}:
            modules = self._modules_running(task)
            if modules and plugin_of(modules[0]) == plugin.name:
                its_own.add(task)
            elif plugin.name in map(plugin_of, modules):
                inside.add(task)  # a task of core or of a library that is in the plugin's code now, such as a download
        return its_own, inside

    @staticmethod
    def _frames_of(task):
        """The frames of the coroutines that the task is in, outermost first."""
        frames, coroutine = [], task.get_coro()
        while coroutine is not None:
            frame = getattr(coroutine, 'cr_frame', None) or getattr(coroutine, 'gi_frame', None)
            if frame:
                frames.append(frame)
            coroutine = getattr(coroutine, 'cr_await', None) or getattr(coroutine, 'gi_yieldfrom', None)
        return frames

    def _modules_running(self, task):
        """Names of the modules whose coroutines the task is in, outermost first."""
        return [frame.f_globals.get('__name__', '') for frame in self._frames_of(task)]

    def _places_with_its_code(self, plugin):
        """Where services, or the classes and modules of core, still point at code of the plugin."""
        todo = deque(self.get_services().items())
        for module_name, module in list(sys.modules.items()):
            if module_name.startswith('app.'):
                for name, value in list(vars(module).items()):
                    if isinstance(value, CONTAINERS):
                        todo.append((name, value))
                    elif inspect.isclass(value) and value.__module__ == module_name:
                        todo.extend(('%s.%s' % (name, k), v) for k, v in list(vars(value).items()) if isinstance(v, CONTAINERS))
        places, seen = [], set()
        while todo:
            place, thing = todo.popleft()
            if id(thing) in seen:
                continue
            seen.add(id(thing))
            if plugin_of(thing) == plugin.name:
                places.append(place)
            elif isinstance(thing, dict):
                todo.extend((place, value) for value in list(thing.values()))
            elif isinstance(thing, CONTAINERS):
                todo.extend((place, value) for value in list(thing))
            elif type(thing).__module__.startswith(('app.', 'plugins.')) and hasattr(thing, '__dict__'):
                todo.extend(('%s.%s' % (place, k), v) for k, v in list(vars(thing).items()) if k not in STORES)
        return sorted(set(places))

    @staticmethod
    def _refuse_for(reasons, message):
        """Raise PluginChangeRefused with the message and the reasons if there are any reasons; else do nothing."""
        if reasons:
            raise PluginChangeRefused(message, reasons=list(reasons))

    def _must_stay_on(self, plugin):
        """Return the reasons why the plugin may not be turned off or reloaded: it is the web interface, or logins need it. None if there are none."""
        if plugin.name == 'magma':
            return ['it is the web interface itself']
        if plugin_of(self.get_config('auth.login.handler.module')) == plugin.name:
            return ['logins go through it (setting auth.login.handler.module)']

    def _needs_someone_at_the_server(self, plugin):
        """A plugin may download, install or run software when it starts, unless its `live` line promises that it does not."""
        if plugin.name in self._named_at_start or plugin.enabled_next_start or 'on' in self._supports_on_disk(plugin):
            return []
        return ['its start may download, install or run software. Someone at the server has to stop Caldera, add it to '
                '`plugins` in the settings file, and then start Caldera']

    def _supports_on_disk(self, plugin):
        """What the `live` line in its hook.py promises now. The file is read, not run: nothing in it may run without that
        promise. So only one plain line counts, and none when `live` is set in a second place or worked out."""
        path = 'plugins/%s/hook.py' % plugin.name
        self._refuse_for(self._syntax_errors([path]), 'The new code has an error')
        try:
            with open(path, 'rb') as source, warnings.catch_warnings():
                warnings.simplefilter('ignore')
                tree = ast.parse(source.read(), path)
            changed = [n for n in ast.walk(tree) if isinstance(n, ast.Name) and n.id == 'live' and not isinstance(n.ctx, ast.Load)]
            lines = [n.value for n in tree.body if isinstance(n, ast.Assign) and len(n.targets) == 1 and n.targets == changed]
            return Plugin.read_live(ast.literal_eval(lines[0])) if lines else ()
        except (ValueError, TypeError):  # it is worked out, or cannot be a value at all
            return ()
        except (OSError, SyntaxError):  # replaced since the look at its syntax
            return ()

    def _red_may_see(self, *objects):
        """Only a red user may change a plugin, so an answer names nothing that belongs to the other team."""
        return all(obj is None or obj.access in (self.Access.APP, self.Access.RED) for obj in objects)

    def _in_use(self, plugin):
        """Why the plugin cannot be turned off now. Does not wait, so nothing can start between this and _stop()."""
        ram, name, reasons, unseen = self.get_service('data_svc').ram, plugin.name, set(), set()
        abilities = {a.ability_id: a for a in ram['abilities']}
        plugins = {p.name: p for p in ram['plugins']}
        objectives = {o.id: o for o in ram['objectives']}
        obfuscators = {o.name: plugin_of(o.module) for o in ram['obfuscators']}
        serves = self._payloads_of(plugin)

        def add(reason, *named):
            """File the reason why the plugin is in use, but only as something unseen if a red user may not see one of the named objects."""
            (reasons if self._red_may_see(*named) else unseen).add(reason)

        def runs_its_code(ability):
            """True if the ability comes from the plugin, or if the code of the plugin checks its requirements or parses its output."""
            return name in {ability.plugin, *(plugin_of(r.module) for r in ability.requirements or ()),
                            *(plugin_of(p.module) for e in ability.executors for p in e.parsers or ())}

        def needs(ability):
            """True if the ability runs code of the plugin or uses one of its payloads. False for None, an ability that does not exist."""
            return ability is not None and (runs_its_code(ability) or any(serves(p) for e in ability.executors for p in e.payloads))

        def waits(link):
            """True if the command of the link has not finished and was not discarded or held back."""
            return not link.finish and not link.can_ignore()

        def is_over(operation):
            """One that a plugin made and core never ran gets no finish time when a user ends it. One that core runs may still
            clean up when its state says that it has ended."""
            ended = operation.state in (operation.States.FINISHED.value, operation.States.OUT_OF_TIME.value)
            return operation.finish or ended and not any(map(waits, operation.chain)) and not any(
                frame.f_locals.get('self') is operation for task in asyncio.all_tasks() for frame in self._frames_of(task))

        def check_links(links, label, *named):
            """Add a reason for each link of links that still waits and needs the plugin.

            :param links: links of an operation or an agent
            :param label: words that name this operation or agent in the reason
            :param named: objects that the reason tells about, see add()
            """
            for link in links:
                ability, payloads = link.ability, link.executor.payloads if link.executor else ()  # a stored link may lack both
                if waits(link) and (needs(ability) or any(map(serves, payloads))):
                    add('%s: waiting step "%s"' % (label, ability.name if ability else link.id), *named, ability,
                        abilities.get(ability.ability_id if ability else None))

        def check(operation, label, *named):
            """Add a reason for each part of an operation that needs the plugin: planner, obfuscator, abilities, objective and waiting links.

            :param operation: Operation that is not over, or the one that a schedule starts
            :param label: words that name the operation or schedule in the reason
            :param named: objects that the reason tells about, see add()
            """
            planner = operation.planner
            if planner and name in (planner.plugin, plugin_of(planner.module)):
                add('%s: planner "%s"' % (label, planner.name), *named, planner)
            if obfuscators.get(operation.obfuscator) == name:
                add('%s: obfuscator "%s"' % (label, operation.obfuscator), *named)
            for ability in map(abilities.get, operation.adversary.ability_ids if operation.adversary else ()):
                if needs(ability):
                    add('%s: ability "%s"' % (label, ability.name), *named, ability)
            objective = objectives.get(operation.adversary.objective) if operation.adversary and not operation.objective else None
            if getattr(objective, 'plugin', None) == name:  # one that has started has its own copy
                add('%s: objective "%s"' % (label, objective.name), *named, objective)
            check_links(operation.chain, label, *named)

        for operation in ram['operations']:
            if not is_over(operation):
                check(operation, 'operation "%s"' % operation.name, operation)
        for schedule in ram['schedules']:
            check(schedule.task, 'schedule "%s"' % schedule.task.name, schedule, schedule.task)
        for agent in ram['agents']:
            check_links(agent.links, 'agent %s' % agent.paw, agent)

        others = {p.name for p in ram['plugins'] if p.enabled} - {name}
        for ability in ram['abilities']:
            if ability.plugin in others and runs_its_code(ability):
                add('plugin "%s": its abilities use code of it' % ability.plugin, plugins[ability.plugin])
        for planner in ram['planners']:
            if planner.plugin in others and plugin_of(planner.module) == name:
                add('plugin "%s": its planners use code of it' % planner.plugin, plugins[planner.plugin])
        for module_name, module in list(sys.modules.items()):
            if plugin_of(module_name) in others and any(
                    plugin_of(value) == name for value in list(vars(module).values())
                    if inspect.isclass(value) or inspect.isfunction(value) or inspect.ismodule(value)):
                add('plugin "%s" uses code of it' % plugin_of(module_name), plugins[plugin_of(module_name)])
        reasons.update(self._replaced_core_services(plugin))
        if unseen:  # somebody at the server can find out more
            self.log.info('In use: plugin=%s, %s' % (name, '; '.join(sorted(unseen))), extra=dict(markup=False))
            reasons.add('something that you cannot see uses it')
        return sorted(reasons)

    def _payloads_of(self, plugin):
        """A function that tells whether a payload would come from this plugin. It looks where file_svc.get_file() does."""
        file_svc, name = self.get_service('file_svc'), plugin.name
        files = {f for sub in ('', 'data') for _, _, found in os.walk(os.path.join('plugins', name, sub, 'payloads')) for f in found}
        noted = self.get_service('data_svc')._plugin_payload_functions.get(name, {})  # its payload settings can name a function of anyone
        special = {key for key, function in file_svc.special_payloads.items() if plugin_of(function) == name or noted.get(key) is function}
        endings = tuple(key for key in special if key.startswith('.'))
        packers = {key for key, packer in file_svc.packers.items() if plugin_of(packer) == name}

        def entries(config):
            """Return the (name, ID) pairs of the payloads that have an ID in the payload settings config."""
            return [(key, entry['id']) for section in ('standard_payloads', 'special_payloads')
                    for key, entry in (config.get(section) or {}).items() if isinstance(entry, dict) and entry.get('id')]
        known = entries(self.get_config(name='payloads') or {})
        own_ids = {number for _, number in entries(self.get_service('data_svc')._plugin_payloads.get(name, {}))}

        def serves(payload):
            """True if a payload would come from the plugin. payload is a file name or a payload ID, with or without `packer:` before it."""
            packer, _, payload = str(payload).rpartition(':')
            names = {payload, *(key for key, number in known if number == payload)}
            return (packer in packers or payload in own_ids or bool(endings) and payload.endswith(endings)
                    or any(n in special or n in files or file_svc.add_xored_extension(n) in files for n in names))
        return serves

    def _replaced_core_services(self, plugin):
        """Return a reason for each service of core that a service of the plugin has replaced."""
        return ['it replaced the core service "%s"' % name for name in self._core_services
                if plugin_of(self.get_service(name)) == plugin.name]

    def _held_by_saved_state(self, plugin):
        """Classes and functions of the plugin in the saved state. After a reload nothing could be saved any more."""
        data_svc, found = self.get_service('data_svc'), set()

        def stays(kind, obj):  # false for what _detach() takes out of the saved state
            """False for what _detach() takes out of the saved state: objects of the plugin, and its data encoders.

            :param kind: name of the list in data_svc.ram that has the object
            :param obj: object to check
            """
            return getattr(obj, 'plugin', None) != plugin.name and (kind != 'data_encoders' or plugin_of(obj) != plugin.name)

        saved = [[obj for obj in objects if stays(kind, obj)] for kind, objects in data_svc.ram.items() if kind not in data_svc.NOT_SAVED]
        saved.append(vars(self.get_service('knowledge_svc')))

        class Finder(pickle.Pickler):
            """Pickler that adds to `found` each class and function of the plugin that the pickled objects refer to."""

            def reducer_override(self, obj):
                """Note obj if it is a class or function of the plugin. pickle calls this for objects; the answer lets it go on as usual."""
                if (inspect.isclass(obj) or inspect.isfunction(obj)) and plugin_of(obj) == plugin.name:
                    found.add(obj.__qualname__)
                return NotImplemented

        try:
            with open(os.devnull, 'wb') as nowhere:
                Finder(nowhere).dump(saved)
        except Exception as e:
            return ['the state of the server cannot be saved: %s: %s' % (type(e).__name__, e)]
        return ['the saved state holds its %s' % name for name in sorted(found)]

    @staticmethod
    def _source_files(plugin):
        """Return the paths of the Python files of the plugin: those directly in its folder and all below its app folder."""
        return [*glob.iglob('plugins/%s/*.py' % plugin.name), *glob.iglob('plugins/%s/app/**/*.py' % plugin.name, recursive=True)]

    @staticmethod
    def _syntax_errors(paths):
        """Compile files without running them.

        :param paths: Python files to check
        :return: a text for each file that has an error or cannot be read, with its path and the reason
        """
        errors = []
        for path in paths:
            try:
                with open(path, 'rb') as source, warnings.catch_warnings():
                    warnings.simplefilter('ignore')
                    compile(source.read(), path, 'exec', dont_inherit=True)
            except SyntaxError as e:
                errors.append('%s, line %s: %s' % (path, e.lineno, e.msg))
            except (OSError, ValueError) as e:
                errors.append('%s: %s' % (path, e))
        return errors

    def _take_modules(self, plugin):
        """Forget the imported code of the plugin, so that the next import reads its files. Returns the old modules."""
        package = 'plugins.%s' % plugin.name
        old = {name: module for name, module in list(sys.modules.items()) if name == package or name.startswith(package + '.')}
        for name in old:
            del sys.modules[name]
        for path in self._source_files(plugin):  # Python takes a file of the same size and second for unchanged
            try:
                os.remove(importlib.util.cache_from_source(path))
            except OSError:
                pass
        importlib.invalidate_caches()
        return old

    def _put_modules(self, plugin, old):
        """Bring back the modules that _take_modules() has removed, in place of what was imported since then.

        :param plugin: Plugin whose modules they are; it reads its description, address and access from them again
        :param old: modules by name, as _take_modules() has returned them
        """
        package = 'plugins.%s' % plugin.name
        for name in [n for n in list(sys.modules) if n == package or n.startswith(package + '.')]:
            del sys.modules[name]
        sys.modules.update(old)
        if package in old:
            setattr(sys.modules['plugins'], plugin.name, old[package])
            plugin.load_plugin()

    def _why_not_live(self, plugin, change):
        """Say why a plugin cannot be changed while the server runs.

        :param plugin: Plugin that somebody wants to change
        :param change: the change as a word for the text: `turned on`, `turned off` or `reloaded`
        :return: one reason: something is left behind, the setting forbids it, or the plugin does not say that it can
        """
        if plugin.leftovers:
            return 'an earlier change left something behind: %s' % '; '.join(plugin.leftovers)
        if self.get_config('plugins.live.enabled') not in (None, True):
            return 'changes while Caldera runs are turned off by the setting plugins.live.enabled'
        return 'the plugin does not say that it can be %s while Caldera runs' % change

    def _restart_reasons(self, plugin):
        """Return the reasons why the plugin needs a restart of the server; an empty list if it does not."""
        if plugin.leftovers:
            return list(plugin.leftovers)
        if plugin.state == 'needs_restart':
            return [self._why_not_live(plugin, 'turned on' if plugin.enabled_next_start else 'turned off')]
        return []

    def _save_choice(self, plugin, enabled):
        """Note in the settings whether the plugin is enabled at the next start, and write the list of plugins to the settings file.

        If the file cannot be written, the log says so, and the next choice tries it again.
        """
        names = list(self.get_config('plugins') or ())
        if plugin.enabled_next_start != enabled:
            names = [name for name in names if name != plugin.name] + ([plugin.name] if enabled else [])
            self.set_config(name='main', prop='plugins', value=names)
        elif self._saved:
            return
        try:
            self._write_plugins(names)
            self._saved = True
        except Exception as e:
            self._saved = False
            self.log.warning('Could not write the list of enabled plugins to %s: %s' % (self._config_path, e), extra=dict(markup=False))

    def _write_plugins(self, names):
        """Change only the list of plugins in the settings file. The file is whole at every moment."""
        settings = self.strip_yml(self._config_path)[0]
        settings['plugins'] = names
        write_config_file(self._config_path, yaml.dump(settings))
