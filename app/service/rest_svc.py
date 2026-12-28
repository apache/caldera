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

import contextlib
import copy
import glob
import itertools
import json
import os
import pathlib
import tempfile
import uuid
import re
import logging

import marshmallow as ma
import yaml
from aiohttp import web

from app.objects.c_adversary import Adversary, DEFAULT_OBJECTIVE_ID
from app.objects.c_objective import Objective
from app.objects.c_operation import Operation
from app.objects.c_ability import Ability, AbilitySchema, MANUAL_COMMAND
from app.objects.c_planner import Planner
from app.objects.c_source import Source
from app.objects.c_schedule import Schedule
from app.objects.secondclass.c_executor import Executor
from app.objects.secondclass.c_link import Link
from app.objects.secondclass.c_fact import Fact
from app.service.interfaces.i_rest_svc import RestServiceInterface
from app.utility.background_task import run_in_background
from app.utility.base_service import BaseService
from app.utility.config_util import CONTACT_SECRETS, PLAIN_NAME_RULE, is_plain_name, select_ability_ids, write_file
from app.utility.object_files import FILE_TYPE, can_be_file_name, find_object_file
from app.utility.older_interface import names_callers

# The fields of an ability that the legacy API and older files have, and the names that the v2 API writes for the same values. A
# file can have a value only under one of its names.
V2_NAMES = dict(platforms=('executors',), technique=('technique_id', 'technique_name'))


