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
from collections import defaultdict
from json import JSONDecodeError

from aiohttp import web

from app.api.v2.errors import RequestValidationError
from app.api.v2.managers.base_api_manager import BaseApiManager
from app.api.v2.responses import JsonHttpBadRequest, JsonHttpForbidden
from app.objects.c_operation import InvalidOperationStateError
from app.objects.secondclass.c_fact import Fact, WILDCARD_STRING
from app.objects.secondclass.c_relationship import Relationship, RelationshipSchema
from app.utility.base_world import BaseWorld


class KnowledgeScope:
    """The facts and relationships that a caller may access.

    A fact names where it belongs in `source`, a relationship in `origin`: the id of an operation, a fact source, an
    agent or a link that an agent got directly. The access recorded on the fact or relationship decides: its team, or
    APP if none is recorded. Without a recorded team the caller has to have access to every object with that id, or to
    one that both teams share. If there is no such object either, e.g. for facts saved by an earlier version without an
    operation, it belongs to no team and everyone may access it.
    """

    def __init__(self, manager: BaseApiManager, access: dict):
        """Note which teams own each operation, fact source, agent and direct link, so that many facts can be checked in one go.

        :param manager: finds the stored objects and works out the team of the caller
        :param access: the access of the caller, as {'access': (...)}
        """
        self._allowed = set(access['access'])
        team = manager._get_allowed_from_access(access)
        self.team = team if team in self._allowed else BaseWorld.Access.APP
        self._owners = defaultdict(set)
        for source in manager.find_objects('sources'):
            self._owners[source.id].add(source.access)
        sources = set(self._owners)
        for operation in manager.find_objects('operations'):
            self._owners[operation.id].add(operation.access)
            if operation.source and operation.source.id not in sources:  # deleted, the operation has a copy
                self._owners[operation.source.id].add(operation.access)
        known = set(self._owners)
        for agent in manager.find_objects('agents'):  # an agent chooses its paw, which may be the id of another object
            for agent_or_link_id in {agent.paw, *(link.id for link in agent.links)} - known:
                self._owners[agent_or_link_id].add(agent.access)
        self._owners.pop(WILDCARD_STRING, None)
        for owners in self._owners.values():
            if BaseWorld.Access.APP in owners:
                owners.intersection_update({BaseWorld.Access.APP})

    def includes_source(self, source: str) -> bool:
        """Whether the caller may access each object with this id. True as well for an id that no known object has.

        :param source: id of an operation, a fact source, an agent or a link
        """
        return self._owners.get(source, set()) <= self._allowed

    def includes(self, item) -> bool:
        """Whether the caller may access an item, a Fact or a Relationship. A relationship counts only if both of its facts do."""
        if isinstance(item, Relationship):
            ends = [end for end in (item.source, item.target) if isinstance(end, Fact)]
            return self._includes(item, item.origin) and all(self._includes(end, end.source) for end in ends)
        return self._includes(item, item.source)

    def _includes(self, item, source) -> bool:
        """Tell whether the caller may access one fact or relationship.

        :param item: the fact or relationship; its recorded team decides
        :param source: id of the object it belongs to, which decides if no team is recorded
        :return: True if the caller may access it
        """
        return item.access in self._allowed and (item.access != BaseWorld.Access.APP or self.includes_source(source))

    def access_to_record(self, source: str, item=None) -> BaseWorld.Access:
        """The access to record on an item that is added to a source, or moved to it: that of the source. In a source
        that is no known object, a moved item keeps its team and a new one gets the caller's.
        """
        owners = self._owners.get(source)
        if not owners and item:
            owners = {item.access}
            if item.access == BaseWorld.Access.APP:
                owners = self._owners.get(item.origin if isinstance(item, Relationship) else item.source, owners)
        teams = (owners or {self.team}) - {BaseWorld.Access.APP}
        if len(teams) > 1:
            return self.team
        return teams.pop() if teams else BaseWorld.Access.APP


