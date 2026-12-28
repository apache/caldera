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
import datetime
import glob
import io
import json
import os
import pickle
import re
import tarfile
import shutil
import warnings
import pathlib
from collections.abc import Iterable
from importlib import import_module
from typing import List

import marshmallow as ma

from app.objects.c_ability import Ability
from app.objects.c_adversary import Adversary, DEFAULT_OBJECTIVE_ID
from app.objects.c_objective import Objective
from app.objects.c_planner import Planner
from app.objects.c_plugin import Plugin
from app.objects.c_source import Source
from app.objects.secondclass.c_executor import Executor, ExecutorSchema
from app.objects.secondclass.c_fact import WILDCARD_STRING
from app.objects.secondclass.c_goal import Goal
from app.objects.secondclass.c_parser import Parser
from app.objects.secondclass.c_requirement import Requirement, RequirementSchema
from app.service.interfaces.i_data_svc import DataServiceInterface
from app.service.plugin_svc import plugin_of
from app.utility.background_task import run_in_background
from app.utility.base_object import BaseObject
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld
from app.utility.config_util import put_in_place

MIN_MODULE_LEN = 1
EVERYTHING_ADVERSARY_ID = '785baa02-df5d-450a-ab3a-1a863f22b4b0'

DATA_BACKUP_DIR = "data/backup"
OWNER_STORE = 'data/owner_store'
NEW_OWNER_STORE = 'data/new_owner_store'
COMMANDS_GIVEN = 'data/commands_given_store'  # an empty file, there while agents have commands that the saved state does not know of
SERVED_AGENTS = 'data/served_agents_store'  # which agents got commands of their own that the saved state does not know of
DATA_FILE_GLOBS = (
    'data/abilities/*',
    'data/abilities/.upload-*',  # left when the server ends while it stores the abilities of a file
    'data/adversaries/*',
    'data/facts/*',
    'data/objectives/*',
    'data/payloads/*',
    'data/payloads/.upload-*',  # left when the server ends while it receives a payload
    'data/results/*',
    'data/sources/*',
    'data/object_store',
    'data/fact_store',
    OWNER_STORE,
    'data/new_object_store',  # these four are left when the server ends while it saves its state or the team of a file
    'data/new_fact_store',
    'data/new_served_agents_store',
    NEW_OWNER_STORE,
    'data/.new_*',  # left when the server ends while it writes a file
    'data/*/.new_*',
    COMMANDS_GIVEN,
    SERVED_AGENTS,
    'data/cookie_storage',
)

PAYLOADS_CONFIG_STANDARD_KEY = 'standard_payloads'
PAYLOADS_CONFIG_SPECIAL_KEY = 'special_payloads'
PAYLOADS_CONFIG_EXTENSIONS_KEY = 'extensions'
PAYLOADS_CONFIG_SECTIONS = (PAYLOADS_CONFIG_STANDARD_KEY, PAYLOADS_CONFIG_SPECIAL_KEY, PAYLOADS_CONFIG_EXTENSIONS_KEY)

FOLDER_OF_COMPUTER = r'(?<![\w.])(/|[A-Za-z]:[\\/])[\w.].*'  # an absolute path in a text, and what comes after it
REASON_LENGTH = 200  # characters of an error that an answer shows; the log has all of it

OBJECT_IDS = ('ability_id', 'adversary_id', 'planner_id', 'id')  # each object in a file has one of them

DEPRECATION_WARNING_LOAD = "Function deprecated and will be removed in a future update. Use load_yaml_file"


class _WithoutCode:
    """An object of the saved state that cannot be loaded, because the code of its plugin is gone."""

    def __new__(cls, *args, **kwargs):
        """Make an empty object of the class, whatever args and kwargs the saved state has for it."""
        return super().__new__(cls)


class _StateUnpickler(pickle.Unpickler):
    """Reads the saved state also when a plugin that does not start any more has left objects of its own classes in it."""

    def __init__(self, state: bytes):
        """Prepare to read a saved state.

        :param state: content of the state file, already decrypted
        """
        super().__init__(io.BytesIO(state))
        self.error = None  # the first import that failed

    def find_class(self, module, name):
        """Import the class of a saved object; for one of a plugin that is off or gone, make a stand-in, a subclass of _WithoutCode.

        :param module: dotted name of the module of the class
        :param name: name of the class
        :return: the class or its stand-in; `error` keeps the first import that failed
        :raises Exception: the import failed for code of core, or of a plugin that is there and stays on at the next start
        """
        try:
            return super().find_class(module, name)
        except Exception as e:
            plugin = plugin_of(module)
            if not plugin or (Plugin(name=plugin).enabled_next_start and os.path.isdir('plugins/%s' % plugin)):
                raise
            self.error = self.error or e
            return type(name, (_WithoutCode,), {'__module__': module})


