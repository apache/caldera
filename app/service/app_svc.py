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

import asyncio
import copy
import glob
import hashlib
import json
import os
import re
import time
import uuid
from collections import namedtuple
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, time as dt_time, timedelta, timezone
from importlib import import_module
from itertools import islice

import aiohttp_jinja2
import jinja2
import yaml
from aiohttp import web
import croniter

from app.objects.c_agent import Agent
from app.objects.c_plugin import Plugin
from app.service.data_svc import COMMANDS_GIVEN, SERVED_AGENTS
from app.service.interfaces.i_app_svc import AppServiceInterface
from app.utility.background_task import run_in_background
from app.utility.base_service import BaseService
from app.utility.config_util import put_in_place, write_config_file
from app.utility.older_interface import name_uses
from app.utility.plugin_routes import PluginRoutes

# The web application of the plugin whose hook is running in the current task
_plugin_application = ContextVar('plugin_application', default=None)

Error = namedtuple('Error', ['name', 'msg', 'optional'])

PLUGIN_STOP_TIMEOUT = 5  # seconds that each plugin gets to stop
SERVED_AT_ONCE = 100  # agents that one record of SERVED_AGENTS has at most
MAGMA_DIST = 'plugins/magma/dist'


class AppService(AppServiceInterface, BaseService):
    """Looks after the server as a whole: plugins and contacts, the scheduler, operations that go on after a restart, the saved state and the shutdown.

    server.py creates it and starts its loops. Other code gets it with get_service('app_svc').
    """

    @property
    def errors(self):
        return [dict(e._asdict()) for e in self._errors]

    @property
    def application(self):
        """Where to register routes: the plugin's own application while a plugin hook runs, else the root application."""
        application = _plugin_application.get()
        return self._application if application is None else application

    def __init__(self, application):
        """Register as app_svc and start with no plugins loaded and no saved state.

        :param application: the root web application, which gets the routes of the plugins; None to run without one
        """
        self._application = application
        self.plugin_routes = PluginRoutes()
        if application is not None:
            application.router.register_resource(self.plugin_routes)
        self.log = self.add_service('app_svc', self)
        self._errors = []
        self._saved_all = True  # until a part of the state cannot be saved when the server stops
        self._loaded_plugins = []  # all plugins that were loaded, including disabled ones
        self._plugin_applications = {}  # filled by the enable hook of a plugin, not yet served
        self._plugin_templates = []  # names of the plugins whose templates folder is in use
        self._expansions_loaded = False
        self._keeps_state = False  # not before the saved state is loaded: saving would lose the rest of it
        self._gives_commands = True  # until the state is saved for the last time: the next start would not know of a later command
        self._commands_given = False  # since the state was saved
        self._served = {}  # the agents that got commands of their own since then, but are not yet in SERVED_AGENTS -> the ids of the commands
        self._note_failed = False  # the last time that it was to be written in COMMANDS_GIVEN or SERVED_AGENTS
        self._served_before = set()  # the agents that got some before the server ended without saving, and have not come back

    async def start_sniffer_untrusted_agents(self):
        """Trust an agent no more once it has been silent for too long. This looks again and again as long as the server runs, and logs a search that fails.

        The time between two searches follows from the setting untrusted_timer of the agents and from the moment when the next agent can be overdue.
        """
        next_check = self.get_seconds('untrusted_timer', name='agents')
        while True:
            await asyncio.sleep(next_check + 1)
            try:
                next_check = await self._find_silent_agents()
            except Exception as e:  # must not end the search for good
                self.log.error('The search for agents that have gone silent failed, it goes on: %r' % e, exc_info=True)
            await asyncio.sleep(15)

    async def _find_silent_agents(self) -> float:
        """Trust no agent any more that has been silent for too long -> the seconds until the next one can be"""
        next_check = untrusted_timer = self.get_seconds('untrusted_timer', name='agents')
        for a, last_seen in await self._get_trusted_agents():
            try:
                silence_time = (datetime.now(timezone.utc) - last_seen).total_seconds()
                if silence_time > (untrusted_timer + int(a.sleep_max)):
                    self.log.debug('Agent (%s) now untrusted. Last seen %s sec ago' % (a.paw, int(silence_time)))
                    a.trusted = False
                    await self.update_operations_with_untrusted_agent(a)
                else:
                    next_check = min(next_check, untrusted_timer - silence_time)
            except Exception as e:  # must not keep the search from the other agents
                self.log.error('Nobody knows whether agent %s has gone silent: %r' % (a.paw, e), exc_info=True)
        return next_check

    async def _get_trusted_agents(self):
        """The trusted agents, each with the time of its last call. An operation keeps an agent that was deleted. It counts
        here like the others, because its program may still run: then it calls again soon, and the server has a new agent
        with the same paw. An agent of the other team that calls itself the same is not that program."""
        data_svc = self.get_service('data_svc')
        on_server = {agent.paw: agent for agent in await data_svc.locate('agents')}
        found = {id(agent): (agent, agent.last_trusted_seen) for agent in on_server.values() if agent.trusted}
        for op in await data_svc.locate('operations', match=dict(finish=None)):
            try:
                for agent in op.agents:
                    if agent.trusted and id(agent) not in found:
                        current = on_server.get(agent.paw)
                        if not current or current.access != agent.access:
                            current = agent
                        found[id(agent)] = (agent, max(agent.last_trusted_seen, current.last_trusted_seen))
            except Exception as e:  # must not keep the search from the other agents
                self.log.debug('Nobody looks for silent agents that only operation %s holds: %r' % (op.id, e))
        return list(found.values())

    async def update_operations_with_untrusted_agent(self, untrusted_agent):
        """Tell each unfinished operation that uses an agent with this paw that the agent is no longer trusted. An error in one operation is logged and does not stop the rest.

        :param untrusted_agent: the agent, with `trusted` set to False already
        """
        all_operations = await self.get_service('data_svc').locate('operations')
        for op in all_operations:
            try:
                if (not await op.is_finished()) and any(untrusted_agent.paw == agent.paw for agent in op.agents):
                    op.update_untrusted_agents(untrusted_agent)
            except Exception as e:  # must not keep it from the other operations: they are told only once
                self.log.error('The operation %s may go on with agent %s, which is not trusted any more: %r' % (
                    op.id, untrusted_agent.paw, e), exc_info=True)

    async def find_link(self, unique):
        operations = await self.get_service('data_svc').locate('operations')
        agents = await self.get_service('data_svc').locate('agents')
        return self._check_links_for_match(unique, [op.chain for op in operations] + [a.links for a in agents])

    async def find_op_with_link(self, link_id):
        """
        Retrieves the operation that a link_id belongs to. Will search currently running
        operations first.
        """
        operations = await self.get_service('data_svc').locate('operations', match=dict(state='running'))
        op = next((o for o in operations if o.has_link(link_id)), None)
        if not op:
            operations = await self.get_service('data_svc').locate('operations', match=dict())
            op = next((o for o in operations if o.has_link(link_id)), None)
        return op

    async def run_scheduler(self):
        """Start the operation of each schedule when its time has come. This looks once a minute as long as the server runs.

        What starts is a copy of the operation in the schedule: with a new id, the time in its name, and the adversary, planner and fact source as they are stored now.
        A schedule that cannot be run is logged and skipped. If the machine slept or its clock was set, what was due in between is not started.
        """
        interval = timedelta(seconds=60)
        look, began = self._read_clocks()
        while True:
            for s in await self.get_service('data_svc').locate('schedules'):
                try:
                    if isinstance(s.schedule, dt_time):
                        # a time of day in UTC, as versions before 5.1.0 stored it and the older API before 5.4.0:
                        # its text form is converted to cron below
                        s.schedule = s.schedule.strftime('%H:%M:%S.%f')
                    if not isinstance(s.schedule, str):
                        self.log.warning(f"The schedule {s.id} with the format `{s.schedule}` is incompatible with cron!")
                        continue
                    if not croniter.croniter.is_valid(s.cron):
                        match = re.match(r'^(\d{2}):(\d{2}):\d{2}\.\d{6}$', s.schedule)
                        if match:
                            s.utc_time, s.utc_line = dt_time(*map(int, match.groups())), s.schedule
                            self.log.info(f"Converted time schedule {s.id} to cron format. It still runs at {s.utc_time:%H:%M} UTC.")
                        else:
                            self.log.warning(f"The schedule {s.id} with the format `{s.schedule}` is incompatible with cron!")
                            continue

                    here = look.astimezone()
                    if s.schedule != s.utc_line:
                        s.utc_time = None
                    if s.utc_time is not None:
                        local_time = datetime.combine(look, s.utc_time, timezone.utc).astimezone(here.tzinfo)
                        s.schedule = s.utc_line = f'{local_time:%M %H} * * *'
                    now = here.replace(tzinfo=None)
                    cron = croniter.croniter(s.cron, now + datetime.resolution)  # so that get_prev finds a time that is now
                    diff = now - cron.get_prev(datetime)
                    due = look - diff  # in UTC, because an hour of local time comes twice in autumn
                    if interval > diff and s.last_run != due:
                        self.log.debug('Pulling %s off the scheduler' % s.id)
                        sop = copy.deepcopy(s.task)
                        if sop.access == self.Access.APP:
                            sop.access = s.access  # a v2 schedule holds its owner's access; its task does not
                        sop.id = str(uuid.uuid4())
                        sop.name += f" ({datetime.now(timezone.utc).replace(microsecond=0).isoformat()})"
                        sop.set_start_details()
                        usable = tuple({sop.access, self.Access.APP})  # each value once, as BaseObject.match counts them
                        if sop.adversary:
                            full_adv = await self.get_service('data_svc').locate('adversaries', match=dict(adversary_id=sop.adversary.adversary_id,
                                                                                                           access=usable))
                            if full_adv:
                                sop.adversary = copy.deepcopy(full_adv[0])
                        if sop.planner:
                            full_planner = await self.get_service('data_svc').locate('planners', match=dict(planner_id=sop.planner.planner_id,
                                                                                                            access=usable))
                            if full_planner:
                                sop.planner = copy.deepcopy(full_planner[0])
                        start_error = sop.adversary.start_error(sop.planner) if sop.adversary and sop.planner else None
                        if start_error:
                            self.log.error('Scheduled operation %s was not started. %s', sop.name, start_error)
                            continue
                        if sop.source:
                            full_source = await self.get_service('data_svc').locate('sources', match=dict(id=sop.source.id,
                                                                                                          access=usable))
                            if full_source:
                                sop.source = copy.deepcopy(full_source[0])
                        await sop.update_operation_agents(self.get_services())
                        s.last_run = due
                        await self._services.get('data_svc').store(sop)
                        await self.save_state()
                        # Force the task onto the actively running asyncio loop instead of waiting for the next scheduler loop to run it
                        run_in_background(sop.run(self.get_services()), 'The scheduled operation %s' % sop.name)
                except Exception as e:
                    # one schedule that cannot be run (its time or its task) must not stop the scheduler
                    self.log.error(f"The schedule {getattr(s, 'id', s)} could not be run and was skipped: {e!r}",
                                   exc_info=True)
            # The next look is at the beginning of the next minute. After a slow one the next ones follow at once: no time is left out.
            next_look = (look + interval).replace(second=0, microsecond=0)
            wait = next_look - datetime.now(timezone.utc)
            await asyncio.sleep(min(max(wait, timedelta(0)), interval).total_seconds())
            began_before, (now, began) = began, self._read_clocks()
            if abs(began - began_before) < interval:
                look = min(next_look, now)
            else:
                self.log.warning('The machine slept or its clock was set. The scheduler went from %s to %s and starts nothing that was due in between.', look, now)
                look = now

    @staticmethod
    def _read_clocks() -> tuple[datetime, datetime]:
        """The time, and the time at which the monotonic clock began. On Linux and macOS that one stands still while the machine
        sleeps, so the second value changes only if the machine slept or its time was set."""
        now = datetime.now(timezone.utc)
        return now, now - timedelta(seconds=time.monotonic())

    async def resume_operations(self):
        """Let the operations that had not finished when the server ended go on, each in a task of its own.

        A link that has a final status but no finish time gets one first. After 10 seconds those of the operations start that are still there and unfinished.
        """
        data_svc = self.get_service('data_svc')
        restored_ids = set()
        for op in await data_svc.locate('operations', match=dict(finish=None)):
            restored_ids.add(op.id)
            for link in op.chain:
                # The server stopped while the output was parsed: nothing will finish this link any more
                if link.is_finished() and not link.can_ignore() and not link.finish:
                    link.finish = self.get_current_timestamp()
        await asyncio.sleep(10)
        for op in await data_svc.locate('operations', match=dict(finish=None)):
            if op.id in restored_ids:
                # Force the task onto the actively running asyncio loop
                run_in_background(op.run(self.get_services()), 'The resumed operation %s' % op.name)

    async def keep_state(self):
        """Call it once, when the saved state is loaded and before anything runs. From here on, save_state saves.

        If the server ended while agents had commands that the saved state does not know of, the operations in it would
        give these commands again. So nothing goes on by itself then: operations pause, their open commands wait for
        approval, and the open commands that an agent got without an operation are dropped. An agent that the saved state
        does not know at all would be a new one when it comes back: was_served_before knows it."""
        agents, killed = await self.get_service('data_svc').locate('agents'), os.path.exists(COMMANDS_GIVEN)
        given, all_read = self._read_served_agents({agent.unique for agent in agents}, killed)
        if killed:
            for op in await self.get_service('data_svc').locate('operations', match=dict(finish=None)):
                steps = 'Check it, then let it go on.'
                try:
                    discarded = await op.hold()
                    waiting = sum(link.status == link.states['PAUSE'] for link in op.chain)
                    if op.state != op.states['PAUSED']:
                        steps = 'Only its cleanup is left: approve or discard each of its cleanup commands, also those that are still to come.'
                    elif waiting:
                        steps += ' Its commands that wait (%d now) need your approval as well: it does not go on without both.' % waiting
                    if discarded:
                        steps += ' Its other open commands (%d) are discarded: agents may have run them.' % discarded
                except Exception as e:
                    self.log.error('The operation %s is paused, its other values cannot be read: %r' % (op.id, e))
                    op.state = op.states['PAUSED']
                self.log.warning('The server ended without saving its state. The operation %s (%s) waits, because it would run '
                                 'commands again that agents got since then. %s' % (op.name, op.id, steps))
        for agent in agents:
            for link in agent.links:
                if link.is_open() and (link.id in given or killed and not all_read):
                    self.log.warning('The agent %s may have run the command %s already, it does not get it again.' % (agent.paw, link.id))
                    link.status = link.states['DISCARD']
        self._keeps_state = True
        if killed:
            await self.save_state()

    async def save_state(self):
        """Save the objects and facts of a running server, so that what has ended or was stopped or deleted does not go on
        if the server ends without a teardown. Call it after each such change. A failure is logged only."""
        if not self._keeps_state:
            return
        try:
            await self.get_service('knowledge_svc').save_state()
            await self._save_objects()
        except Exception as e:
            self.log.error('Failed to save the state: %s: %s' % (type(e).__name__, e))

    def was_served_before(self, agent: Agent) -> bool:
        """Call it when an agent comes that the server does not know.

        :return: True if it got its first commands before the server ended without saving its state. This counts once: an agent
            that is deleted and comes back is a new one.
        """
        if agent.unique not in self._served_before:
            return False
        self._served_before.remove(agent.unique)
        self.log.warning('The agent %s may have run its first commands already, it does not get them again.' % agent.paw)
        return True

    def note_commands_given(self, agent: Agent, own_links: list) -> bool:
        """Call it before an agent gets commands. own_links are those that belong to no operation.

        :return: False if it must not get them, because the server is stopping
        """
        if not (self._gives_commands and self._keeps_state):
            return self._gives_commands
        if own_links:
            self._served.setdefault(agent.unique, []).extend(link.id for link in own_links)
        try:
            if not self._commands_given:
                open(COMMANDS_GIVEN, 'w').close()
                self._write_served_agents()  # even if it names no agent: a file without a record is one that could not be written
            while self._served:
                self._write_served_agents()
            self._commands_given, self._note_failed = True, False
        except OSError as e:
            if not self._note_failed:  # else each agent would add a line
                self.log.error('Failed to note that agents have new commands: %s. If the server ends without saving its state, they get them again.' % e)
            self._note_failed = True
        return True

    def _write_served_agents(self):
        """A record has agents and the commands that they got, not more than SERVED_AT_ONCE: as long as none can be written, each
        agent that comes makes the server try it with the newest ones."""
        agents = list(islice(reversed(self._served), SERVED_AT_ONCE))
        self.get_service('file_svc').append_record(SERVED_AGENTS, [agents, [link_id for agent in agents for link_id in self._served[agent]]])
        for agent in agents:
            del self._served[agent]

    def _read_served_agents(self, known, killed):
        """known are the agents in the saved state. -> The ids of the commands that agents got since then, and whether these are all"""
        try:
            records, unreadable = self.get_service('file_svc').read_records(SERVED_AGENTS)
        except OSError as e:
            self.log.error('Failed to read %s: %s' % (SERVED_AGENTS, e))
            records, unreadable = [], 1
        noted = [record for record in records if self._is_note(record)]
        all_read = not unreadable and len(noted) == len(records) and (bool(records) or not killed)
        served = {agent for agents, _ in noted for agent in agents}
        given = {link_id for _, links in noted for link_id in links}
        self._served_before = served - known
        if self._served_before:
            self.log.warning('%d agents that had their first commands when the server ended without saving its state have not come back since. '
                             'They do not get them again.' % len(self._served_before))
        if not all_read:
            self.log.warning('%s is not complete. Agents that the server does not know may get their first commands again.' % SERVED_AGENTS)
        return given, all_read

    @staticmethod
    def _is_note(record):
        """Whether it is a record that _write_served_agents writes."""
        return len(record) == 2 and all(isinstance(ids, list) and all(isinstance(one_id, str) for one_id in ids) for ids in record)

    async def _save_objects(self):
        """Save the objects, then clear the notes about commands that agents got since the last save, because the saved state has them now.

        Agents that have not come back since a stop without a save stay noted. An error while saving the objects goes to the caller; one with that note is logged.
        """
        await self.get_service('data_svc').save_state()
        if os.path.exists(COMMANDS_GIVEN):
            os.remove(COMMANDS_GIVEN)
        self._commands_given = False
        self._served.clear()
        try:  # the saved state has all agents but those that got commands before the server ended and have not come back
            if self._served_before:
                record = json.dumps([sorted(self._served_before), []]).encode('utf-8')
                await self.get_service('file_svc').save_file('new_served_agents_store', record, 'data')
                put_in_place('data/new_served_agents_store', SERVED_AGENTS)
            elif os.path.exists(SERVED_AGENTS):
                os.remove(SERVED_AGENTS)
        except OSError as e:
            self.log.error('Failed to shorten %s: %s' % (SERVED_AGENTS, e))

    async def load_plugins(self, plugins):
        """Load the plugins and run the enable hook of those that the settings turn on. Also set up the page templates of the server.

        Each plugin starts in a task of its own, so this returns before they are done.

        :param plugins: names of folders in plugins/; one that begins with a dot is left out
        :raises SystemExit: a plugin has no folder or no hook.py
        """
        def trim(p):
            if p.startswith('.'):
                return False
            return True

        async def load(p):
            """Load one plugin and run its enable hook if it is to be on. Its routes are kept until load_plugin_expansions serves them.

            :param p: name of the plugin, which is the name of its folder in plugins
            """
            plugin = Plugin(name=p)
            plugin.changing = True
            try:
                if plugin.load_plugin():
                    await self.get_service('data_svc').store(plugin)
                    self._loaded_plugins.append(plugin)

                if plugin.enabled_next_start:
                    application = web.Application()
                    await self.run_plugin_hook(plugin.enable, application)
                    if plugin.enabled:
                        self.log.info('Enabled plugin: %s' % plugin.name)
                        self._plugin_applications[plugin.name] = application
                        if self._expansions_loaded:  # this hook outlasted the start of the server
                            await self.load_plugin_expansions([plugin])
            finally:
                plugin.changing = False
            if plugin.enabled:  # last, because reading all files can take long: the plugin is in use by now, and stays so if this fails
                run_in_background(name_uses(p), 'The search for the older interface in the %s plugin' % p)

        for plug in filter(trim, plugins):
            if not os.path.isdir('plugins/%s' % plug) or not os.path.isfile('plugins/%s/hook.py' % plug):
                self.log.error('Problem locating the "%s" plugin. Ensure code base was cloned recursively.' % plug)
                exit(0)
            run_in_background(load(plug), 'The start of the %s plugin' % plug)

        self._plugin_templates = list(self.get_config('plugins'))
        aiohttp_jinja2.setup(self._application, loader=self._template_loader())
        if not os.path.exists(MAGMA_DIST):
            self.log.warning('Magma plugin dist not found at %s — web UI will not be available. '
                             'Run with --build or build the Magma plugin manually.', MAGMA_DIST)

    async def run_plugin_hook(self, hook, application: web.Application) -> None:
        """Run a hook of a plugin with the services as its argument. Until it ends, `self.application` is the application of the plugin, so its routes land there.

        :param hook: coroutine function that takes the services, such as Plugin.enable
        :param application: web application that gets the routes of the plugin
        """
        token = _plugin_application.set(application)
        try:
            await hook(self.get_services())
        finally:
            _plugin_application.reset(token)

    def use_plugin_templates(self, name: str, use: bool) -> None:
        """Start or stop using the page templates of a plugin. Pages that were cached before are read again.

        :param name: name of the plugin
        :param use: True to look in its templates folder too, after those of the other plugins; False to leave that folder out
        """
        self._plugin_templates = [p for p in self._plugin_templates if p != name] + ([name] if use else [])
        # A new loader, because the pages that jinja2 has cached belong to the old one
        aiohttp_jinja2.get_env(self._application).loader = self._template_loader()

    def _template_loader(self):
        """Make the loader that finds the pages: in the templates folders of the plugins in use, then in the built web interface if there is one."""
        templates = ['plugins/%s/templates' % p.lower() for p in self._plugin_templates]
        if os.path.exists(MAGMA_DIST):
            templates.append(MAGMA_DIST)
        return jinja2.FileSystemLoader(templates)

    async def retrieve_compiled_file(self, name, platform, location=''):
        _, path = await self._services.get('file_svc').find_file_path('%s-%s' % (name, platform), location=location)
        signature = hashlib.sha256(open(path, 'rb').read()).hexdigest()
        display_name = await self._services.get('contact_svc').build_filename()
        self.log.debug('%s downloaded with hash=%s and name=%s' % (name, signature, display_name))
        return '%s-%s' % (name, platform), display_name

    async def teardown(self, main_config_file='default') -> bool:
        """Stop the server and save its state. Every step runs, whatever happens in the steps before it.

        :return: False if a part of the state could not be saved: settings, objects or facts. The log names it.
        """
        with self._log_failure('wait for a running change of a plugin'):
            if self.get_service('plugin_svc'):
                await self.get_service('plugin_svc').close()
        with self._log_failure('stop the plugins'):
            await self._destroy_plugins()
        with self._log_failure('stop the contacts'):
            await self._deregister_contacts()
        self._gives_commands = False
        with self._log_failure('save the settings', saves=True):
            await self._save_configurations(main_config_file=main_config_file)
        with self._log_failure('save the facts', saves=True):  # first, as in save_state(): a saved operation does not store its facts again
            await self._services.get('knowledge_svc').save_state()
        with self._log_failure('save the objects', saves=True):
            await self._save_objects()
        with self._log_failure('write the reports'):
            await self._write_reports()
        self.log.debug('[!] shutting down server...good-bye')
        return self._saved_all

    async def register_contacts(self):
        contact_svc = self.get_service('contact_svc')
        for contact_file in glob.iglob('app/contacts/*.py'):
            contact_module_name = contact_file.replace('/', '.').replace('\\', '.').replace('.py', '')
            contact_class = import_module(contact_module_name).Contact
            await contact_svc.register_contact(contact_class(self.get_services()))
        await self.register_contact_tunnels(contact_svc)

    async def register_contact_tunnels(self, contact_svc):
        for tunnel_file in glob.iglob('app/contacts/tunnels/*.py'):
            tunnel_module_name = tunnel_file.replace('/', '.').replace('\\', '.').replace('.py', '')
            tunnel_class = import_module(tunnel_module_name).Tunnel
            await contact_svc.register_tunnel(tunnel_class(self.get_services()))

    async def _deregister_contacts(self):
        contact_svc = self.get_service('contact_svc')
        await contact_svc.deregister_contacts()

    async def validate_requirement(self, requirement, params):
        if not self.check_requirement(params):
            msg = '%s does not meet the minimum version of %s' % (requirement, params['version'])
            if params.get('optional', False):
                msg = '. '.join([
                    msg,
                    '%s is an optional dependency which adds more functionality' % requirement.capitalize(),
                    params.get('reason', '')
                ])
                self.log.warning(msg)
            else:
                self.log.error(msg)
            self._errors.append(Error('requirement', '%s version needs to be >= %s' % (requirement, params['version']), params.get('optional')))
            return False
        return True

    async def validate_requirements(self):
        for requirement, params in self.get_config('requirements').items():
            await self.validate_requirement(requirement, params)

    async def load_plugin_expansions(self, plugins=()):
        """Run the expansion hook of plugins and serve their routes. At a start of the server this follows after the data of the plugins was loaded.

        :param plugins: Plugin objects to begin with; any other loaded plugin whose enable hook has ended meanwhile follows
        """
        self._expansions_loaded = True
        for p in plugins:
            await self._expand_and_serve(p, self._plugin_applications.pop(p.name, None) or web.Application())
        for p in self._loaded_plugins:  # those whose enable hook ended after `plugins` was put together
            application = self._plugin_applications.pop(p.name, None)
            if application is not None:
                await self._expand_and_serve(p, application)

    async def _expand_and_serve(self, plugin, application):
        """Run the expansion hook of a plugin, then serve its routes if it is enabled. If they cannot be served, the plugin is turned off and the error logged.

        :param plugin: the plugin, whose enable hook has ended
        :param application: the web application with the routes of the plugin; its expansion hook can add more
        """
        await self.run_plugin_hook(plugin.expand, application)
        if plugin.enabled:
            try:
                await self.plugin_routes.swap(plugin.name, application)
            except Exception as e:
                plugin.fail(e)
                self.log.error('Error serving the pages of plugin=%s, %s' % (plugin.name, e))

    async def watch_ability_files(self):
        """Load an ability file again after it was changed. This looks once in each `ability_refresh` seconds as long as the server runs, and logs an error.

        It looks in data/abilities and in the data folders of the enabled plugins, and reads files that end in .yml or .yaml.
        """
        took = 0  # seconds of the last round: others get their turn in it, so a file can change after its folder was read
        while True:
            refresh = self.get_seconds('ability_refresh')
            await asyncio.sleep(refresh)
            started = time.monotonic()
            try:
                plugins = [p for p in await self.get_service('data_svc').locate('plugins', dict(enabled=True)) if p.data_dir]
                plugins.append(Plugin(data_dir='data', enabled=True))
                for p in plugins:
                    files = (os.path.join(rt, fle) for rt, _, f in os.walk(p.data_dir+'/abilities') for fle in f if
                             self._is_modified_within(os.path.join(rt, fle), refresh + took + time.monotonic() - started))
                    for f in files:
                        if not f.endswith(('.yml', '.yaml')):
                            self.log.debug('[%s] Skipping non YML file %s' % (p.name, f))
                            continue
                        self.log.debug('[%s] Reloading %s' % (p.name, f))
                        await self._load_changed_ability_file(f, p)
            except Exception as e:  # must not end the watch for good
                self.log.error('Looking for changed ability files failed, it goes on: %r' % e, exc_info=True)
            took = time.monotonic() - started

    async def _load_changed_ability_file(self, filename, plugin):
        """Read an ability file in a thread, so that others do not wait. If somebody changes or deletes the file or turns the plugin off
        meanwhile, nothing is stored: who did that has seen to it, or the next round does."""
        data_svc, version = self.get_service('data_svc'), self._get_version(filename)
        abilities = await asyncio.get_running_loop().run_in_executor(None, lambda: asyncio.run(data_svc.read_ability_file(filename, plugin.access)))
        if plugin.enabled and version == self._get_version(filename):
            for ability in abilities:
                data_svc.fill_required_fields(ability)  # as at a start
                await data_svc.store_with_file(ability, filename)

    @staticmethod
    def _get_version(path):
        """Another value after each change of a file, None if there is none."""
        try:
            status = os.stat(path)
            return status.st_mtime_ns, status.st_size, status.st_ino
        except OSError:
            return None

    @staticmethod
    def _is_modified_within(path, seconds):
        """Tell whether the file at `path` was changed in the last `seconds` seconds. False if its state cannot be read, for example because it is gone."""
        try:
            return time.time() - os.stat(path).st_mtime < seconds
        except OSError:  # removed since the folder was read, a link to nothing, or a file that the server may not see
            return False

    def register_subapp(self, path: str,  app: web.Application):
        """Registers a web application under the root application.

        Requests under `path` will be routed to this app.
        """
        self.application.add_subapp(path, app)

    def get_loaded_plugins(self):
        return tuple(self._loaded_plugins)

    @contextmanager
    def _log_failure(self, action, saves=False):
        """Log what fails in this block and go on after it, so that a server that stops saves all it can. With saves=True the block
        saves a part of the state, and teardown tells that this has failed."""
        try:
            yield
        except (Exception, asyncio.CancelledError, KeyboardInterrupt, SystemExit) as e:
            # Not only errors: a plugin may call exit() or wait for a task it cancelled, and a second Ctrl+C ends only
            # the wait for a plugin or for the contacts. Read as markup, a text such as [/data] would make the log call itself fail.
            self._saved_all = self._saved_all and not saves
            self.log.error('Failed to %s: %s: %s' % (action, type(e).__name__, e), extra=dict(markup=False))

    async def _save_configurations(self, main_config_file='default'):
        """Write the settings to the folder conf: main, agents, and payloads without what plugins add. A failure is logged, and teardown then returns False.

        :param main_config_file: name of the file for the main settings, without folder and .yml
        """
        for cfg_name, cfg_file in [('main', main_config_file), ('agents', 'agents'), ('payloads', 'payloads')]:
            with self._log_failure('save conf/%s.yml' % cfg_file, saves=True):
                config = self.get_service('data_svc').get_payloads_config_to_save() if cfg_name == 'payloads' else self.get_config(name=cfg_name)
                write_config_file('conf/%s.yml' % cfg_file, yaml.dump(config))

    async def _destroy_plugins(self):
        """Run the destroy hook of every enabled plugin and wait up to PLUGIN_STOP_TIMEOUT seconds for each. A failure is logged and the next plugin follows."""
        for plugin in await self._services.get('data_svc').locate('plugins', dict(enabled=True)):
            with self._log_failure('stop the %s plugin' % plugin.name):
                stop = asyncio.ensure_future(plugin.destroy(self.get_services()))
                await asyncio.wait({stop}, timeout=PLUGIN_STOP_TIMEOUT)
                if not stop.done():
                    raise TimeoutError('not done after %s seconds' % PLUGIN_STOP_TIMEOUT)
                stop.result()

    async def _write_reports(self):
        """Write the contact reports of each team and the report of every operation to the folder `reports` in reports_dir. A failure is logged for each file."""
        file_svc = self.get_service('file_svc')
        r_dir = await file_svc.create_exfil_sub_directory('%s/reports' % self.get_config('reports_dir'))
        for access, report in self.get_service('contact_svc').get_reports_by_team().items():
            name = 'contact_reports_%s' % access.name.lower() if access else 'contact_reports'
            with self._log_failure('write the file %s' % name):
                await file_svc.save_file(name, json.dumps(report).encode(), r_dir)
        for op in await self.get_service('data_svc').locate('operations'):
            with self._log_failure('write the report of operation %s' % op.id):
                report = json.dumps(await op.report(self.get_service('file_svc'), self.get_service('data_svc')))
                if report:
                    await file_svc.save_file('operation_%s' % op.id, report.encode(), r_dir)

    @staticmethod
    def _check_links_for_match(unique, links):
        for ll in links:
            exists = next((link for link in ll if link.unique == str(unique)), None)
            if exists:
                return exists
