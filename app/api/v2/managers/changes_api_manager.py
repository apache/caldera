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

import json
import uuid
from collections import namedtuple
from collections.abc import Iterator
from contextlib import contextmanager
from hashlib import blake2b

from app.api.v2.managers.base_api_manager import BaseApiManager
from app.api.v2.schemas.changes_schemas import ChangedAgentSchema, ChangedOperationSchema
from app.objects.c_adversary import AdversarySchema
from app.objects.c_source import SourceSchema
from app.utility.base_object import ChangeClock

LOOK_SECONDS = 0.5  # between two looks for changes: an answer holds all that happened in this time
PAUSE_SECONDS = 5  # before the next request of a caller for whom there was no place to wait
MICROSECONDS = 1000000  # in a second: the unit of the moment of a change
MAX_OBJECTS = 100  # in one answer, so that the server is soon free for the next request
DEFAULT_MAX_WAITING = 10  # as in conf/default.yml
DEFAULT_WAIT_SECONDS = 20  # as in conf/default.yml
ID_FIELDS = dict(operations='id', links='id', agents='paw', host_group='paw', adversaries='adversary_id', objectives='id', sources='id')  # of each kind

Marker = namedtuple('Marker', 'moment tie ids')  # the last change that a caller has got, and a digest of the ids it knows
Look = namedtuple('Look', 'access cursor reset more changed opened ids has_news')