@names_callers
class RestService(RestServiceInterface, BaseService):
    """The service that creates, changes, shows and deletes objects for core's managers and for plugins.

    Most methods take the caller's access as a mapping such as {'access': (group, ...)}. Without a group in it nothing is allowed; None stands for trusted code of the server.
    """

    def __init__(self):
        """Register this as `rest_svc`, and keep the messages of asyncio below a warning out of the log."""
        logging.getLogger('asyncio').setLevel(logging.WARNING)
        self.log = self.add_service('rest_svc', self)

    @staticmethod
    def _names_no_group(access):
        """Takes the caller's access -> True when it is a mapping that names no group ({}, no 'access' key, or an
        empty one). Such a caller is denied: only access=None, the trusted in-process path, skips the access check."""
        return access is not None and not access.get('access')

    @staticmethod
    def _access_as_criteria(access):
        """Takes the caller's access -> the same mapping with its groups as a tuple, the form BaseObject.match reads as
        several allowed values (in-process callers pass a list); None stays None."""
        if access is not None and isinstance(access.get('access'), list):
            return dict(access, access=tuple(access['access']))
        return access

    @staticmethod
    def _is_file_id(value):
        """True when value can name an object's file under data/: letters, digits, '-' and '_' only, and not too many of them."""
        return isinstance(value, str) and re.fullmatch(r'[a-zA-Z0-9_-]+', value) is not None and can_be_file_name(value + FILE_TYPE)

    @staticmethod
    def _check_required(data, *names):
        """Raises ValidationError if a request does not have one of these fields."""
        missing = {name: ['Missing data for required field.'] for name in names if name not in data}
        if missing:
            raise ma.ValidationError(missing)

    @staticmethod
    def _get_items(data):
        """Takes the data of a legacy save -> the list of its items. Raises ValidationError, before anything is written, if
        'bulk' is not a list or an item is not an object."""
        items = data.get('bulk') or [data]
        if not isinstance(items, list):
            raise ma.ValidationError(dict(bulk=['Not a valid list.']))
        wrong = {position: ['Invalid input type.'] for position, item in enumerate(items) if not isinstance(item, dict)}
        if wrong:
            raise ma.ValidationError(dict(bulk=wrong))
        return items

    async def _check_file_ids(self, ram_key, id_field, items):
        """Raises HTTPBadRequest, before anything is written, if an item of a legacy save gives an id that cannot
        name a file. An item without an id gets a new uuid. A stored object keeps an id that a new one cannot have."""
        for item in items:
            item_id = item.get('id') if isinstance(item, dict) else None
            if item_id and not self._is_file_id(item_id) and not (
                    isinstance(item_id, str) and can_be_file_name(item_id + FILE_TYPE)
                    and await self.get_service('data_svc').locate(ram_key, match={id_field: item_id})):
                raise web.HTTPBadRequest(body='An id may contain only letters, digits, "-" and "_", and has to fit into the name of a file')

    async def _check_code_files(self, abilities):
        """Raises ValidationError, before anything is written, if the code of an ability is in a file that is not text."""
        platforms = [ability.get('platforms') for ability in abilities if isinstance(ability, dict)]
        by_name = [executors for platform in platforms if isinstance(platform, dict) for executors in platform.values()]
        for executor in [executor for executors in by_name if isinstance(executors, dict) for executor in executors.values()]:
            if isinstance(executor, dict) and isinstance(executor.get('code'), str):
                await self.get_service('data_svc').read_code(executor['code'])

    async def _check_stored_access(self, ram_key, id_field, items, access):
        """Takes a store key, its id field, the items of a legacy save and the caller's access -> raises HTTPForbidden,
        before anything is saved, when an item's id names a stored object the caller's access does not match.
        access=None, the trusted in-process path, is not checked."""
        if access is None:
            return
        criteria = self._access_as_criteria(access)
        for item in items:
            item_id = item.get('id') if isinstance(item, dict) else None
            if not item_id:
                continue
            stored = await self.get_service('data_svc').locate(ram_key, match={id_field: item_id})
            if stored and (self._names_no_group(criteria) or not all(obj.match(criteria) for obj in stored)):
                raise web.HTTPForbidden(body='Cannot modify %s due to insufficient permissions' % ram_key)

    async def persist_adversary(self, access, data):
        """Persist adversaries. Accepts single adversary or bulk set of adversaries.
        For bulk, supply dict of form {"bulk": [{<adversary>}, {<adversary>},...]}.
        """
        data = self._get_items(data)
        await self._check_file_ids('adversaries', 'adversary_id', data)
        await self._check_stored_access('adversaries', 'adversary_id', data, access)
        for adv in data:
            if isinstance(adv.get('phases'), dict):  # The name of the steps in older versions.
                Adversary.schema.phase_to_atomic_ordering(adv)
            if not isinstance(adv.get('atomic_ordering'), list):  # A text would be saved letter by letter.
                raise ma.ValidationError(dict(atomic_ordering=['Not a valid list.']))
            adv['atomic_ordering'] = [self._entry_to_step(entry) for entry in adv['atomic_ordering']]
            if 'objective' in adv:
                adv['objective'] = self._entry_to_objective(adv['objective'])
        self._check_items(Adversary, data)
        r = []
        for adv in data:
            r.extend(await self._persist_adversary(access, adv))
        return r

    async def update_planner(self, data):
        """Give a planner new stopping conditions, in memory and in its file.

        :param data: 'name' of the planner and 'stopping_conditions', a list of facts of which the trait and the value are used
        :raises marshmallow.ValidationError: the conditions are missing or are no list of facts, or the planner could not be loaded again with them
        :raises aiohttp.web.HTTPBadRequest: there is no planner with this name
        """
        self._check_required(data, 'stopping_conditions')
        found = await self.get_service('data_svc').locate('planners', dict(name=data.get('name')))
        if not found:
            raise web.HTTPBadRequest(body='Choose a planner: there is none with the given name')
        planner = found[0]
        planner_id = planner.planner_id
        file_path = await self._get_file_path(planner_id)
        try:
            planner_dict = await self._read_from_yaml(file_path)
        except FileNotFoundError:  # The data of a planner without a file comes from memory, as in the v2 API.
            planner_dict = Planner.load_schema.dump(planner)
        conditions = self._get_stopping_conditions(data)
        planner_dict['stopping_conditions'] = [dict(trait=fact.trait, value=fact.value) for fact in conditions]
        Planner.load(planner_dict)  # The file stays as it is if the next start could not read the new one.
        await self._write_to_yaml(file_path, planner_dict)
        planner.stopping_conditions = conditions
        await self.get_service('data_svc').store(planner)

    async def persist_ability(self, access, data):
        """Persist abilities. Accepts single ability or bulk set of abilities.
        For bulk, supply dict of form {"bulk": [{<ability>}, {<ability>},...]}.
        """
        data = self._get_items(data)
        await self._check_file_ids('abilities', 'ability_id', data)
        await self._check_stored_access('abilities', 'ability_id', data, access)
        await self._check_code_files(data)
        contents = []  # of the files: all are checked before the first one is written
        for ab in data:
            earlier = next((content for content in reversed(contents) if content and content['id'] == ab.get('id')), None)
            contents.append(await self._get_ability_content(ab, earlier))
        return [await self._persist_ability(access, content) if content else [] for content in contents]

    async def persist_source(self, access, data):
        """Persist sources. Accepts single source or bulk set of sources.
        For bulk, supply dict of form {"bulk": [{<sourc>}, {<source>},...]}.
        """
        data = self._get_items(data)
        await self._check_file_ids('sources', 'id', data)
        await self._check_stored_access('sources', 'id', data, access)
        data_svc = self.get_service('data_svc')
        for source in data:
            source_id = source.get('id') if isinstance(source, dict) else None
            if source_id and not await data_svc.locate('sources', match=dict(id=source_id)) and \
                    await data_svc.is_fact_source_id(source_id, self._get_allowed_from_access(access)):
                raise web.HTTPBadRequest(body='The id is in use already, choose another one for the fact source')
        self._check_items(Source, data)
        r = []
        for source in data:
            r.extend(await self._persist_source(access, source))
        return r

    async def persist_objective(self, access, data):
        """Persist objectives. Accepts single objective or a bulk set of objectives.
        For bulk, supply dict of form {"bulk": [{objective}, ...]}.
        """
        data = self._get_items(data)
        await self._check_file_ids('objectives', 'id', data)
        await self._check_stored_access('objectives', 'id', data, access)
        for obj in data:
            await self._keep_limits(obj)
        self._check_items(Objective, data)
        for obj in data:
            errors = Objective.schema.validate(copy.deepcopy(obj))  # narrower than what a file may hold
            if errors:
                raise ma.ValidationError(errors)
        r = []
        for obj in data:
            r.extend(await self._persist_objective(access, obj))
        return r

    async def delete_agent(self, data, access=None):
        """Take agents out of the memory of the server.

        :param data: fields that an agent must have, with their values; it has to hold the paw unless access is None
        :param access: access of the caller; if it does not cover every agent that is found, none is removed
        :return: always the same text, also if nothing was removed
        """
        if access is None:
            await self.get_service('data_svc').remove('agents', data)
        else:
            search = await self._search_for_named_objects('agents', 'paw', data, access)
            if search is not None:
                await self.get_service('data_svc').remove('agents', search)
        return 'Delete action completed'

    async def delete_ability(self, data, access=None):
        """Delete an ability from memory, and its file, also when that belongs to a plugin.

        :param data: fields that the ability must have, with their values; its ability_id names the file
        :param access: access of the caller; if it does not cover every ability that is found, none is deleted
        :return: always the same text, also if nothing was deleted
        """
        return await self._delete_data_from_memory_and_disk(ram_key='abilities', identifier='ability_id',
                                                            data=data, access=access)

    async def delete_adversary(self, data, access=None):
        """Delete an adversary from memory, and its file, also when that belongs to a plugin.

        :param data: fields that the adversary must have, with their values; its adversary_id names the file
        :param access: access of the caller; if it does not cover every adversary that is found, none is deleted
        :return: always the same text, also if nothing was deleted
        """
        return await self._delete_data_from_memory_and_disk(ram_key='adversaries', identifier='adversary_id',
                                                            data=data, access=access)

    async def delete_operation(self, data, access=None):
        """Delete operations with their result files, their facts and relationships, and the fact source that was saved for them.

        :param data: fields that an operation must have, with their values; it has to hold the id unless access is None. Empty data deletes nothing
        :param access: access of the caller; if it does not cover every operation that is found, none is deleted
        :return: always the same text, also if nothing was deleted
        """
        # No-op when the caller supplied no criteria. With a caller's access the data must name the operation's
        # id; the trusted in-process path (access=None) may delete by any field, e.g. by name (training).
        if not data:
            return 'Delete action completed'
        data_svc = self.get_service('data_svc')
        search = data if access is None else await self._search_for_named_objects('operations', 'id', data, access)
        operations = await data_svc.locate('operations', match=search) if search is not None else []
        if not operations:
            return 'Delete action completed'
        for operation in operations:
            op_id = str(operation.id)
            link_ids = {str(link.id) for link in operation.chain}
            self._remove_operation_files(op_id, link_ids)  # first: if it fails, the operation can be deleted again
            await data_svc.remove('operations', dict(id=op_id))
            # a source with the operation's id belongs to it only when it has the operation's access
            if any(s.access == operation.access for s in await data_svc.locate('sources', match=dict(id=op_id))):
                await data_svc.remove('sources', dict(id=op_id))
            await self._delete_facts_of_operation(operation)  # last: a source with the operation's id keeps them in use
        return 'Delete action completed'

    async def _delete_facts_of_operation(self, operation):
        """Deletes the facts and relationships of a removed operation, not what else a search for its id finds: that
        of other teams, and that of no operation."""
        knowledge_svc = self.get_service('knowledge_svc')
        found = await knowledge_svc.get_facts(criteria=dict(source=operation.id))
        own = tuple(f._knowledge_id for f in found if f.source == operation.id and f.access == operation.access)
        await knowledge_svc.delete_fact(criteria=dict(_knowledge_id=own))
        found = await knowledge_svc.get_relationships(criteria=dict(origin=operation.id))
        own = tuple(r._knowledge_id for r in found if r.origin == operation.id and r.access == operation.access)
        await knowledge_svc.delete_relationship(criteria=dict(_knowledge_id=own))

    async def display_objects(self, object_name, data):
        """List stored objects in the form that users see. An adversary shows its abilities and its objective in full instead of their ids.

        :param object_name: name of the list in the data service, such as 'abilities' or 'adversaries'
        :param data: fields that an object must have, with their values; an 'access' in it also limits what an adversary shows
        :return: list of dictionaries
        """
        results = [o.display for o in await self.get_service('data_svc').locate(object_name, match=data)]
        return await self._explode_display_results(object_name, results, data)

    async def display_result(self, data, access=None):
        """Takes {'link_id'} and the caller's access -> {link, output}; 404 unknown link, 403 not an owner."""
        self._check_required(data, 'link_id')
        link_id = str(data.pop('link_id'))
        link = await self._get_authorized_link(link_id, access,
                                               'Cannot view result due to insufficient permissions')
        try:
            content = self.get_service('file_svc').read_result_file('%s' % link_id)
            return dict(link=link.display, output=content)
        except FileNotFoundError:
            return dict(link=link.display, output='')

    async def _get_authorized_link(self, link_id, access, forbidden_message):
        """Takes a link id, the caller's access dict and the 403 text -> the Link if the caller may act on it.

        Ownership is decided by link id (compared as strings): the operations whose chain or potential links
        hold that id own it, and so does any agent holding a DIFFERENT object with that id (so the same link held
        by an operation and an agent is decided by the operation); if no operation holds it, the agents whose
        links hold it own it (direct tasking). Every owner must match the caller: for an id duplicated across
        owners, a mismatch with any of them denies access. access=None is the trusted
        in-process path; an empty access ({} or no groups) is denied. Raises HTTPNotFound for an unknown id and
        HTTPForbidden otherwise. Logs the decision at DEBUG (never the command or output).
        """
        link = await self.get_service('app_svc').find_link(link_id)
        if link is None:
            raise web.HTTPNotFound(body='Link not found')
        if access is None:
            return link
        if not access.get('access'):
            self.log.debug('link %s: deny (empty access)', link.id)
            raise web.HTTPForbidden(body=forbidden_message)
        data_svc = self.get_service('data_svc')
        sid = str(link.id)
        op_links = []
        owners = []
        for op in await data_svc.locate('operations'):
            held = [lnk for lnk in itertools.chain(op.chain, op.potential_links) if str(lnk.id) == sid]
            if held:
                owners.append(op)
                op_links.extend(held)
        kind = 'operation' if owners else 'agent'
        for agent in await data_svc.locate('agents'):
            held = [lnk for lnk in agent.links if str(lnk.id) == sid]
            if any(not any(lnk is ol for ol in op_links) for lnk in held):
                owners.append(agent)
        allowed = bool(owners) and all(owner.match(access) for owner in owners)
        self.log.debug('link %s: %s (%d %s owner(s), caller access %s)', link.id, 'allow' if allowed else 'deny',
                       len(owners), kind, access.get('access'))
        if not allowed:
            raise web.HTTPForbidden(body=forbidden_message)
        return link

    async def display_operation_report(self, data, access=None):
        """Get the report of an operation, or its event log.

        :param data: 'op_id'; 'format', which is 'full-report' (the default) or 'event-logs'; 'agent_output', true to include the output of the commands
        :param access: access of the caller
        :return: the report as a dictionary, the event log as a list, or an empty text for any other format
        :raises marshmallow.ValidationError: there is no 'op_id'
        :raises aiohttp.web.HTTPNotFound: there is no such operation
        :raises aiohttp.web.HTTPForbidden: the operation is outside the access of the caller
        """
        self._check_required(data, 'op_id')
        op_id = data.pop('op_id')
        operations = await self.get_service('data_svc').locate('operations', match=dict(id=op_id))
        if not operations:
            raise web.HTTPNotFound(body='Operation not found')
        op = operations[0]
        if self._names_no_group(access) or (access is not None and not op.match(access)):
            raise web.HTTPForbidden(body='Cannot view operation report due to insufficient permissions')
        report_format = data.pop('format', 'full-report')
        if report_format == 'full-report':
            generator_func = op.report
        elif report_format == 'event-logs':
            generator_func = op.event_logs
        else:
            self.log.error('Unsupported operation report format requested: %s' % report_format)
            return ''
        return await generator_func(file_svc=self.get_service('file_svc'), data_svc=self.get_service('data_svc'),
                                    output=data.get('agent_output'))

    async def download_contact_report(self, contact, access=None):
        """Get what the agents of one contact were given to run.

        :param contact: a mapping whose 'contact' is the name of a contact as the report has it, such as 'HTTP'
        :param access: access of the caller; the entries of other agents are left out
        :return: a dictionary whose 'contacts' has the list of entries, or an empty dictionary if the report does not have this contact
        """
        contact_svc, name = self.get_service('contact_svc'), contact.get('contact')
        return dict(contacts=contact_svc.get_report(name, access) if name in contact_svc.report else dict())

    async def update_agent_data(self, data, access=None):
        """Change the settings of an agent or, without a paw, the defaults for all new agents.

        :param data: 'paw' and the settings of the agent that change; without a paw, all the defaults that _update_global_props() takes
        :param access: access of the caller
        :return: the agent as users see it, or the whole configuration for agents; None if the caller has no such agent or no access at all
        :raises marshmallow.ValidationError: an agent has no such setting, or it cannot have this value
        :raises aiohttp.web.HTTPBadRequest: a default cannot have this value
        """
        if self._names_no_group(access):
            return None
        paw = data.pop('paw', None)
        if paw is None:
            await self._update_global_props(access, **data)
            return self.get_config(name='agents')
        for agent in await self.get_service('data_svc').locate('agents', match={'paw': paw, **(access or {})}):
            await agent.gui_modification(**data)
            return agent.display

    async def update_chain_data(self, data, access=None, requester=(None, None)):
        """Takes {'link_id', 'status', 'command'?}, the caller's access and who asks (name, type) -> sets them; 404 unknown,
        403 not owner, 400 for a status that no link has."""
        self._check_required(data, 'link_id', 'status')
        link = await self._get_authorized_link(data.pop('link_id'), access,
                                               'Cannot modify link due to insufficient permissions')
        self._check_status(link, data['status'])
        if data.get('command'):
            self._check_command(data['command'])
            link.command = data['command']
        link.change_status(data['status'], requester)
        return ''

    @staticmethod
    def _check_status(link, status):
        """Raises HTTPBadRequest for a status that no link has."""
        if not link.is_valid_status(status):
            raise web.HTTPBadRequest(body='status must be one of {}'.format(list(link.states.values())))

    def _check_command(self, command):
        """Raises ValidationError for a command that is not in base64. No operation that has it could be shown."""
        try:
            self.decode_bytes(command)
        except (TypeError, ValueError):
            raise ma.ValidationError(dict(command=['Not a text in base64.']))

    async def create_operation(self, access, data):
        """Create an operation, store it and start it in the background.

        What data leaves out gets its default: adversary_id, the names of planner and source, group, state, jitter, obfuscator, visibility, autonomous, auto_close,
        use_learning_parsers.

        :param access: access of the caller, which decides the team of the operation
        :param data: 'name' and any of the fields above; most of them are taken out of it
        :return: list with the new operation as users see it
        :raises marshmallow.ValidationError: there is no name, or the adversary or the objective does not allow a start
        :raises aiohttp.web.HTTPBadRequest: one of the other values cannot be used
        """
        operation = await self._build_operation_object(access, data)
        start_error = await operation.get_start_error(self.get_service('data_svc'))
        if start_error:
            raise ma.ValidationError(start_error)
        operation.set_start_details()
        await self.get_service('data_svc').store(operation)
        run_in_background(operation.run(self.get_services()), 'The operation %s' % operation.name)
        return [operation.display]

    async def create_schedule(self, access, data):
        """Takes the caller's access and {'operation': {...}, 'schedule': {'hour', 'minute'}} -> stores a Schedule
        that starts the operation every day at that time, as a cron expression (the form the scheduler and
        /api/v2/schedules use). 400 unless hour is an int 0-23 and minute an int 0-59.
        """
        cron = self._daily_cron(data.get('schedule'))
        if not isinstance(data.get('operation'), dict):
            raise ma.ValidationError(dict(operation=['A schedule needs the operation that it starts, as an object.']))
        operation = await self._build_operation_object(access, data['operation'])
        schedule_id = str(uuid.uuid4())
        schedules = await self.get_service('data_svc').locate('schedules', match=dict(id=schedule_id))
        if schedules:
            self.log.debug('A Schedule with the id "%s" already exists, skipping' % schedule_id)
        else:
            schedule = Schedule(schedule=cron, task=operation, id=schedule_id)
            schedule.access = operation.access   # owned like a v2 schedule: by the caller's access
            scheduled = await self.get_service('data_svc').store(schedule)
            self.log.debug('Scheduled new operation (%s) for %s' % (operation.name, scheduled.schedule))

    @staticmethod
    def _daily_cron(when):
        """Takes {'hour': 0-23, 'minute': 0-59} -> the cron expression for that time each day; 400 otherwise."""
        hour, minute = (when.get('hour'), when.get('minute')) if isinstance(when, dict) else (None, None)
        if type(hour) is not int or type(minute) is not int or not (0 <= hour <= 23 and 0 <= minute <= 59):
            raise web.HTTPBadRequest(body='schedule needs an integer hour (0-23) and minute (0-59)')
        return '%d %d * * *' % (minute, hour)

    async def list_payloads(self):
        file_svc = self.get_service('file_svc')
        payload_dirs = [pathlib.Path.cwd() / 'data' / 'payloads']
        payload_dirs.extend(pathlib.Path.cwd() / 'plugins' / plugin.name / 'payloads'
                            for plugin in await self.get_service('data_svc').locate('plugins') if plugin.enabled)
        payloads = {
            file_svc.remove_xored_extension(p.name)
            for p in itertools.chain.from_iterable(p_dir.glob('[!.]*') for p_dir in payload_dirs)
            if p.is_file()
        }
        return payloads

    async def find_abilities(self, paw):
        data_svc = self.get_service('data_svc')
        agent = (await data_svc.locate('agents', match=dict(paw=paw)))[0]
        return await agent.capabilities(await self.get_service('data_svc').locate('abilities'))

    async def get_potential_links(self, op_id, paw=None, access=None):
        """Work out which commands could be added to an operation, from the abilities that its adversary does not have. They replace its potential links.

        :param op_id: id of the operation
        :param paw: paw of the only agent to look at; without it, all agents of the operation
        :param access: access of the caller
        :return: a dictionary whose 'links' has the links as users see them, or an empty list if the operation has ended
        :raises aiohttp.web.HTTPNotFound: there is no such operation
        :raises aiohttp.web.HTTPForbidden: the operation is outside the access of the caller
        """
        operations = await self.get_service('data_svc').locate('operations', match=dict(id=op_id))
        if not operations:
            raise web.HTTPNotFound(body='Operation not found')
        operation = operations[0]
        if self._names_no_group(access) or (access is not None and not operation.match(access)):
            raise web.HTTPForbidden(body='Cannot view potential links due to insufficient permissions')
        if operation.finish:
            return []
        # a paw outside the caller's access names no agent, so it lists nothing (as an unknown paw does)
        agents = await self.get_service('data_svc').locate('agents', match={'paw': paw, **(access or {})}) if paw else operation.agents
        potential_abilities = await self.build_potential_abilities(operation)
        operation.potential_links = await self.build_potential_links(operation, agents, potential_abilities)
        return dict(links=[s_link.display for s_link in operation.potential_links])

    async def apply_potential_link(self, link, access=None):
        """Takes a Link and the caller's access -> adds it to the operation holding its id; returns the link id.

        404 if no operation holds the id, 400 if the link has no ability, no executor or a status that no link has. Unless access is None (the
        trusted in-process path), 403 when the caller's access is empty, the operation does not match it, or the link's paw does not name an existing
        agent that matches it (every agent with that paw must match, as for link owners in _get_authorized_link).
        """
        self._check_command(link.command)
        self._check_command(link.plaintext_command)
        self._check_status(link, link.status)
        operation = await self.get_service('app_svc').find_op_with_link(link.id)
        if not operation:
            raise web.HTTPNotFound(body='Operation not found')
        if access is not None:
            targets = await self.get_service('data_svc').locate('agents', match=dict(paw=link.paw))
            if not access.get('access') or not operation.match(access) or not targets or \
                    not all(agent.match(access) for agent in targets):
                raise web.HTTPForbidden(body='Cannot apply link due to insufficient permissions')
        missing = [part for part in ('ability', 'executor') if not getattr(link, part)]
        if missing:
            raise ma.ValidationError({part: ['A link needs this part.'] for part in missing})
        refusal = operation.get_refusal(link)
        if refusal:
            raise ma.ValidationError(refusal)
        link.change_status(link.status, (None, None))  # a link that comes with its result also gets the time of it
        link_id = await operation.apply(link)
        if link_id is None:
            raise ma.ValidationError(operation.get_refusal(link) or 'The agent %s was deleted.' % link.paw)
        return link_id

    async def add_manual_command(self, access, data):
        """Add a command that a user typed to an operation. If the operation is not autonomous, the command waits for approval.

        :param access: mapping with the access that the operation and the agent must have
        :param data: 'operation' (its id), 'agent' (its paw), 'executor' (its name, such as 'sh') and 'command' as plain text
        :return: a dictionary with the id of the new link under 'link', or with the reason under 'error' if nothing was added
        """
        for parameter in ['operation', 'agent', 'executor', 'command']:
            if parameter not in data.keys():
                return dict(error='Missing parameter: %s' % parameter)

        operation_search = {'id': data['operation'], **access}
        operation = next(iter(await self.get_service('data_svc').locate('operations', match=operation_search)), None)
        if not operation:
            return dict(error='Operation not found')

        agent_search = {'paw': data['agent'], **access}
        agent = next(iter(await self.get_service('data_svc').locate('agents', match=agent_search)), None)
        if not agent:
            return dict(error='Agent not found')

        if data['executor'] not in agent.executors:
            return dict(error='Agent missing specified executor')

        encoded_command = self.encode_string(data['command'])
        ability_id = str(uuid.uuid4())

        executor = Executor(name=data['executor'], platform=agent.platform, command=data['command'])
        ability = Ability(ability_id=ability_id, tactic='auto-generated', technique_id='auto-generated',
                          technique_name='auto-generated', name=MANUAL_COMMAND, description='Manual command ability',
                          executors=[executor])
        link = Link.load(dict(command=encoded_command, paw=agent.paw, cleanup=0, ability=ability, score=0, jitter=2,
                              executor=executor, status=operation.link_status()))
        link.apply_id(agent.host)
        refusal = operation.get_refusal(link)
        if refusal:
            return dict(error=refusal)
        operation.add_link(link)

        return dict(link=link.unique)

    async def task_agent_with_ability(self, paw, ability_id, obfuscator, facts=(), access=None):
        """Give an agent the command of an ability without an operation.

        :param paw: paw of the agent
        :param ability_id: id of the ability
        :param obfuscator: name of the obfuscator for the command
        :param facts: Fact objects with values for the variables in the command; they are kept as facts of the agent
        :param access: access of the caller, which the agent and the ability must match
        :return: list of the new links; empty if there is no such agent or ability, or if the agent cannot run it
        :raises aiohttp.web.HTTPBadRequest: there is no such obfuscator, or a known reason kept the command from being made
        """
        if self._names_no_group(access):
            return []
        await self._check_obfuscator(obfuscator)
        new_links, notes = [], []
        agent_search = {'paw': paw, **(access or {})}
        ability_search = {'ability_id': ability_id, **(access or {})}
        for agent in await self.get_service('data_svc').locate('agents', agent_search):
            self.log.debug('Tasking %s with %s' % (paw, ability_id))
            for fact in facts:
                fact.access = agent.access  # kept when the agent is deleted
            links = await agent.task(
                abilities=await self.get_service('data_svc').locate('abilities', match=ability_search),
                obfuscator=obfuscator,
                facts=facts,
                notes=notes
            )
            new_links.extend(links)
        if notes and not new_links:
            raise web.HTTPBadRequest(text=json.dumps(dict(error=notes[0][-1])), content_type='application/json')
        return new_links

    async def get_link_pin(self, json_data):
        link = await self.get_service('app_svc').find_link(json_data['link'])
        if link and link.collect and not link.finish:
            return link.pin
        return 0

    async def construct_agents_for_group(self, group, access=None):
        """Takes a group ('' = every group) and an operation's access -> the agents that operation may hold.

        An operation owned by a team (RED or BLUE, the access an agent is created with) holds only agents of
        that access. access=None, and HIDDEN or APP (no agent has these; set by in-process callers or when no
        access was given), keep the group-only selection.
        """
        match = dict(group=group) if group else dict()
        if access in (self.Access.RED, self.Access.BLUE):
            match['access'] = access
        return await self.get_service('data_svc').locate('agents', match=match)

    async def update_operation(self, op_id, state=None, autonomous=None, obfuscator=None, *, access=None):
        """Change the state, the mode or the obfuscator of an operation; what is not given stays.

        :param op_id: id of the operation
        :param state: one of the states of an operation; 'finished' also sets the time of its end
        :param autonomous: any true value switches between running alone and asking for approval
        :param obfuscator: name of the obfuscator for its next commands
        :param access: access of the caller
        :raises aiohttp.web.HTTPNotFound: there is no such operation
        :raises aiohttp.web.HTTPForbidden: the operation is outside the access of the caller
        :raises aiohttp.web.HTTPBadRequest: there is no such state or obfuscator, or the state of an operation that has finished is to change
        """
        operation = await self.get_service('data_svc').locate('operations', match=dict(id=op_id))
        if not operation:
            raise web.HTTPNotFound(body='Operation not found')
        if self._names_no_group(access) or (access is not None and not operation[0].match(access)):
            raise web.HTTPForbidden(body='Cannot modify operation due to insufficient permissions')
        if obfuscator:
            await self._check_obfuscator(obfuscator)
        if state is not None:
            if await operation[0].is_finished():
                raise web.HTTPBadRequest(body='This operation has already finished.')
            self._check_state(state)
            operation[0].state = state
            if state == operation[0].states['FINISHED']:
                operation[0].finish = self.get_current_timestamp()
            self.log.debug('Changing operation=%s state to %s' % (op_id, state))
        if autonomous:
            operation[0].autonomous = 0 if operation[0].autonomous else 1
            self.log.debug('Toggled operation=%s autonomous to %s' % (op_id, bool(operation[0].autonomous)))
        if obfuscator:
            operation[0].obfuscator = obfuscator
            self.log.debug('Updated operation=%s obfuscator to %s' % (op_id, operation[0].obfuscator))

    async def get_agent_configuration(self, data, access=None):
        """Get what is needed to show the start commands of agents.

        :param data: fields that an ability must have, with their values, such as its ability_id
        :param access: access of the caller; other abilities are left out
        :return: 'abilities', one entry for each executor, and 'app_config', the settings for agents and those of app without the secrets of contacts
        """
        abilities = [] if self._names_no_group(access) else \
            await self.get_service('data_svc').locate('abilities', {**data, **(access or {})})

        raw_abilities = []
        for ability in abilities:
            for executor in ability.executors:
                variations = [{'description': v.description, 'command': v.raw_command} for v in executor.variations]
                raw_abilities.append({'platform': executor.platform, 'executor': executor.name,
                                      'description': ability.description, 'command': executor.command,
                                      'variations': variations})

        app_config = {k: v for k, v in self.get_config().items()
                      if k.startswith('app.') and k not in CONTACT_SECRETS}
        app_config.update({'agents.%s' % k: v for k, v in self.get_config(name='agents').items()})

        return dict(abilities=raw_abilities, app_config=app_config)

    async def list_exfil_files(self, data):
        files = self.get_service('file_svc').list_exfilled_files()
        if data.get('operation_id'):
            folders = await self._get_operation_exfil_folders(data['operation_id'])
            for key in list(files.keys()):
                if key not in folders:
                    files.pop(key, None)
        return files

    async def build_potential_abilities(self, operation):
        potential_abilities = []
        for a in await self.get_service('data_svc').locate('abilities', match=dict(access=operation.access)):
            if not operation.adversary.has_ability(a.ability_id):
                potential_abilities.append(a)
        return potential_abilities

    async def build_potential_links(self, operation, agents, abilities):
        potential_links = []
        for a in agents:
            for pl in await self.get_service('planning_svc').generate_and_trim_links(a, operation, abilities):
                potential_links.append(pl)
        return await self.get_service('planning_svc').sort_links(potential_links)

    async def _build_operation_object(self, access, data):
        """Make an operation from the fields of a request, without storing or starting it. Fields that are missing get the defaults of the server.

        :param access: Access of the caller; its groups decide the team of the operation and which objects it may use
        :param data: Fields of the request, `name` is required; most are taken out of it on the way
        :return: The new Operation, with a copy of the adversary, or an empty one if the id is not found
        :raises web.HTTPBadRequest: planner, fact source or obfuscator is not found, or another option has a value that is not possible
        :raises marshmallow.ValidationError: the name is missing, or the planner cannot run this adversary
        """
        self._check_required(data, 'name')
        name = data.pop('name')
        group = data.pop('group', '')
        allowed = self._get_allowed_from_access(access)
        usable = (allowed, self.Access.APP)
        planner = await self.get_service('data_svc').locate('planners', match=dict(name=data.get('planner', 'atomic'),
                                                                                   access=usable))
        if not planner:
            raise web.HTTPBadRequest(body='Choose a planner: there is none with the given name')
        adversary = await self._construct_adversary_for_op(data.pop('adversary_id', ''), usable)
        start_error = adversary.start_error(planner[0])
        if start_error:
            raise ma.ValidationError(start_error)
        agents = await self.construct_agents_for_group(group, access=allowed)
        named_source = data.get('source')  # what the caller gave, if any; absent or empty means no particular source
        sources = await self.get_service('data_svc').locate('sources', match=dict(name=data.pop('source', 'basic'),
                                                                                  access=usable))
        if named_source and not sources and \
                not await self.get_service('data_svc').locate('sources', match=dict(id=named_source, access=usable)):
            raise web.HTTPBadRequest(body='Choose a fact source: there is none called "%s"' % named_source)

        if 'obfuscator' in data:
            await self._check_obfuscator(data['obfuscator'])
        if 'jitter' in data and not Operation.is_valid_jitter(data['jitter']):
            raise web.HTTPBadRequest(body='jitter must be two whole numbers of seconds, such as 2/8')
        self._check_state(data.get('state', 'running'))
        try:
            autonomous, auto_close, visibility, use_learning_parsers = (int(data.pop(option, default)) for option, default in (
                ('autonomous', 1), ('auto_close', 0), ('visibility', 50), ('use_learning_parsers', 0)))
        except (ValueError, OverflowError):
            raise web.HTTPBadRequest(body='autonomous, auto_close, visibility and use_learning_parsers need a whole number')

        return Operation(name=name, planner=planner[0], agents=agents, adversary=adversary,
                         group=group, jitter=data.pop('jitter', '2/8'), source=next(iter(sources), None),
                         state=data.pop('state', 'running'), autonomous=autonomous, access=allowed,
                         obfuscator=data.pop('obfuscator', 'plain-text'),
                         auto_close=bool(auto_close), visibility=visibility, use_learning_parsers=bool(use_learning_parsers))

    @staticmethod
    def _check_state(state):
        """Check the state that a request gives an operation.

        :raises web.HTTPBadRequest: state is none of the states of an operation
        """
        if state not in Operation.get_states():
            raise web.HTTPBadRequest(body='state must be one of {}'.format(Operation.get_states()))

    async def _check_obfuscator(self, name):
        """Check that a request names an obfuscator that is loaded.

        :raises web.HTTPBadRequest: no obfuscator has this name; the answer lists those there are
        """
        obfuscators = await self.get_service('data_svc').locate('obfuscators')
        if name not in [obfuscator.name for obfuscator in obfuscators]:
            raise web.HTTPBadRequest(body='obfuscator must be one of {}'.format([obfuscator.name for obfuscator in obfuscators]))

    def _get_allowed_from_access(self, access):
        if self.Access.HIDDEN in access['access']:
            return self.Access.HIDDEN
        elif self.Access.BLUE in access['access']:
            return self.Access.BLUE
        else:
            return self.Access.RED

    @staticmethod
    async def _read_from_yaml(file_path):
        with open(file_path, 'r') as f:
            return yaml.safe_load(f.read())

    @staticmethod
    async def _write_to_yaml(file_path, content):
        """Write content, plain values such as dictionaries and lists, as YAML to file_path. A file that is there is replaced.

        :raises OSError: the file cannot be written
        """
        write_file(file_path, yaml.dump(content))

    async def _get_file_path(self, planner_id):
        """Find the file of the planner with the id planner_id. If it has none yet, this is the path in data/planners where it is to be saved."""
        file_path = await find_object_file(self.get_service('file_svc'), planner_id, 'planners')
        if not file_path:
            file_path = 'data/planners/%s.yml' % planner_id
        return file_path

    @staticmethod
    def _get_stopping_conditions(data):
        """The conditions in a request, as facts with a trait and a value only.

        :raises marshmallow.ValidationError: they are no list of facts
        """
        loaded = Planner.schema.load(dict(stopping_conditions=data.get('stopping_conditions')))
        return [Fact.load(dict(trait=fact.trait, value=fact.value)) for fact in loaded.stopping_conditions]

    async def _construct_adversary_for_op(self, adversary_id, usable):
        """Takes an adversary id and the access values an operation may use -> a copy of the adversary, or an empty one."""
        adv = await self.get_service('data_svc').locate('adversaries', match=dict(adversary_id=adversary_id, access=usable))
        if adv:
            return copy.deepcopy(adv[0])
        return Adversary.load(dict(adversary_id='ad-hoc', name='ad-hoc', description='an empty adversary profile',
                                   atomic_ordering=[]))

    async def _update_global_props(self, access, sleep_min, sleep_max, watchdog, untrusted, implant_name,
                                   bootstrap_abilities, deadman_abilities):
        """Update global agent properties. Nothing is set before every value is checked and ready.

        :param access: Access of the caller, None for the trusted in-process path
        :type access: dict
        :param sleep_min: Beacon min sleep time (seconds)
        :type sleep_min: int
        :param sleep_max: Beacon max sleep time (seconds)
        :type sleep_max: int
        :param watchdog: Watchdog timer (seconds)
        :type watchdog: int
        :param untrusted: Untrusted timer (seconds)
        :type untrusted: int
        :param implant_name: Agent file name
        :type implant_name: str
        :param bootstrap_abilities: Comma-separated ability UUIDs
        :type bootstrap_abilities: str
        :param deadman_abilities: Comma-separated ability UUIDs
        :type deadman_abilities: str
        :raises web.HTTPBadRequest: a time that is not a whole number, a new name that is not plain, or abilities that are not a text
        """
        times = dict(sleep_min=sleep_min, sleep_max=sleep_max, untrusted_timer=untrusted, watchdog=watchdog)
        lists = dict(bootstrap_abilities=bootstrap_abilities, deadman_abilities=deadman_abilities)
        try:
            settings = {name: self._whole_number(value) for name, value in times.items() if value is not None}
        except ValueError:
            raise web.HTTPBadRequest(body='sleep_min, sleep_max, untrusted and watchdog need a whole number of seconds')
        if implant_name:
            if implant_name != self.get_config(name='agents', prop='implant_name') and not is_plain_name(implant_name):  # it is a part of commands
                raise web.HTTPBadRequest(body='implant_name needs to be %s' % PLAIN_NAME_RULE)
            settings['implant_name'] = implant_name
        if not all(value is None or isinstance(value, str) for value in lists.values()):
            raise web.HTTPBadRequest(body='bootstrap_abilities and deadman_abilities need to be a text: ability ids with commas between them')
        for name, value in lists.items():
            if value is not None:
                settings[name] = await self._select_abilities(value, name, access)
        for name, value in settings.items():
            self.set_config(name='agents', prop=name, value=value)

    @staticmethod
    def _whole_number(value):
        """Takes a number or its text -> the number. ValueError for anything else, and for more digits than Python converts."""
        if not re.fullmatch('[0-9]+', str(value)):
            raise ValueError('not a whole number')
        return int(value)

    async def _select_abilities(self, abilities_str, prop_name, access):
        """The new list of abilities for an agent config property, as select_ability_ids makes it.

        :param abilities_str: Comma-separated ability UUIDs
        :type abilities_str: str
        :param prop_name: name of the configuration property that gets the list (e.g. 'bootstrap_abilities', 'deadman_abilities')
        :type prop_name: str
        :param access: Access of the caller, None for the trusted in-process path
        :type access: dict
        """
        requested = [ability_id.strip() for ability_id in abilities_str.split(',') if ability_id.strip()]
        abilities = select_ability_ids(requested, self.get_ids(prop_name, name='agents'),
                                       await self.get_service('data_svc').locate('abilities'), access)
        for ability_id in set(requested).difference(abilities):
            self.log.debug('Could not find ability with id "{}" for property "{}"'.format(ability_id, prop_name))
        return abilities

    async def _explode_display_results(self, object_name, results, search):
        """Puts the abilities and the objective of an adversary in the place of their ids. If the search names an access, an
        ability or objective that does not match it is treated like one that does not exist."""
        if object_name == 'adversaries':
            access = {k: v for k, v in (search or {}).items() if k == 'access'}
            for adv in results:
                adv['atomic_ordering'] = [entry for step in adv['atomic_ordering'] for entry in
                                          await self._step_to_entries(step, access)]
                if adv['objective']:
                    objectives = await self.get_service('data_svc').locate('objectives',
                                                                           match=dict(id=adv['objective'], **access))
                    if objectives:
                        adv['objective'] = objectives[0].display
        return results

    async def _step_to_entries(self, step, access):
        """Show a profile step as the ability it uses, if that matches the access. A step object is added as it is, so that
        it can be saved again."""
        ability_id = step['ability_id'] if isinstance(step, dict) else step
        abilities = await self.get_service('data_svc').locate('abilities', match=dict(ability_id=ability_id, **access))
        if isinstance(step, dict):
            return [dict(ab.display, step=step) for ab in abilities or [Ability(ability_id=ability_id)]]
        return [ab.display for ab in abilities]

    @staticmethod
    def _entry_to_step(entry):
        """Read a profile step from what _step_to_entries() shows, a step object, or a dictionary with nothing but an id.

        Any other dictionary stays whole, so that no field gets lost: AdversarySchema refuses it if it has no ability id,
        and Adversary.start_error() names the fields that this version does not know.
        """
        if not entry or not isinstance(entry, dict):
            return entry
        if len(entry) == 1 and 'metadata' not in entry:
            return list(entry.values())[0]
        shown, step = set(AbilitySchema().fields), entry.get('step')
        if set(entry) == shown:
            return entry['ability_id']
        if set(entry) == shown | {'step'} and isinstance(step, dict) and step.get('ability_id') == entry['ability_id']:
            return step
        return entry

    @staticmethod
    def _entry_to_objective(entry):
        """Read the id of an objective from what _explode_display_results() shows: the whole objective, or only its id. Empty
        stands for the default objective."""
        return (entry.get('id', entry) if isinstance(entry, dict) else entry) or ''

    async def _search_for_named_objects(self, ram_key, identifier, data, access):
        """Takes a store key, its id field, a legacy delete's data and the caller's (non-None) access -> the search
        that names the objects to remove, or None when nothing may be removed.

        The data must name an id; the search is the data (without any 'access' field), so it only finds objects with
        that id, and it is returned only when every object it finds matches the caller's access.
        """
        if not data.get(identifier) or self._names_no_group(access):
            return None
        search = {k: v for k, v in data.items() if k != 'access'}
        named = await self.get_service('data_svc').locate(ram_key, match=search)
        if not named or not all(obj.match(access) for obj in named):
            return None
        return search

    async def _delete_data_from_memory_and_disk(self, ram_key, identifier, data, access=None):
        """Delete the objects that a request names, and the file that one of them comes from.

        :param ram_key: Kind of object, such as 'abilities'; only the folders of this kind are searched for the file
        :param identifier: Field that holds the id of such an object, such as 'ability_id'
        :param data: Criteria for the objects to delete, with the id under identifier
        :param access: Access of the caller, who has to have access to every object found; None is for calls inside the server, without that check
        :return: The same message whether or not something was deleted
        :raises OSError: the file cannot be removed; the objects are kept then
        """
        data_svc = self.get_service('data_svc')
        search = data if access is None else await self._search_for_named_objects(ram_key, identifier, data, access)
        if search is None or not await data_svc.locate(ram_key, match=search):
            return 'Delete action completed'
        # look only in this type's folders (data/<ram_key>, plugins/*/data/<ram_key>): another type may use the id
        file_path = await find_object_file(self.get_service('file_svc'), str(data.get(identifier)), ram_key)
        if not file_path and self._is_file_id(data.get(identifier)):
            file_path = 'data/%s/%s.yml' % (ram_key, data.get(identifier))
        if file_path and os.path.exists(file_path):
            os.remove(file_path)
        await data_svc.remove(ram_key, search)  # last: if the file cannot be removed, the object can be deleted again
        return 'Delete action completed'

    @staticmethod
    def _remove_operation_files(op_id, link_ids):
        """Remove the files in data/results that are named after one of link_ids, and the file in data/facts that is named after op_id."""
        # results are named by link id: remove only those of the operation's own links
        for f in glob.glob('data/results/*'):
            if os.path.basename(f) in link_ids:
                os.remove(f)
        for f in glob.glob('data/facts/*.yml'):
            if os.path.basename(f) == '%s.yml' % op_id:
                os.remove(f)

    async def _persist_adversary(self, access, adv):
        """Persist adversary.

        Current policy for 'objective' field of adversary: If there isn't an
        objective when an adversary is loaded from disk, it gets assigned a
        default one, which will then get written out if the adversary is
        explicitly saved. Newly created adversaries will also be given default
        objective if created without one.
        """
        if not adv.get('id') or not adv['id']:
            adv['id'] = str(uuid.uuid4())
        file_path = await find_object_file(self.get_service('file_svc'), adv['id'], 'adversaries')
        if file_path:
            # exists
            current_adv = Adversary.schema.phase_to_atomic_ordering(dict(self.strip_yml(file_path)[0]))
            allowed = (await self.get_service('data_svc').locate('adversaries', dict(adversary_id=adv['id'])))[0].access
            current_adv.update(adv)
            final = current_adv
        else:
            # new
            file_path = 'data/adversaries/%s.yml' % adv['id']
            allowed = self._get_allowed_from_access(access)
            final = adv
        if not final.get('objective'):
            final['objective'] = DEFAULT_OBJECTIVE_ID
        await self._save_and_refresh_item(file_path, Adversary, final, allowed)
        stored_adv = await self._services.get('data_svc').locate('adversaries', dict(adversary_id=final["id"]))
        for a in stored_adv:
            a.has_repeatable_abilities = a.check_repeatable_abilities(self.get_service('data_svc').ram['abilities'])
        return [a.display for a in stored_adv]

    async def _get_ability_content(self, ab, earlier=None):
        """Get what the file of an ability will hold. Nothing is written.

        The model/format of the incoming ability (i.e. 'ab') is most similar to the ability
        yaml file definition, with a few exceptions:
          - 'platforms' executor sub-dicts dont have a 'parsers' field
          - 'platforms' executor sub-dicts have a 'timeout' field
        So a stored ability is updated with the new one, and an executor that both have keeps its stored parsers. One key can name
        several platforms or executors, in the stored ability and in the new one. Each of them is looked up by itself.

        :param ab: Ability to add or update
        :type ab: dict
        :param earlier: What an earlier item of the same request puts into this file, if there is one
        :type earlier: dict
        :return: The content, None for an ability that is not saved: one without an executor or a tactic that can name a folder
        :rtype: dict
        :raises ValidationError: If the ability could not be loaded again from its file or not be shown
        """
        ab['id'] = ab.get('id') or str(uuid.uuid4())
        tactic = ab.get('tactic')
        if tactic and not isinstance(tactic, str):
            raise ma.ValidationError(dict(tactic=['Not a valid string.']))
        if not self._is_file_id(tactic):
            self.log.debug('Invalid ability tactic "%s". Tactics can only contain '
                           'alphanumeric characters, hyphens, and underscores.' % tactic)
            return None
        ab['tactic'] = tactic.lower()
        if not ab.get('platforms'):
            self.log.debug('At least one executor is required to save ability.')
            return None
        twice = {v2_name: ['Send either this or "%s".' % name] for name, v2_names in V2_NAMES.items() if name in ab
                 for v2_name in v2_names if v2_name in ab}
        if twice:
            raise ma.ValidationError(twice)
        if not isinstance(ab.get('requirements'), (list, type(None))):
            raise ma.ValidationError(dict(requirements=['Not a valid list.']))
        wrong_flags = self.get_service('data_svc').convert_ability_flags(ab)
        if wrong_flags:
            raise ma.ValidationError(wrong_flags)

        file_path = await find_object_file(self.get_service('file_svc'), ab['id'], 'abilities')
        stored = copy.deepcopy(earlier) if earlier else dict(self.strip_yml(file_path)[0][0]) if file_path else {}
        self.get_service('data_svc').convert_ability_flags(stored)
        content = {**self._rename_ability_fields(stored, ab), **ab}
        await self._check_ability(content)  # first: parsers can only be added to executors in the right form
        parsers = self._get_parsers(stored)
        if parsers:
            content['platforms'] = self._add_parsers(content['platforms'], parsers)
            await self._check_ability(content)
        return content

    @staticmethod
    def _rename_ability_fields(stored, sent):
        """Get the values of a stored ability without those that a request replaces under another name. A part of the technique
        that the request does not replace gets the name that goes with those of the request."""
        replaced = [v2_name for name, v2_names in V2_NAMES.items() if name in sent for v2_name in v2_names]
        kept = {name: value for name, value in stored.items() if name not in replaced}
        if 'technique' in kept and any(name in sent for name in V2_NAMES['technique']):
            technique = kept.pop('technique')
            kept.update(technique_id=technique.get('attack_id'), technique_name=technique.get('name'))
        return kept

    @staticmethod
    def _split_names(platform_names, executor_names):
        """Get each (platform, executor) that one entry of an ability names. An entry can join several platforms and several executors
        ('darwin,linux' and 'bash,sh'). They are read as load_executors_from_platform_dict() reads them, but a name that is no text,
        such as a number in a file, is taken as text."""
        return itertools.product(str(platform_names).lower().split(','), str(executor_names).split(','))

    def _split_executors(self, platforms):
        """Get a copy of the platforms of an ability in which each executor has an entry of its own."""
        single = {}
        for platform_names, executors in platforms.items():
            for executor_names, executor in executors.items():
                for platform, name in self._split_names(platform_names, executor_names):
                    single.setdefault(platform, {})[name] = copy.deepcopy(executor)
        return single

    def _get_parsers(self, stored):
        """Get the parsers of a stored ability, in either form of its file: {(platform, executor): {module: settings}}. An executor
        that several entries of the v2 form name has the parsers of each of them."""
        parsers = {(platform, name): executor['parsers'] for platform, executors in self._split_executors(stored.get('platforms', {})).items()
                   for name, executor in executors.items() if executor.get('parsers')}
        for executor in stored.get('executors') or []:
            for names in self._split_names(executor['platform'], executor.get('name') or ''):
                for parser in executor.get('parsers') or []:
                    parsers.setdefault(names, {}).setdefault(parser['module'], []).extend(copy.deepcopy(parser['parserconfigs']))
        return parsers

    def _add_parsers(self, platforms, parsers):
        """Get a copy of the platforms of a request in which each executor has an entry of its own, with its stored parsers."""
        platforms = self._split_executors(platforms)
        for (platform, name), own in parsers.items():
            if name in platforms.get(platform, {}):
                platforms[platform][name]['parsers'] = own
        return platforms

    async def _persist_ability(self, access, content):
        """Persist ability.

        :param access: Current access list
        :type access: dict
        :param content: What the file of the ability will hold, from _get_ability_content()
        :type content: dict
        :return: Created / updated ability
        :rtype: Ability
        """
        data_svc = self.get_service('data_svc')
        file_path = await find_object_file(self.get_service('file_svc'), content['id'], 'abilities')
        found_abilities = await data_svc.locate('abilities', dict(ability_id=content['id'])) if file_path else []
        allowed = found_abilities[0].access if found_abilities else self._get_allowed_from_access(access)
        if not file_path:
            tactic_dir = os.path.join('data', 'abilities', content['tactic'])
            if not os.path.exists(tactic_dir):
                os.makedirs(tactic_dir)
            file_path = os.path.join(tactic_dir, '%s.yml' % content['id'])

        await self.get_service('file_svc').save_file(file_path, yaml.dump([content], encoding='utf-8', sort_keys=False),
                                                     '', encrypt=False)
        await data_svc.remove('abilities', dict(ability_id=content['id']))
        await data_svc.load_ability_file(file_path, allowed)

        loaded_abilities = await data_svc.locate('abilities', dict(ability_id=content['id']))
        if not loaded_abilities:
            self.log.error('An error occurred when attempting to load the newly-created ability')
            return {}
        return loaded_abilities[0].display

    async def _persist_source(self, access, source):
        """Save a fact source to its file and load it from there. The facts of the request replace the stored ones, even if the file has the same.

        :param access: Access of the caller, which decides the team of a new source
        :param source: Fields of the source as its file holds them
        :return: List with the stored source as the API shows it
        :raises marshmallow.ValidationError: the source could not be loaded from such a file
        """
        with contextlib.ExitStack() as changes:
            for stored in await self.get_service('data_svc').locate('sources', match=dict(id=source.get('id'))):
                changes.enter_context(stored.taking_next_facts())
            return await self._persist_item(access, 'sources', Source, source)

    async def _persist_objective(self, access, objective):
        return await self._persist_item(access, 'objectives', Objective, objective)

    async def _keep_limits(self, objective):
        """Add the stored limits to an objective that is sent without limits, so that nobody removes them unseen."""
        current = await self.get_service('data_svc').locate('objectives', match=dict(id=objective.get('id')))
        if current and current[0].limits != {} and 'limits' not in objective:
            if current[0].limits is None:
                raise ma.ValidationError('The limits of the stored objective cannot be read. Send the limits it should have.')
            objective['limits'] = dict(current[0].limits)
        if current and not current[0].takes_limits(objective.get('limits')):
            raise ma.ValidationError(dict(limits=['The objective %s.' % Objective.NO_SHARED_LIMITS]))

    async def _persist_item(self, access, object_class_name, object_class, item):
        """Save an object to its file and load it from there. The file holds just the given fields.

        :param access: Access of the caller, which decides the team of a new object; an object that has a file keeps its own
        :param object_class_name: Kind of object, such as 'sources', also the name of its folder in data/
        :param object_class: Class of the object, such as Source
        :param item: Fields of the object; without an id it gets a new one
        :return: List with the stored object as the API shows it
        :raises marshmallow.ValidationError: the object could not be loaded from such a file
        """
        if not item.get('id') or not item['id']:
            item['id'] = str(uuid.uuid4())
        file_path = await find_object_file(self.get_service('file_svc'), item['id'], object_class_name)
        if file_path:
            current_item = dict(self.strip_yml(file_path)[0])
            allowed = (await self.get_service('data_svc').locate(object_class_name, dict(id=item['id'])))[0].access
            current_item.update(item)
            final = item
        else:
            file_path = 'data/%s/%s.yml' % (object_class_name, item['id'])
            allowed = self._get_allowed_from_access(access)
            final = item
        await self._save_and_refresh_item(file_path, object_class, final, allowed)
        return [i.display for i in await self.get_service('data_svc').locate(object_class_name, dict(id=final['id']))]

    async def _save_and_refresh_item(self, file_path, object_class, final, allowed):
        """Write an object to its file, without encryption, and load it into memory from there.

        :param file_path: File to write
        :param object_class: Class of the object, such as Adversary
        :param final: Everything that the file is to hold
        :param allowed: Team that has access to the loaded object
        :raises marshmallow.ValidationError: the object could not be loaded from such a file, so nothing is written
        """
        await self.get_service('file_svc').save_file(file_path, self._to_yaml(object_class, final), '', encrypt=False)
        await self.get_service('data_svc').load_yaml_file(object_class, file_path, allowed)

    def _check_items(self, object_class, items):
        """Check all items of a request before the first one is written, so that a refused request changes nothing."""
        for item in items:
            item['id'] = item.get('id') or str(uuid.uuid4())
            self._to_yaml(object_class, item)

    @staticmethod
    def _to_yaml(object_class, item):
        """Get the content of the file of an item. An item that could not be loaded again from that content is refused."""
        try:
            content = yaml.dump(item, encoding='utf-8', sort_keys=False)
        except RecursionError:
            raise ma.ValidationError('This has too many levels of lists and objects.')
        errors = (object_class.load_schema or object_class.schema).validate(yaml.load(content, Loader=yaml.FullLoader))  # nosec B506
        if errors:
            raise ma.ValidationError(errors)
        return content

    async def _check_ability(self, content):
        """Raises ValidationError for the content of an ability file that could not be loaded, or whose ability not be shown."""
        tactic = content['tactic']
        if not await self._can_load(content, tactic):
            wrong = [name for name, value in content.items() if not await self._can_load({name: value}, tactic)]
            raise ma.ValidationError({name: ['The ability cannot be loaded with this. The server log shows the reason.'] for name in wrong or ['_schema']})

    async def _can_load(self, ability, tactic):
        """True if an ability, or one part of it, can be loaded from a file in the folder of a tactic, and be shown."""
        loader = copy.copy(self.get_service('data_svc'))
        loader.ram = dict(abilities=[])  # a store of its own, so that nothing stored changes
        with tempfile.TemporaryDirectory() as folder:
            file_path = os.path.join(folder, '%s.yml' % tactic)
            await self._write_to_yaml(file_path, [ability])
            await loader.load_ability_file(file_path, self.Access.APP)
        try:
            return all(ab.display for ab in loader.ram['abilities']) and len(loader.ram['abilities']) == 1
        except (AttributeError, TypeError, ValueError, OverflowError):
            return False

    async def _get_operation_exfil_folders(self, operation_id):
        """Get the names of the folders that can hold the files which the agents of an operation have sent.

        :param operation_id: Id of a stored operation
        :return: List with two names for each agent: host-paw and paw
        :raises web.HTTPNotFound: there is no operation with this id
        """
        operations = await self.get_service('data_svc').locate('operations', match=dict(id=operation_id))
        if not operations:
            raise web.HTTPNotFound(body='Operation not found')
        # an agent names the folder of its files host-paw, or only paw
        return [name for a in operations[0].agents for name in ('%s-%s' % (a.host, a.paw), a.paw)]