class FactApiManager(BaseApiManager):
    """Does the work behind the requests for facts and relationships: finds, adds, changes and deletes what the caller may access in the knowledge service."""

    def __init__(self, data_svc, file_svc, knowledge_svc):
        super().__init__(data_svc=data_svc, file_svc=file_svc)
        self.knowledge_svc = knowledge_svc

    @staticmethod
    async def extract_data(request: web.Request):
        """Read the body of a request as JSON.

        :param request: the request
        :return: what the body holds, or None if it is empty
        :raises JsonHttpBadRequest: the body is no JSON, or has too many levels
        """
        fact_data = None
        raw_body = await request.text()
        if raw_body:
            try:
                fact_data = json.loads(raw_body)
                repr(fact_data)  # a message about what goes wrong later has this in it, and that can take more levels than to read the body
            except (JSONDecodeError, RecursionError) as e:  # the latter: too many levels of lists and objects
                raise JsonHttpBadRequest('Received invalid json', details=e)
        return fact_data

    async def verify_fact_integrity(self, data):
        out = []
        for x in data:
            try:
                out.append(x.display)
            except Exception as e:
                self.log.warning(f"Unable to properly display fact {x}. Specific error encountered - {e}.")
        return out

    async def verify_relationship_integrity(self, data):
        out = []
        for x in data:
            try:
                out.append(x.flat_display)
            except Exception as e:
                self.log.warning(f"Unable to properly display relationship {x}. Specific error encountered - {e}.")
        return out

    def filter_fact_updates(self, updates: dict) -> dict:
        """Keep only the fields a client may set on a fact: those the fact schema loads.
        Read-only (dump-only) fields, internal attributes and unknown names are dropped. The kept values are
        converted to the types a fact stores, e.g. the name of an origin type to its OriginType.

        :raises RequestValidationError: a kept value is not valid for its field.
        """
        filtered = self._filter_loadable_fields(updates, Fact)
        errors = Fact.schema.validate(filtered, partial=True)
        if errors:
            raise RequestValidationError(message='Invalid fact updates: %s' % errors, errors=errors)
        return self._convert_fact_values(filtered)

    def filter_relationship_updates(self, updates: dict) -> dict:
        """Keep only the fields a client may set on a relationship: those the relationship schema loads and, for
        the facts nested in it (source, target), those the fact schema loads. Read-only (dump-only) fields, internal
        attributes and unknown names are dropped at both levels. The kept values are converted to the types a
        relationship and its facts store.

        :raises RequestValidationError: a kept value is not valid for its field, e.g. a score that is not an
            integer.
        """
        filtered = self._filter_loadable_fields(updates, Relationship)
        for fact_field in ('source', 'target'):
            if isinstance(filtered.get(fact_field), dict):
                filtered[fact_field] = self._filter_loadable_fields(filtered[fact_field], Fact)
        errors = RelationshipSchema(partial=True).validate(filtered)
        if errors:
            raise RequestValidationError(message='Invalid relationship updates: %s' % errors, errors=errors)
        for name, value in filtered.items():
            if name not in ('source', 'target'):
                filtered[name] = Relationship.schema.fields[name].deserialize(value)
            elif isinstance(value, dict):
                filtered[name] = self._convert_fact_values(value)
        return filtered

    @staticmethod
    def _convert_fact_values(values: dict) -> dict:
        """Convert checked values from a request to the types that a fact stores.

        :param values: {name of a field of the fact schema: value as JSON has it}
        :return: the same names with the converted values
        """
        return {name: Fact.schema.fields[name].deserialize(value) for name, value in values.items()}

    def verify_source_access(self, source: str, access: dict):
        """:raises JsonHttpForbidden: the operation, fact source or agent with this id is not the caller's."""
        if not KnowledgeScope(self, access).includes_source(source):
            raise JsonHttpForbidden(f'Cannot access facts and relationships due to insufficient permissions: {source}')

    async def find_facts(self, criteria: dict, access: dict) -> list:
        """Find the facts that match and that the caller may access.

        :param criteria: the values to look for, by field of a fact
        :param access: access values of the caller under 'access'
        :return: list of Fact objects
        """
        scope = KnowledgeScope(self, access)
        return [fact for fact in await self.knowledge_svc.get_facts(criteria=criteria) if scope.includes(fact)]

    async def find_relationships(self, criteria: dict, access: dict) -> list:
        """Find the relationships that match and that the caller may access.

        :param criteria: the values to look for, by field of a relationship
        :param access: access values of the caller under 'access'
        :return: list of Relationship objects
        """
        scope = KnowledgeScope(self, access)
        return [relationship for relationship in await self.knowledge_svc.get_relationships(criteria=criteria)
                if scope.includes(relationship)]

    async def add_fact(self, fact: Fact, access: dict):
        """Add a fact to the knowledge service and record on it the team that its source belongs to.

        :param fact: the Fact; its `source` names the operation, fact source or agent that it belongs to
        :param access: access values of the caller under 'access'
        :raises JsonHttpForbidden: the caller may not access that source
        """
        self.verify_source_access(fact.source, access)
        scope = KnowledgeScope(self, access)
        fact.access = scope.access_to_record(fact.source)
        same_source = await self.knowledge_svc.get_facts(criteria=dict(source=fact.source))
        if any(stored == fact and not scope.includes(stored) for stored in same_source):
            fact.access = scope.team  # another team has the same fact
        await self.knowledge_svc.add_fact(fact)

    async def add_relationship(self, relationship: Relationship, access: dict):
        """Add a relationship to the knowledge service and record on it the team that its origin belongs to.

        :param relationship: the Relationship; its `origin` names the operation, fact source or agent that it belongs to
        :param access: access values of the caller under 'access'
        :raises JsonHttpForbidden: the caller may not access that origin
        """
        self.verify_source_access(relationship.origin, access)
        relationship.access = KnowledgeScope(self, access).access_to_record(relationship.origin)
        await self.knowledge_svc.add_relationship(relationship)

    async def update_facts(self, criteria: dict, updates: dict, access: dict) -> list:
        """Update the facts that match the criteria and that the caller may access.

        :raises JsonHttpForbidden: the updates name the source of another team.
        """
        facts = await self.find_facts(criteria, access)
        moves = [(fact, fact.source, updates['source']) for fact in facts if 'source' in updates]
        moved = self._verify_moves(moves, access)
        await self.knowledge_svc.update_fact(criteria=self._criteria_for(facts, criteria), updates=updates)
        for fact, recorded in moved:
            fact.access = recorded
        return facts

    async def update_relationships(self, criteria: dict, updates: dict, access: dict) -> list:
        """Update the relationships that match the criteria and that the caller may access.

        :raises JsonHttpForbidden: the updates name the origin, or for a fact the source, of another team.
        """
        relationships = await self.find_relationships(criteria, access)
        moves = [(item, item.origin, updates['origin']) for item in relationships if 'origin' in updates]
        for end in ('source', 'target'):
            if isinstance(updates.get(end), dict) and 'source' in updates[end]:
                facts = [getattr(item, end) for item in relationships]
                moves += [(fact, fact.source, updates[end]['source']) for fact in facts]
        moved = self._verify_moves(moves, access)
        await self.knowledge_svc.update_relationship(criteria=self._criteria_for(relationships, criteria),
                                                     updates=updates)
        for item, recorded in moved:
            item.access = recorded
        return relationships

    async def delete_facts(self, criteria: dict, access: dict) -> list:
        """Delete the facts that match the criteria and that the caller may access. A fact without a source is found with
        every source, but it belongs to none: criteria with a source delete only what has exactly that source. An empty
        text, which such a fact shows, stands for no source.
        """
        facts = [fact for fact in await self.find_facts(criteria, access)
                 if (fact.source or '') == (criteria.get('source', fact.source) or '')]
        await self.knowledge_svc.delete_fact(criteria=self._criteria_for(facts, criteria))
        return facts

    async def delete_relationships(self, criteria: dict, access: dict) -> list:
        """Delete the relationships that match the criteria and that the caller may access, with an origin in the criteria
        only those that have exactly that origin, see delete_facts.
        """
        relationships = [relationship for relationship in await self.find_relationships(criteria, access)
                         if relationship.origin == criteria.get('origin', relationship.origin)]
        await self.knowledge_svc.delete_relationship(criteria=self._criteria_for(relationships, criteria))
        return relationships

    @staticmethod
    def _criteria_for(items: list, criteria: dict) -> dict:
        """The criteria, narrowed to these items of those that match."""
        return dict(criteria or {}, _knowledge_id=tuple(item._knowledge_id for item in items))

    def _verify_moves(self, moves: list, access: dict) -> list:
        """Takes [(fact or relationship, its source, its new source)] -> [(fact or relationship, access to record)]."""
        scope = KnowledgeScope(self, access)
        moves = [(item, new) for item, old, new in moves if new != old]
        for _, new in moves:
            self.verify_source_access(new, access)
        return [(item, scope.access_to_record(new, item)) for item, new in moves]

    async def verify_operation_state(self, new_fact):
        """Check that a new fact does not go to an operation that has finished.

        :param new_fact: the Fact; if its `source` is no operation, there is nothing to check
        :raises InvalidOperationStateError: the operation has finished
        """
        operation = await self._data_svc.locate('operations', match=dict(id=new_fact.source))
        if operation and await operation[0].is_finished():
            raise InvalidOperationStateError("Cannot add fact to finished operation.")