class DataService(DataServiceInterface, BaseService):
    """The store of the server: holds agents, abilities, adversaries, operations and all other objects in memory, in `ram`.

    It reads the data files of the plugins and of `data/`, and saves its state for the next start. Core and plugins get it as `data_svc`.
    """

    NOT_SAVED = ('plugins', 'obfuscators')  # every start fills these again

    def __init__(self):
        """Register the service as data_svc, with an empty list for each kind of object in `ram`. The data files are read later, by load_data()."""
        self.log = self.add_service('data_svc', self)
        self.schema = dict(agents=[], planners=[], adversaries=[], abilities=[], sources=[], operations=[],
                           schedules=[], plugins=[], obfuscators=[], objectives=[], data_encoders=[])
        self.ram = copy.deepcopy(self.schema)
        self._plugin_payloads = {}  # what the payload files of each plugin added to the payloads configuration
        self._replaced_payloads = {section: {} for section in PAYLOADS_CONFIG_SECTIONS}  # entries of nobody else that it has replaced there
        self._plugin_payload_functions = {}  # and to the functions of the file service that give a payload
        self._broken_files = None  # while the files of one plugin are read: why some were not loaded, or only in part, by their path
        self._file_of = None  # and the file that each object comes from, by the id() of the object
        self._owners = None  # the access of the objects of a team, by the path of their file in data/
        self._loading = False  # while the server loads all files, the owner store waits for the last of them
        self._owners_to_save = False

    @staticmethod
    def _iter_data_files():
        """Yield paths to data files managed by caldera.

        The files paths are relative to the root caldera folder, so they
        will begin with "data/".

        Note:
            This will skip other files starting with '.' (e.g., '.gitkeep').
        """
        for data_glob in DATA_FILE_GLOBS:
            for f in glob.glob(data_glob):
                yield f

    @staticmethod
    def _delete_file(path):
        if not os.path.exists(path):
            return
        elif os.path.isdir(path):
            shutil.rmtree(path)
        else:
            os.remove(path)

    @staticmethod
    async def destroy():
        """Reset the caldera data directory and server state.

        This creates a gzipped tarball backup of the data files tracked by caldera.
        Paths are preserved within the tarball, with all files having "data/" as the
        root.
        """
        DataService._back_up_and_delete(DataService._iter_data_files())

    @staticmethod
    def _back_up_and_delete(file_paths):
        """Move files to a new backup. They are deleted when the backup is complete; if it fails, all of them stay."""
        file_paths = list(file_paths)
        if not file_paths:
            return
        DataService._back_up(file_paths)
        for file_path in file_paths:
            DataService._delete_file(file_path)

    @staticmethod
    def _back_up(file_paths):
        """Copy files to a new backup. Returns its path."""
        os.makedirs(DATA_BACKUP_DIR, exist_ok=True)
        name = datetime.datetime.utcnow().strftime('backup-%Y%m%d%H%M%S')
        tarball_path = os.path.join(DATA_BACKUP_DIR, f'{name}.tar.gz')
        number = 1
        while os.path.lexists(tarball_path):
            number += 1
            tarball_path = os.path.join(DATA_BACKUP_DIR, f'{name}-{number}.tar.gz')

        tarball = tarfile.open(tarball_path, 'x:gz')
        try:
            with tarball:
                for file_path in file_paths:
                    tarball.add(file_path)
        except BaseException:
            DataService._delete_file(tarball_path)
            raise
        return tarball_path

    async def save_state(self):
        """Write the objects in memory to `data/object_store`, which restore_state reads at the next start.

        Plugins and obfuscators are left out, because every start makes them again. The old file stays until the new one is complete.
        """
        # The kinds that each start makes again are left out
        ram = {kind: objects for kind, objects in self.ram.items() if kind not in self.NOT_SAVED}
        # Written beside the last saved state, which stays complete until the new one is
        await self.get_service('file_svc').save_file('new_object_store', pickle.dumps(ram), 'data')
        put_in_place('data/new_object_store', 'data/object_store')

    async def restore_state(self):
        """
        Restore the object database

        :return:
        """
        if os.path.exists('data/object_store'):
            _, store = await self.get_service('file_svc').read_file('object_store', 'data')
            ram = self._read_state(store)
            for key in ram.keys():
                self.ram[key] = []
                for c_object in ram[key]:
                    await self.store(c_object)
            await self._keep_own_team_agents_of_restored_operations()
            await self._keep_own_team_sources_of_restored_operations()
            self.log.debug('Restored data from persistent storage')
        self.log.debug('There are %s jobs in the scheduler' % len(self.ram['schedules']))

    def _read_state(self, store):
        """Unpickle a saved state, without the objects of plugins whose code is gone. If no file of a plugin has some of those, the state as it was goes into a backup.

        :param store: content of the state file, already decrypted
        :return: {kind: list of objects}, as in `ram`
        :raises Exception: the state cannot be read, or an object that stays holds one whose code is gone
        """
        # Pickle is only used to load a local file that caldera creates. Pickled data is not
        # received over the network.
        unpickler = _StateUnpickler(store)
        ram = unpickler.load()  # nosec
        if unpickler.error:
            left_out = {kind: [obj for obj in objects if isinstance(obj, _WithoutCode)] for kind, objects in ram.items()}
            for kind in ram:
                ram[kind] = [obj for obj in ram[kind] if not isinstance(obj, _WithoutCode)]
            try:
                pickle.dumps(ram)
            except Exception:  # something else holds such an object, and the state could not be saved again
                raise unpickler.error
            # What the files of a plugin hold is read again when it is back. It can also have objects that no file has, such as what a
            # user made in a collection of its own
            left_out = {kind: objects if kind not in self.schema else [obj for obj in objects if not getattr(obj, 'plugin', None)]
                        for kind, objects in left_out.items() if kind != 'data_encoders'}
            if any(left_out.values()):
                self.log.warning('Left out of the saved state, because the code of their plugin is gone: %s. The state as it was is in %s.' % (
                    ', '.join(sorted({'%s of %s' % (kind, plugin_of(obj)) for kind, objects in left_out.items() for obj in objects})),
                    self._back_up(['data/object_store'])))
        return ram

    async def _keep_own_team_agents_of_restored_operations(self):
        """An unfinished restored operation owned by a team (RED or BLUE) keeps only the agents of that team. Agents
        that were deleted or moved to another group since they joined stay, as they do without a restart. Other
        operations keep all their agents."""
        for op in await self.locate('operations', match=dict(finish=None)):
            if op.access in (self.Access.RED, self.Access.BLUE):
                op.agents = [agent for agent in op.agents if agent.access == op.access]

    async def _keep_own_team_sources_of_restored_operations(self):
        """A restored operation or schedule of a team (RED or BLUE) keeps a fact source of that team or a shared one. If it
        was saved with any other, or with a copy of it, it gets an empty one instead; the fact source itself does not
        change. A schedule that was saved without a team belongs to the team of its operation."""
        restored = [(op, op.access, 'operation %s' % op.id) for op in await self.locate('operations')]
        for schedule in await self.locate('schedules'):
            if schedule.task:
                if schedule.access == self.Access.APP and schedule.task.access in (self.Access.RED, self.Access.BLUE):
                    schedule.access = schedule.task.access
                restored.append((schedule.task, schedule.access, 'schedule %s' % schedule.id))
        stored = {source.id: source for source in await self.locate('sources')}
        for op, access, name in restored:
            if op.source and any(source.belongs_to_other_team(access) for source in (op.source, stored.get(op.source.id, op.source))):
                saved_source, op.source = op.source, Source(name='not available')
                op.source.access = access
                await self._record_access_of_facts({saved_source.id}, saved_source.access)
                self.log.warning('The %s has an empty fact source now: its team cannot use the one it was saved with.' % name)

    async def apply(self, collection):
        if collection not in self.ram:
            self.ram[collection] = []

    async def load_data(self, plugins=()):
        """Start to read the data files of the plugins, and return before they are read. See reload_data to wait for them.

        :param plugins: the plugins to read; without any, all that are turned on. The files in `data/` are always read too
        """
        run_in_background(self._load(plugins), 'Loading the data of the plugins')

    async def reload_data(self, plugins=()):
        await self._load(plugins)

    async def load_plugin_data(self, plugin: Plugin) -> list:
        """Read the data files of one plugin while the server runs, and add what is new to the stored objects.

        A stored object with the same id is not changed. `plugin.broken_files` says afterwards which files were not read, or only in part.

        :param plugin: the plugin to read, as it is stored; its adversaries are checked afterwards
        :return: the stored objects that have the id of an object in these files and do not belong to the plugin
        """
        async_tasks = []
        loader = copy.copy(self)  # reads into a store of its own, so that nothing stored here is overwritten
        loader.ram, loader._broken_files, loader._file_of = copy.deepcopy(self.schema), {}, {}
        await loader._load_plugin(plugin, async_tasks)
        await loader._finish_tasks(async_tasks)
        await loader._load_data_encoders([plugin])
        plugin.broken_files = sorted(loader._broken_files.values())  # known also when something below fails
        await loader._verify_abilities()

        # From here on nothing waits, so no other task sees or changes a half-loaded plugin
        taken = []
        for ram_key, objects in loader.ram.items():
            for obj in objects:
                existing = obj.retrieve(self.ram[ram_key], obj.unique)
                owner = getattr(existing, 'plugin', None)
                if existing is None:
                    filename = loader._file_of.get(id(obj), plugin.data_dir)
                    if not await self.store(obj):
                        loader._note_refused_object(filename)
                    elif getattr(obj, 'why_blocked', None) == Objective.NO_SHARED_LIMITS:
                        loader._note_refused_object(filename, 'the objective "%s" %s' % (obj.name, obj.why_blocked))
                elif owner != plugin.name:
                    taken.append(existing)
        plugin.broken_files = sorted(loader._broken_files.values())
        for adversary in [a for a in self.ram['adversaries'] if a.plugin == plugin.name]:
            adversary.verify(log=self.log, abilities=self.ram['abilities'], objectives=self.ram['objectives'])
        return taken

    async def remove_plugin_data(self, plugin: Plugin, undo: bool = False) -> None:
        """Take away the objects, payload settings and payload functions that came from the data files of a plugin.

        Payload settings that the plugin had replaced get their earlier value back.

        :param plugin: the plugin that is turned off or did not start; its `broken_files` are emptied
        :param undo: True if the plugin did not start: operations then do not keep the values of its fact sources
        """
        for ram_key in self.schema:
            await self._remove_objects(ram_key, [obj for obj in self.ram[ram_key] if getattr(obj, 'plugin', None) == plugin.name], undo)
        sections = self._plugin_payloads.pop(plugin.name, None)
        if sections:
            config = self.get_config(name='payloads')
            self._remove_payload_entries(config, sections)
            for others in (*reversed(self._plugin_payloads.values()), self._replaced_payloads):
                self._put_back_payload_entries(config, sections, others)
        for name, function in self._plugin_payload_functions.pop(plugin.name, {}).items():
            functions = self.get_service('file_svc').special_payloads
            if functions.get(name) is function:  # it can be a function of core, which tells nothing about the plugin
                del functions[name]
        plugin.broken_files = ()

    async def remove_data_of_other_plugins(self, names: Iterable[str]) -> None:
        """Take away the restored objects and payload settings of plugins that do not start. The server calls it between restore_state and load_data.

        What has a file in `data/` stays, because a user made or changed it, and belongs to no plugin from then on.

        :param names: names of the plugins that start; upper and lower case are the same
        """
        names, any_removed = {name.lower() for name in names}, False
        others = [folder for folder in glob.glob('plugins/*/data') if pathlib.PurePath(folder).parts[1].lower() not in names]
        for ram_key in [key for key in self.schema if key not in self.NOT_SAVED]:
            in_data, in_others = self._ids_in_files(['data'], ram_key), self._ids_in_files(others, ram_key)
            removed = []
            for obj in self.ram[ram_key]:
                owner = getattr(obj, 'plugin', None) or plugin_of(obj) or plugin_of(getattr(obj, 'module', None))
                object_id = next((getattr(obj, field) for field in OBJECT_IDS if hasattr(obj, field)), None)
                if owner and owner.lower() in names:
                    continue
                if object_id in in_data and not (owner and ram_key == 'planners'):  # a user's copy is another one if it has another name
                    obj.plugin = ''  # a user has made or changed it; older versions did not note that of an objective
                elif owner or object_id in in_others:  # nor did they note the plugin of every object
                    removed.append(obj)
            await self._remove_objects(ram_key, removed)
            any_removed = any_removed or bool(removed)
        for filename in [filename for folder in others for filename in glob.glob('%s/payloads/*.yml' % folder)]:
            try:
                self._remove_payload_entries(self.get_config(name='payloads'), self._read_payload_sections(filename))
            except Exception as e:
                self.log.warning('Cannot tell which payload settings are from %s: %s: %s', filename, type(e).__name__, e)
        if any_removed:  # the data files are read beside the contacts and jobs, which need these two at once
            await self._verify_default_objective_exists()
            await self.create_or_update_everything_adversary()

    def get_payloads_config_to_save(self) -> dict:
        """Get the payload settings as they belong in `conf/payloads.yml`: without what the plugins added, with what they replaced.

        :return: a copy; the settings in use do not change
        """
        config = copy.deepcopy(self.get_config(name='payloads'))
        for sections in self._plugin_payloads.values():
            self._remove_payload_entries(config, sections)
        self._put_back_payload_entries(config, self._replaced_payloads, self._replaced_payloads)
        return config

    async def _remove_objects(self, ram_key, removed, undo=False):
        """Take objects out of the store. Their facts stay with the team that they belonged to.

        :param ram_key: kind of the objects, a key of `ram`
        :param removed: the objects themselves
        :param undo: True when a plugin that did not start is taken back; the operations then do not get a copy of its fact sources
        """
        ids = set(map(id, removed))
        self.ram[ram_key][:] = [obj for obj in self.ram[ram_key] if id(obj) not in ids]
        for obj in removed:
            if ram_key == 'sources' and not undo:
                await self._keep_values_of_source(obj)
            await self._keep_access_of_facts(ram_key, obj)

    @staticmethod
    def _ids_in_files(folders, ram_key):
        """The ids of the objects of this kind that have a file in one of the folders: a file is named after the id."""
        return {pathlib.PurePath(path).stem for folder in folders for path in glob.iglob('%s/%s/**/*.yml' % (folder, ram_key), recursive=True)}

    def _read_payload_sections(self, filename):
        """The payload settings in a data file, which also has an id and a name. A section can be missing or empty."""
        data = self.strip_yml(filename)[0]
        return {section: data.get(section) or {} for section in PAYLOADS_CONFIG_SECTIONS}

    def _note_broken_file(self, filename, error):
        """Keep why a file of a plugin was not loaded, or only in part, for the answer to the user who turns the plugin on: one
        short line without the folders of this computer. The log has the whole error."""
        _, _, path = self._owner_key(filename).partition('plugins/%s/' % self._get_plugin_name(filename))
        if self._broken_files is None or not path:
            return
        mark = getattr(error, 'problem_mark', None)  # YAML knows the place
        reason = 'line %d: %s' % (mark.line + 1, error.problem) if mark else str(error)
        if isinstance(error, Exception):
            reason = '%s: %s' % (type(error).__name__, reason)
        reason = re.sub(FOLDER_OF_COMPUTER, '...', ' '.join(reason.split()))[:REASON_LENGTH]
        self._broken_files[path] = '%s could not be loaded completely: %s' % (path, reason)

    def _note_refused_object(self, filename, reason='an object in it cannot be stored'):
        """Note that an object of a data file was left out while a plugin is turned on, in the log and for the user who turns it on.

        :param filename: path of the file
        :param reason: why, in words that come after the name of the file
        """
        if self._broken_files is not None:  # while a plugin is turned on, not at a normal start, where the store itself logs
            self.log.error('Failed to load all of file %s: %s', filename, reason)
        self._note_broken_file(filename, reason)

    def _find_files(self, pattern):
        """The files that fit the pattern. glob passes over a folder that the server cannot open without a word, so each
        folder the pattern would search is checked here, and noted if it cannot be opened."""
        recursive = '/**/' in pattern  # then the folders below the base are read too
        unchecked = [os.path.dirname(pattern).partition('/**')[0]]
        while unchecked:
            folder = unchecked.pop()
            try:
                with os.scandir(folder) as entries:
                    if recursive:
                        unchecked += [entry.path for entry in entries if entry.is_dir(follow_symlinks=False)]
            except OSError as e:
                if not isinstance(e, FileNotFoundError) or os.path.islink(folder):  # a plugin need not have a folder of each kind
                    self.log.error('Failed to open folder %s: %s', folder, e)
                    self._note_broken_file(folder, e)
        return glob.iglob(pattern, recursive=recursive)

    @staticmethod
    def _remove_payload_entries(config, sections):
        """Take the entries of these sections out of the payload settings, except those that have another value there."""
        for section, entries in sections.items():
            current = config.get(section) or {}
            for name in [name for name, value in entries.items() if current.get(name) == value]:
                del current[name]

    @staticmethod
    def _put_back_payload_entries(config, sections, others):
        """Where an entry of these sections has been taken out of the payload settings, put that of the others there, if they have one."""
        for section, entries in sections.items():
            current = config.get(section) or {}
            config[section] = {**{name: entry for name, entry in others[section].items() if name in entries}, **current}

    async def store(self, c_object):
        try:
            return c_object.store(self.ram)
        except Exception as e:
            self.log.error('[!] can only store first-class objects: %s' % e)

    async def locate(self, object_name, match=None):
        try:
            return [obj for obj in self.ram[object_name] if obj.match(match)]
        except Exception as e:
            self.log.error('[!] LOCATE: %s' % e)

    async def search(self, value, object_name):
        try:
            return [obj for obj in self.ram[object_name] if obj.search_tags(value)]
        except Exception as e:
            self.log.error('[!] SEARCH: %s' % e)

    async def remove(self, object_name, match):
        """Remove all stored objects of a kind that fit. An error is logged and not raised.

        A removed operation is marked as deleted, so that it ends. Unfinished operations drop the cleanup of a removed agent.
        Operations keep the values of a removed fact source, and the facts of a removed object stay with its team.

        :param object_name: the kind, a key of `ram` such as 'agents'
        :param match: values that the fields must have, as BaseObject.match reads them; None or an empty one fits every object
        """
        try:
            removed = [obj for obj in self.ram[object_name] if obj.match(match)]
            self.ram[object_name][:] = [obj for obj in self.ram[object_name] if not obj.match(match)]
            if object_name == 'operations':
                for operation in removed:  # All of them before anything waits: each may still run, see Operation.close().
                    operation.is_deleted = True
            elif object_name == 'agents':
                for operation in self.ram['operations']:
                    if not operation.finish:
                        operation.discard_cleanup({agent.paw for agent in removed})
            for obj in removed:
                if object_name == 'sources':
                    await self._keep_values_of_source(obj, deleted=True)
                await self._keep_access_of_facts(object_name, obj)
        except Exception as e:
            self.log.error('[!] REMOVE: %s' % e)

    async def _keep_access_of_facts(self, object_name, removed):
        """The facts and relationships that belong to a removed object stay with its team."""
        if object_name == 'agents':
            for link in removed.links:
                link.access = removed.access  # what it still finds stays with the team too
            await self._record_access_of_facts({removed.paw, *(link.id for link in removed.links)}, removed.access)
        elif object_name == 'operations':
            # it has a copy of its fact source, which may be deleted
            await self._record_access_of_facts({removed.id, *([removed.source.id] if removed.source else [])}, removed.access)
        elif object_name == 'sources':
            await self._record_access_of_facts({removed.id}, removed.access)

    async def _keep_values_of_source(self, removed, deleted=False):
        """The operations of its team go on with the values that they could use until now, and so do those that a schedule starts."""
        for operation in list(self.ram['operations']):
            if operation.source and operation.source.id == removed.id and not removed.belongs_to_other_team(operation.access):
                await operation.keep_values_of(removed, deleted)
        for schedule in self.ram['schedules']:
            task = schedule.task
            if task and task.source and task.source.id == removed.id and \
                    removed.access in (self.Access.APP, schedule.access if task.access == self.Access.APP else task.access):
                task.source = copy.deepcopy(removed)  # as run_scheduler() does it as long as the fact source is stored

    async def _record_access_of_facts(self, source_ids, access):
        """Record the access on the facts and relationships of these sources, except of those that still belong to an
        operation, a fact source or a link that an agent got, and of what belongs to no operation."""
        knowledge_svc = self.get_service('knowledge_svc')
        if knowledge_svc:
            operations = await self.locate('operations')
            in_use = {obj.id for obj in (*operations, *await self.locate('sources'))}
            in_use.update(operation.source.id for operation in operations if operation.source)
            # not the paws: an agent chooses its paw, which may be the id of another object
            in_use.update(link.id for agent in await self.locate('agents') for link in agent.links)
            await knowledge_svc.record_access(source_ids - in_use - {WILDCARD_STRING}, access)

    async def load_ability_file(self, filename, access):
        """Read the abilities of a YAML file and store them; stored ones with the same id are updated.

        An error is logged and not raised. Abilities that stand before it in the file are stored already.

        :param filename: path of the file; a path in `plugins/` also says which plugin the abilities belong to
        :param access: access that the abilities get. For APP and a file in `data/`, the team that was saved for the file counts
        """
        try:
            access = self._get_owner(filename, access)
            for entries in self.strip_yml(filename):
                for ab in entries:
                    if type(ab) is not dict:
                        self.log.error(f'Malformed ability file {filename}. Expected ability entry to be a dictionary, received {type(ab)} instead.')
                        self._note_broken_file(filename, 'an ability in it is no dictionary')
                        continue
                    for name, messages in self.convert_ability_flags(ab).items():
                        self.log.warning(f'Ability {ab.get("id")} in {filename} has the default for "{name}": {" ".join(messages)}')
                    ability_id = ab.pop('id', None)
                    if ability_id is not None and type(ability_id) is not str:
                        ability_id = str(ability_id)
                    name = ab.pop('name', '')
                    description = ab.pop('description', '')
                    tactic = ab.pop('tactic', None)
                    executors = await self.convert_v0_ability_executor(ab)
                    technique_id = self.convert_v0_ability_technique_id(ab)
                    technique_name = self.convert_v0_ability_technique_name(ab)
                    privilege = ab.pop('privilege', None)
                    repeatable = ab.pop('repeatable', False)
                    singleton = ab.pop('singleton', False)
                    requirements = await self.convert_v0_ability_requirements(ab.pop('requirements', None) or [])
                    buckets = ab.pop('buckets', [tactic] if tactic else [])
                    if buckets and (not isinstance(buckets, Iterable) or None in list(buckets)):
                        raise ValueError(f'buckets has to be a list of names, not {buckets!r}.')
                    ab.pop('access', None)
                    plugin = self._get_plugin_name(filename)
                    ab.pop('plugin', plugin)

                    if tactic and tactic not in filename:
                        self.log.warn(f'Tactic for ability={ability_id} is not in the ability file path {filename}.')
                        self.log.warn('Please check that the ability is labeled with the correct tactic and is in the correct location.')

                    stored = await self._create_ability(ability_id=ability_id, name=name, description=description, tactic=tactic,
                                                        technique_id=technique_id, technique_name=technique_name,
                                                        executors=executors, requirements=requirements, privilege=privilege,
                                                        repeatable=repeatable, buckets=buckets, access=access, singleton=singleton,
                                                        plugin=plugin, **ab)
                    self._keep_owner(filename, stored)
        except Exception as e:
            self.log.exception(f'Failed to load ability file {filename}: {e}')
            self._note_broken_file(filename, e)

    @staticmethod
    def convert_ability_flags(ability_data: dict) -> dict:
        """Converts flags given as text in place, as the schema does: "false" would count as true. A value that is neither true nor
        false is taken out, so that the ability has the default. Returns the messages for these values by the names of the flags."""
        errors = {}
        for name, field in Ability.schema.fields.items():
            if isinstance(field, ma.fields.Boolean) and ability_data.get(name) is not None:
                try:
                    ability_data[name] = field.deserialize(ability_data[name])
                except ma.ValidationError as e:
                    del ability_data[name]
                    errors[name] = e.messages
        return errors

    async def read_ability_file(self, filename: str, access: BaseWorld.Access) -> List[Ability]:
        """Make the abilities of a YAML file as load_ability_file does, but store none of them.

        :param filename: path of the file
        :param access: access that the abilities get
        :return: the abilities up to the first error in the file; the log has the error
        """
        reader = copy.copy(self)  # reads into a store of its own, as in load_plugin_data
        reader.ram, reader._owners, reader._loading = copy.deepcopy(self.schema), {}, True
        await reader.load_ability_file(filename, access)
        return reader.ram['abilities']

    async def store_with_file(self, c_object: BaseObject, filename: str) -> BaseObject:
        """Store an object whose file is written already, and save which team the file belongs to, for the next start.

        :param c_object: the object; if its access is APP, it gets the team that was saved for the file, if there is one
        :param filename: path of its file
        :return: the stored object, or None if it was refused; the log has the reason
        """
        c_object.access = self._get_owner(filename, c_object.access)
        stored = await self.store(c_object)
        self._keep_owner(filename, stored)
        return stored

    async def convert_v0_ability_executor(self, ability_data: dict):
        """Checks if ability file follows v0 executor format, otherwise assumes v1 ability formatting."""
        if 'platforms' in ability_data:
            return await self.load_executors_from_platform_dict(ability_data.pop('platforms', dict()))
        return await self.load_executors_from_list(ability_data.pop('executors', []))

    def convert_v0_ability_technique_name(self, ability_data: dict):
        """Checks if ability file follows v0 technique_name format, otherwise assumes v1 ability formatting."""
        if 'technique' in ability_data:
            return ability_data.pop('technique', dict()).get('name')
        return ability_data.pop('technique_name', None)

    def convert_v0_ability_technique_id(self, ability_data: dict):
        """Checks if ability file follows v0 technique_id format, otherwise assumes v1 ability formatting."""
        if 'technique' in ability_data:
            return ability_data.get('technique', dict()).get('attack_id')
        return ability_data.pop('technique_id', None)

    async def convert_v0_ability_requirements(self, requirements_data: list):
        """Checks if ability file follows v0 requirement format, otherwise assumes v1 ability formatting."""
        if requirements_data and 'relationship_match' not in requirements_data[0]:
            return await self._load_ability_requirements(requirements_data)
        return await self.load_requirements_from_list(requirements_data)

    async def read_code(self, code: str) -> str:
        """The code of an executor: the text of the file with that name, or the given text if there is no such file.

        :raises ValidationError: the file is not UTF-8 text.
        """
        code = code.strip()
        file_svc = self.get_service('file_svc')
        _, code_path = await file_svc.find_file_path(code) if code else (None, None)
        if not code_path:
            return code
        _, code_data = await file_svc.read_file(code)
        try:
            return code_data.decode('utf-8').strip()
        except UnicodeDecodeError as e:
            raise ma.ValidationError(f'The code of an ability has to be UTF-8 text, the file {code} is not.', 'code') from e

    async def load_executors_from_platform_dict(self, platforms):
        """Make the executors of an ability from the `platforms` part of its file.

        :param platforms: {platforms: {shells: settings}}; a key can hold several names with commas between them, such as 'darwin,linux'
        :return: list with one executor for each pair of platform and shell
        :raises ValueError: the timeout is no whole number, or the payloads or uploads are no list of names
        :raises marshmallow.ValidationError: `code` names a file that is not UTF-8 text
        """
        executors = []
        for platform_names, platform_executors in platforms.items():
            for executor_names, executor in platform_executors.items():

                command = executor['command'].strip() if executor.get('command') else None
                cleanup = executor['cleanup'].strip() if executor.get('cleanup') else None

                code = await self.read_code(executor['code']) if executor.get('code') else None

                language = executor.get('language')
                build_target = executor.get('build_target')
                payloads = self._get_file_names(executor, 'payloads')
                uploads = self._get_file_names(executor, 'uploads')
                timeout = self._get_timeout(executor)
                variations = executor.get('variations', [])

                parsers = await self._load_executor_parsers(executor.get('parsers', []))

                for platform_name in platform_names.split(','):
                    for executor_name in executor_names.split(','):
                        executors.append(Executor(name=executor_name, platform=platform_name, command=command,
                                                  code=code, language=language, build_target=build_target,
                                                  payloads=payloads, uploads=uploads, timeout=timeout,
                                                  parsers=parsers, cleanup=cleanup, variations=variations))
        return executors

    @staticmethod
    def _get_timeout(executor: dict) -> int:
        """The seconds that a command may take. A step cannot be made with anything else, such as 60s."""
        timeout = executor.get('timeout', 60)
        try:
            return int(timeout)
        except (TypeError, ValueError, OverflowError):
            raise ValueError(f'timeout has to be a whole number of seconds, not {timeout!r}.') from None

    @staticmethod
    def _get_file_names(executor: dict, field: str) -> list:
        """The file names in a field of an executor. Without quotes, a name such as 42 is a number in the file."""
        names = executor.get(field) or []
        if not isinstance(names, list) or not all(isinstance(name, str) for name in names):
            raise ValueError(f'{field} has to be a list of names, not {names!r}. A name that looks like something else, such as 42, needs quotes.')
        return names

    async def load_executors_from_list(self, executors: list):
        return [ExecutorSchema().load(entry) for entry in executors]

    async def load_requirements_from_list(self, requirements: list):
        return [RequirementSchema().load(entry) for entry in requirements]

    async def load_adversary_file(self, filename, access):
        warnings.warn(DEPRECATION_WARNING_LOAD, DeprecationWarning, stacklevel=2)
        await self.load_yaml_file(Adversary, filename, access)

    async def load_source_file(self, filename, access):
        warnings.warn(DEPRECATION_WARNING_LOAD, DeprecationWarning, stacklevel=2)
        await self.load_yaml_file(Source, filename, access)

    async def load_objective_file(self, filename, access):
        warnings.warn(DEPRECATION_WARNING_LOAD, DeprecationWarning, stacklevel=2)
        await self.load_yaml_file(Objective, filename, access)

    async def load_yaml_file(self, object_class, filename, access):
        """Read the objects of a YAML file and store them; stored ones with the same id are updated. Errors of reading and checking are raised.

        :param object_class: class of the objects, such as Adversary or Source
        :param filename: path of the file; a path in `plugins/` also says which plugin the objects belong to
        :param access: access that the objects get. For APP and a file in `data/`, the team that was saved for the file counts
        """
        access = self._get_owner(filename, access)
        for src in self.strip_yml(filename):
            obj = object_class.load(object_class.convert_file_data(src))
            obj.access = access
            obj.plugin = self._get_plugin_name(filename)
            self._keep_owner(filename, await self.store(obj))

    def _get_owner(self, filename, access):
        """The access for the object in a data file. At its start the server loads the files in data/ without a team; the
        owner store has the team of each."""
        if self._owners is None:
            self._owners = self._read_owners()
        return self._owners.get(self._owner_key(filename), access) if access == self.Access.APP else access

    def _keep_owner(self, filename, obj):
        """Write the access of a stored object to the owner store, if its file is in data/ and the store has another one."""
        key = self._owner_key(filename)
        if not obj:  # store() has refused it
            self._note_refused_object(filename)
        elif self._file_of is not None:
            self._file_of[id(obj)] = filename
        if not obj or not key.startswith('data/') or self._owners.get(key, self.Access.APP) == obj.access:
            return
        self._owners[key] = obj.access
        self._owners_to_save = True
        if not self._loading:
            self._save_owners()

    def _save_owners(self):
        """Write the teams of the files in data/ to the owner store, without the shared ones. An error of the disk is only logged."""
        self._owners_to_save = False
        try:
            with open(NEW_OWNER_STORE, 'w', encoding='utf-8') as f:
                json.dump({path: access.name for path, access in self._owners.items() if access != self.Access.APP}, f, indent=1)
            put_in_place(NEW_OWNER_STORE, OWNER_STORE)
        except OSError as e:
            self.log.error('Failed to save the teams of the files in data/: %s' % e)

    def _read_owners(self):
        """Return {path of a file in data/: its access} from the owner store, for the files that still exist. Empty if there is no store or it cannot be read."""
        if not os.path.exists(OWNER_STORE):
            return {}
        try:
            with open(OWNER_STORE, encoding='utf-8') as f:
                return {path: self.Access[name] for path, name in json.load(f).items() if os.path.exists(path)}
        except Exception as e:
            self.log.error('Failed to read %s, objects that are not in the saved state are loaded as shared: %r' % (OWNER_STORE, e))
            return {}

    @staticmethod
    def _owner_key(filename):
        """Return the path in filename in the form that the owner store uses: without '.' and '..' parts, and with '/' on every system."""
        return pathlib.PurePath(os.path.normpath(filename)).as_posix()

    async def create_or_update_everything_adversary(self):
        """Fill the profile with all abilities. Once a user has saved it, it is left as it was saved."""
        if os.path.exists('data/adversaries/%s.yml' % EVERYTHING_ADVERSARY_ID):
            return

        abilities = await self.locate('abilities')
        if abilities is None:
            abilities = []

        atomic_ordering = []
        for ability in abilities:
            try:
                if ability.plugin == 'training':
                    continue

                if ability.access == self.Access.RED or ability.access == self.Access.APP:
                    atomic_ordering.append(ability.ability_id)
            except (AttributeError, TypeError):
                continue

        everything = {
            'id': EVERYTHING_ADVERSARY_ID,
            'name': 'Everything Bagel',
            'description': 'An adversary with all adversary abilities',
            'atomic_ordering': atomic_ordering,
        }

        try:
            obj = Adversary.load(everything)
            obj.access = self.Access.RED
            await self.store(obj)
        except Exception as e:
            self.log.debug(f"Failed to create everything adversary: {e}")

    async def _load(self, plugins=()):
        """Read the data files of the plugins and of data/, then check what was loaded. Files that cannot be read are logged and left out.

        :param plugins: list of Plugin objects, to which one for data/ is added; without any, all enabled plugins with a data folder
        """
        async_tasks = []
        if not plugins:
            plugins = [p for p in await self.locate('plugins') if p.data_dir and p.enabled]
        if not [plugin for plugin in plugins if plugin.data_dir == 'data']:
            plugins.append(Plugin(data_dir='data'))

        if self._owners is None:
            self._owners = self._read_owners()
        self._loading = True
        try:
            for plug in plugins:
                await self._load_plugin(plug, async_tasks)
            await self._finish_tasks(async_tasks)
        finally:
            self._loading = False
        if self._owners_to_save:
            self._save_owners()

        await self._load_extensions()
        await self._load_data_encoders(plugins)
        await self.create_or_update_everything_adversary()
        await self._verify_data_sets()

    async def _load_plugin(self, plug, async_tasks):
        """Read all data files of a plugin, one kind after the other. An error that ends this early is logged and noted for the plugin.

        :param plug: the Plugin, whose name, data_dir and access are used
        :param async_tasks: list that gets the tasks that read the ability files; the caller waits for them with _finish_tasks()
        """
        try:
            await self._load_payloads(plug)
            await self._load_abilities(plug, async_tasks)
            await self._load_objectives(plug)
            await self._load_adversaries(plug)
            await self._load_planners(plug)
            await self._load_sources(plug)
            await self._load_packers(plug)
        except Exception as e:
            self.log.exception(f'Failed to load all data of plugin {plug.name}: {e}')
            self._note_broken_file('plugins/%s/data' % plug.name, e)

    async def _finish_tasks(self, async_tasks):
        """Wait for each task in async_tasks. An error in one is logged at debug level and does not hold up the others."""
        for task in async_tasks:
            try:
                await task
            except Exception as e:
                self.log.debug(repr(e), exc_info=True)

    async def _load_adversaries(self, plugin):
        """Store the adversaries in the data folder of a plugin, also from subfolders, with the access of the plugin. A file that cannot be loaded is logged and noted."""
        for filename in self._find_files('%s/adversaries/**/*.yml' % plugin.data_dir):
            try:
                await self.load_yaml_file(Adversary, filename, plugin.access)
            except Exception as e:
                self.log.error('Failed to load adversary file %s: %s', filename, e)
                self._note_broken_file(filename, e)

    async def _load_abilities(self, plugin, tasks=None):
        """Start one task for each ability file in the data folder of a plugin, also in subfolders.

        :param plugin: the Plugin; its access goes to the abilities
        :param tasks: list that gets the tasks, so that the caller can wait for them
        """
        tasks = [] if tasks is None else tasks
        for filename in self._find_files('%s/abilities/**/*.yml' % plugin.data_dir):
            tasks.append(asyncio.get_event_loop().create_task(self.load_ability_file(filename, plugin.access)))

    @staticmethod
    async def _load_ability_requirements(requirements):
        loaded_reqs = []
        for requirement in requirements:
            for module in requirement:
                loaded_reqs.append(Requirement.load(dict(module=module, relationship_match=requirement[module])))
        return loaded_reqs

    @staticmethod
    async def _load_executor_parsers(parsers):
        ps = []
        for module in parsers:
            ps.append(Parser.load(dict(module=module, parserconfigs=parsers[module])))
        return ps

    async def _load_sources(self, plugin):
        """Store the fact sources in the data folder of a plugin with the access of the plugin. A file that cannot be loaded is logged and noted."""
        for filename in self._find_files('%s/sources/*.yml' % plugin.data_dir):
            try:
                await self.load_yaml_file(Source, filename, plugin.access)
            except Exception as e:
                self.log.error('Failed to load source file %s: %s: %s', filename, type(e).__name__, e)
                self._note_broken_file(filename, e)

    async def _load_objectives(self, plugin):
        """Store the objectives in the data folder of a plugin with the access of the plugin.

        If a file cannot be loaded, its objectives are blocked, so that no operation runs without the limits in them.
        """
        for filename in self._find_files('%s/objectives/*.yml' % plugin.data_dir):
            try:
                await self.load_yaml_file(Objective, filename, plugin.access)
            except Exception as e:
                self.log.error('Objective file %s cannot be read, operations that use it will not start: %s', filename, e)
                self._note_broken_file(filename, e)
                for objective_id in self._get_objective_ids(filename):
                    await self._block_objective(objective_id, self._get_owner(filename, plugin.access), self._get_plugin_name(filename))

    def _get_objective_ids(self, filename):
        """Get the ids in an objective file that cannot be loaded; the name of the file if it has none."""
        file_id = pathlib.PurePath(filename).stem
        try:
            return [str(objective.get('id') or file_id) for objective in self.strip_yml(filename)] or [file_id]
        except Exception:
            return [file_id]

    async def _block_objective(self, objective_id, access, plugin):
        """Keep an objective whose file cannot be read from being used, so that no operation runs without its limits."""
        if not await self.locate('objectives', match=dict(id=objective_id)):
            objective = Objective(id=objective_id, description='The file of this objective cannot be read.',
                                  name='default' if objective_id == DEFAULT_OBJECTIVE_ID else objective_id)
            objective.access, objective.plugin = access, plugin
            await self.store(objective)
        for objective in await self.locate('objectives', match=dict(id=objective_id)):
            objective.block(Objective.why_blocked)

    async def _load_payloads(self, plugin):
        """Add the payload settings of a plugin, from its payloads/*.yml files, to the settings and the file service.

        It also keeps what the plugin added and replaced, so that this can be undone when the plugin is turned off. A file that cannot be loaded is logged and noted.
        """
        payload_config = dict(
            standard_payloads=dict(),
            special_payloads=dict(),
            extensions=dict(),
        )
        functions = self.get_service('file_svc').special_payloads
        before = dict(functions)
        for filename in self._find_files('%s/payloads/*.yml' % plugin.data_dir):
            try:
                standard_payloads, special_payloads, extensions = self._read_payload_sections(filename).values()
                payload_config[PAYLOADS_CONFIG_STANDARD_KEY].update(standard_payloads)
                if special_payloads:
                    await self._apply_special_payload_hooks(special_payloads)
                    payload_config[PAYLOADS_CONFIG_SPECIAL_KEY].update(special_payloads)
                if extensions:
                    await self._apply_special_extension_hooks(extensions)
                    payload_config[PAYLOADS_CONFIG_EXTENSIONS_KEY].update(extensions)
                without = ', '.join(str(name) for name in (*special_payloads, *extensions) if name not in functions)
                if without:
                    self.log.warning('Payload file %s: no function was found for %s', filename, without)
                    self._note_broken_file(filename, 'no function was found for %s' % without)
            except Exception as e:
                self.log.error('Failed to load all of payload file %s: %s: %s', filename, type(e).__name__, e)
                self._note_broken_file(filename, e)
        self._note_replaced_payloads(payload_config)
        self._plugin_payloads[plugin.name] = payload_config
        self._plugin_payload_functions.setdefault(plugin.name, {}).update(  # reading the files again can add the same function
            {name: function for name, function in functions.items() if before.get(name) is not function})
        self._update_payload_config(payload_config, plugin.name)

    def _note_replaced_payloads(self, updates):
        """Keep the entries of the payload settings that these replace, except those that a plugin has brought."""
        for section, entries in updates.items():
            current, replaced = self.get_config(name='payloads').get(section) or {}, self._replaced_payloads[section]
            for name, entry in entries.items():
                of_plugins = [sections[section][name] for sections in self._plugin_payloads.values() if name in sections[section]]
                if not of_plugins:
                    replaced.pop(name, None)  # it is from an earlier time
                if name in current and current[name] not in [entry, *of_plugins]:
                    replaced[name] = current[name]

    def _update_payload_config(self, updates, curr_plugin_name):
        payload_config = self.get_config(name='payloads')
        curr_standard_payloads = payload_config.get(PAYLOADS_CONFIG_STANDARD_KEY, dict())
        curr_special_payloads = payload_config.get(PAYLOADS_CONFIG_SPECIAL_KEY, dict())
        curr_extensions = payload_config.get(PAYLOADS_CONFIG_EXTENSIONS_KEY, dict())
        new_standard_payloads = updates.get(PAYLOADS_CONFIG_STANDARD_KEY, dict())
        new_special_payloads = updates.get(PAYLOADS_CONFIG_SPECIAL_KEY, dict())
        new_extensions = updates.get(PAYLOADS_CONFIG_EXTENSIONS_KEY, dict())

        self._check_payload_overlaps(curr_standard_payloads, new_standard_payloads, PAYLOADS_CONFIG_STANDARD_KEY,
                                     curr_plugin_name)
        self._check_payload_overlaps(curr_special_payloads, new_special_payloads, PAYLOADS_CONFIG_SPECIAL_KEY,
                                     curr_plugin_name)
        self._check_payload_overlaps(curr_extensions, new_extensions, PAYLOADS_CONFIG_EXTENSIONS_KEY, curr_plugin_name)

        payload_config[PAYLOADS_CONFIG_STANDARD_KEY] = {**curr_standard_payloads, **new_standard_payloads}
        payload_config[PAYLOADS_CONFIG_SPECIAL_KEY] = {**curr_special_payloads, **new_special_payloads}
        payload_config[PAYLOADS_CONFIG_EXTENSIONS_KEY] = {**curr_extensions, **new_extensions}
        self.apply_config(name='payloads', config=payload_config)

    def _check_payload_overlaps(self, old_dict, new_dict, config_section_name, curr_plugin_name):
        overlap = set(old_dict).intersection(new_dict)
        for payload in overlap:
            if old_dict[payload] != new_dict[payload]:
                self.log.warning('Config for %s already exists in the %s section of the payloads config and will be '
                                 'overridden using new payload config data from plugin %s', payload,
                                 config_section_name, curr_plugin_name)

    async def _load_planners(self, plugin):
        """Store the planners in the data folder of a plugin with the access of the plugin. A file that cannot be loaded is logged and noted."""
        for filename in self._find_files('%s/planners/*.yml' % plugin.data_dir):
            try:
                await self.load_yaml_file(Planner, filename, plugin.access)
            except Exception as e:
                self.log.error('Failed to load planner file %s: %s: %s', filename, type(e).__name__, e)
                self._note_broken_file(filename, e)

    async def _load_extensions(self):
        """Offer each entry in the `extensions` section of the payload settings to the file service, which takes only those that are functions."""
        payload_config = self._app_configuration.get("payloads", {})
        extensions_config = payload_config.get("extensions", {})
        for entry in extensions_config:
            try:
                await self.get_service('file_svc').add_special_payload(entry, extensions_config[entry])
            except Exception:
                self.log.debug("Failed to load payload extensions")

    async def _load_packers(self, plugin):
        """Import the packer modules of a plugin and give the file service those whose check_dependencies() says that they can run. A module that fails is logged and noted."""
        plug_packers = dict()
        for module in self._find_files('plugins/%s/app/packers/**.py' % plugin.name):
            try:
                packer = import_module(module.replace('/', '.').replace('\\', '.').replace('.py', ''))
                if await packer.check_dependencies(self.get_service('app_svc')):
                    plug_packers[packer.name] = packer
            except Exception as e:
                self.log.error('Failed to load packer file %s: %s: %s', module, type(e).__name__, e)
                self._note_broken_file(module, e)
        self.get_service('file_svc').packers.update(plug_packers)

    async def _load_data_encoders(self, plugins):
        """Store the data encoder of each module in app/data_encoders of core and of these plugins. A module that cannot be loaded is logged and noted."""
        glob_paths = ['app/data_encoders/**.py'] + \
                     ['plugins/%s/app/data_encoders/**.py' % plugin.name for plugin in plugins]
        for glob_path in glob_paths:
            for module_path in self._find_files(glob_path):
                try:
                    imported_module = import_module(module_path.replace('/', '.').replace('\\', '.').replace('.py', ''))
                    encoder = imported_module.load()
                    self._keep_owner(module_path, await self.store(encoder))
                except Exception as e:
                    self.log.error('Failed to load data encoder file %s: %s: %s', module_path, type(e).__name__, e)
                    self._note_broken_file(module_path, e)

    async def _create_ability(self, ability_id, name=None, description=None, tactic=None, technique_id=None,
                              technique_name=None, executors=None, requirements=None, privilege=None,
                              repeatable=False, buckets=None, access=None, singleton=False, plugin='', **kwargs):
        ability = Ability(ability_id=ability_id, name=name, description=description, tactic=tactic,
                          technique_id=technique_id, technique_name=technique_name, executors=executors,
                          requirements=requirements, privilege=privilege, repeatable=repeatable, buckets=buckets,
                          access=access, singleton=singleton, plugin=plugin, **kwargs)
        return await self.store(ability)

    async def _apply_special_extension_hooks(self, special_extensions):
        for k, v in special_extensions.items():
            if len(v.split('.')) > MIN_MODULE_LEN:
                try:
                    mod = __import__('.'.join(v.split('.')[:-1]), fromlist=[v.split('.')[-1]])
                    handle = getattr(mod, v.split('.')[-1])
                    self.get_service('file_svc').special_payloads[k] = handle
                except AttributeError:
                    self.log.error('Unable to properly load {} for payload {} from string.'.format(k, v))
                except ModuleNotFoundError:
                    self.log.warning('Unable to properly load {} for payload {} due to failed import'.format(k, v))
            else:
                self.log.warning('Unable to decipher target function from string {}.'.format(v))

    async def _apply_special_payload_hooks(self, special_payloads):
        for k, v in special_payloads.items():
            await self.get_service('file_svc').add_special_payload(k, getattr(self.get_service(v['service']),
                                                                              v['function']))

    async def _verify_data_sets(self):
        await self._verify_abilities()
        await self._verify_default_objective_exists()
        await self._verify_adversary_profiles()

    async def _verify_abilities(self):
        """Fill in the required fields that an ability lacks, and log each payload that an ability names but that cannot be found."""
        special_extensions = [special_payload for special_payload in
                              self.get_service('file_svc').special_payloads if special_payload.startswith('.')]
        for ability in await self.locate('abilities'):
            self.fill_required_fields(ability)
            try:
                await self._verify_payloads(ability, special_extensions)
            except Exception as e:
                self.log.error('Failed to look for the payloads of ability %s: %r', ability.ability_id, e)

    def fill_required_fields(self, ability: Ability) -> None:
        """Give the name, description, tactic, technique id and technique name of an ability the text 'auto-generated' where they are empty.

        :param ability: the ability, changed in place; each filled field is logged as a warning
        """
        for field in ('name', 'description', 'tactic', 'technique_id', 'technique_name'):
            if not getattr(ability, field):
                setattr(ability, field, 'auto-generated')
                self.log.warning('Missing required field in ability %s: %s' % (ability.ability_id, field))

    async def _verify_payloads(self, ability, special_extensions):
        """Log a warning for each payload of an ability that cannot be found.

        :param ability: the Ability; what its own code builds is not looked for
        :param special_extensions: file endings such as '.donut', whose payloads are made when an agent asks for them
        """
        for executor in ability.executors:
            for payload in executor.payloads:
                payload_name = payload
                if self.is_uuid4(payload):
                    payload_name, _ = self.get_service('file_svc').get_payload_name_from_uuid(payload)
                if (executor.code and payload_name == executor.build_target) or \
                        any(payload_name.endswith(extension) for extension in special_extensions):
                    continue
                _, path = await self.get_service('file_svc').find_file_path(payload_name)
                if not path:
                    self.log.warning('Payload referenced in %s but not found: %s', ability.ability_id, payload)

    async def _verify_default_objective_exists(self):
        """Make the default objective if there is none. It is known by its id, because a user can give it another name."""
        if not await self.locate('objectives', match=dict(id=DEFAULT_OBJECTIVE_ID)) and \
                not await self.locate('objectives', match=dict(name='default')):
            await self.store(Objective(id=DEFAULT_OBJECTIVE_ID, name='default',
                                       description='This is a default objective that runs forever.', goals=[Goal()]))

    async def _verify_adversary_profiles(self):
        for adv in await self.locate('adversaries'):
            adv.verify(log=self.log, abilities=self.ram['abilities'], objectives=self.ram['objectives'])

    def _get_plugin_name(self, filename):
        """Return the name of the folder after `plugins` in the path filename, or '' if the file belongs to no plugin."""
        path_components = pathlib.PurePath(filename).parts
        num_parts = len(path_components)
        for i, part in enumerate(path_components):
            if part == 'plugins' and i < num_parts - 1:
                return path_components[i + 1]
        return ''

    async def get_facts_from_source(self, fact_source_id):
        """Return the facts of the fact source with the id fact_source_id. The list is empty if there is none, or more than one, which is logged."""
        fact_sources = await self.locate('sources', match=dict(id=fact_source_id))
        if len(fact_sources) == 0:
            return []
        elif len(fact_sources) > 1:
            self.log.error('Found multiple fact sources with the same id %s', fact_source_id)
            return []
        return fact_sources[0].facts

    async def locate_by_fact_source(self, source_id: str) -> list:
        """Find the operations and fact sources with the id source_id, which facts name as their source and relationships as their origin.

        :param source_id: the id
        :return: list of the operations first, then the fact sources
        """
        return [obj for name in ('operations', 'sources') for obj in await self.locate(name, match=dict(id=source_id))]

    async def is_fact_source_id(self, source_id: str, access: BaseWorld.Access) -> bool:
        """Tell whether an id is taken, so that a new operation or fact source with it would get facts of something else.

        :param source_id: the id to look for
        :param access: access of the new object
        :return: True if an operation, a fact source, an agent or a link of an agent has the id, or if it is a fact source in an operation of the other team
        """
        return bool(await self.locate_by_fact_source(source_id)) or \
            any(source_id in (agent.paw, *(link.id for link in agent.links)) for agent in await self.locate('agents')) or \
            any(operation.source and operation.source.id == source_id and operation.belongs_to_other_team(access)
                for operation in await self.locate('operations'))