class ChangesApiManager(BaseApiManager):
    """Finds what has changed since an earlier look. Nothing is kept for a caller: each object knows the moment of its last
    change, and the caller brings back a marker that tells how far it has got."""

    def __init__(self, data_svc, file_svc):
        """Start with no waiting request and a new id for this start of the server, so that markers of an earlier start are not used.

        :param data_svc: the service that holds the objects
        :param file_svc: the service for files, as every manager gets it
        """
        super().__init__(data_svc=data_svc, file_svc=file_svc)
        self._start_id = uuid.uuid4().hex  # moments are only good in the server that has given them
        self._waiting = 0

    @property
    def wait_seconds(self) -> int:
        """Seconds that a request may wait for a change, from the setting live_updates_wait_seconds."""
        return self._get_setting('live_updates_wait_seconds', 1, DEFAULT_WAIT_SECONDS)

    @contextmanager
    def take_place(self) -> Iterator[bool]:
        """Takes one of the places for requests that wait, until the block ends -> whether there was one."""
        has_place = self._waiting < self._get_setting('live_updates_max_waiting', 0, DEFAULT_MAX_WAITING)
        self._waiting += has_place
        try:
            yield has_place
        finally:
            self._waiting -= has_place

    def get_seconds_to_next_look(self, since: str | None) -> float:
        """A caller that comes back right after an answer waits a little, so that many changes in a row do not make as many
        answers. One that has not got all of them yet goes on at once."""
        marker = self._read_marker(since)
        if not marker or marker.tie:
            return 0
        return max(0, LOOK_SECONDS - (ChangeClock.next_moment() - marker.moment) / MICROSECONDS)

    def look(self, access: dict, since: str | None, kinds: list, operation: str | None) -> Look:
        """Finds the changes after the marker `since`, the oldest first. A link that is new in its chain counts from the moment
        it came in, so that new links come in the order of the chain also when one answer does not hold all of them."""
        found = {kind: list(self.find_objects(kind, access)) for kind in kinds}
        opened = next(self.find_objects('operations', dict(access, id=operation)), None) if operation else None
        if opened:
            found['host_group'] = opened.agents
        for agent in (*self._data_svc.ram['agents'], *(opened.agents if opened else ())):
            agent.note_status()
        ids = {kind: [getattr(obj, ID_FIELDS[kind]) for obj in objects] for kind, objects in found.items()}
        marker = self._read_marker(since)
        if not marker:
            # Without a digest, so that the next answer has the ids: nothing else tells what has come and gone while the caller loads everything
            return Look(access['access'], self._write_marker(ChangeClock.next_moment(), '', ''), True, False, {}, None, None, True)

        digest = self._get_digest(ids)
        if opened:
            parts = dict(adversaries=opened.adversary, objectives=opened.objective, sources=opened.source)
            found.update({kind: [part] for kind, part in parts.items() if part}, links=opened.chain)
        changes = sorted(self._find_changes(found, marker))
        more = len(changes) > MAX_OBJECTS
        moment, tie = changes[MAX_OBJECTS - 1][:2] if more else (ChangeClock.next_moment(), '')
        changed = {kind: [] for kind in found}
        for _, _, kind, position in changes[:MAX_OBJECTS]:
            changed[kind].append(position)
        has_other_ids = digest != marker.ids
        return Look(access=access['access'], cursor=self._write_marker(moment, tie, digest), reset=False, more=more, opened=opened,
                    changed={kind: [found[kind][position] for position in sorted(positions)] for kind, positions in changed.items()},
                    ids=ids if has_other_ids or (operation and not opened) else None, has_news=bool(changes) or has_other_ids)

    def describe(self, look: Look, has_place: bool) -> dict:
        """The answer to a caller. The operation that it has open is always in it, because the progress of an operation is
        worked out when somebody asks."""
        operations = look.changed.get('operations', [])
        if look.opened and look.opened not in operations:
            operations = [*operations, look.opened]
        answer = dict(access=[kind.name for kind in look.access], cursor=look.cursor, reset=look.reset, more=look.more,
                      pause=0 if has_place or look.more or look.reset else PAUSE_SECONDS,
                      operations=[self._describe_operation(operation, operation is look.opened and look.changed.get('objectives'))
                                  for operation in operations],
                      links=[link.display for link in look.changed.get('links', [])],
                      host_group=ChangedAgentSchema(many=True).dump(look.changed.get('host_group', [])),
                      adversaries=AdversarySchema(many=True).dump(look.changed.get('adversaries', [])),
                      sources=SourceSchema(many=True).dump(look.changed.get('sources', [])),
                      agents=[agent.clean(ChangedAgentSchema().dump(agent)) for agent in look.changed.get('agents', [])])
        return answer if look.ids is None else dict(answer, ids=look.ids)

    @staticmethod
    def _describe_operation(operation, has_new_goals):
        """Describe a changed operation for the web interface, with the number of its links and the moment of its last change.

        :param operation: the operation
        :param has_new_goals: true if its objective has changed too; then the progress towards the goals is added
        :return: dictionary for the JSON answer, with an empty text for each value that is None
        """
        described = dict(ChangedOperationSchema().dump(operation), links_total=len(operation.chain), changed_at=operation.last_change())
        if has_new_goals:
            described['progress'] = operation.progress
        return operation.clean(described)

    def _find_changes(self, found, marker):
        """-> For each change after the marker: its moment, a text that tells apart what has the same moment, the kind and the
        position."""
        for kind, objects in found.items():
            for position, obj in enumerate(objects):
                moment = obj.last_change()
                if moment >= marker.moment:
                    ChangeClock.go_past(moment)  # a saved object can be ahead of the clock
                    if kind == 'links' and obj.chained_at > marker.moment:
                        moment = obj.chained_at
                    tie = self._get_digest([kind, getattr(obj, ID_FIELDS[kind])])
                    if (moment, tie) > (marker.moment, marker.tie):
                        yield moment, tie, kind, position

    def _write_marker(self, moment, tie, ids):
        """Write the marker that a caller brings back with its next request; _read_marker reads it.

        :param moment: the moment up to which the caller has all changes
        :param tie: digest of the last change it got at that moment, '' if no change was left out
        :param ids: digest of the ids it knows, '' if it is to get them with the next answer
        :return: the marker as text, valid until the server stops
        """
        return '-'.join([self._start_id, str(moment), tie, ids])

    def _read_marker(self, text):
        """-> None for a marker of an earlier start of the server, or a text that is none."""
        start_id, *parts = (text or '').split('-')
        if start_id != self._start_id or len(parts) != len(Marker._fields) or not (parts[0].isascii() and parts[0].isdecimal()):
            return None
        marker = Marker(int(parts[0]), *parts[1:])
        return marker if marker.moment < ChangeClock.next_moment() else None

    @staticmethod
    def _get_digest(value):
        """Shorten a value that JSON can hold to a text of 16 characters, the same for equal values, to compare it without keeping it."""
        return blake2b(json.dumps(value).encode(), digest_size=8).hexdigest()

    def _get_setting(self, name, lowest, otherwise):
        """A setting that is a whole number. The settings file of an older version does not have it."""
        value = self.get_config(name)
        return value if type(value) is int and value >= lowest else otherwise
