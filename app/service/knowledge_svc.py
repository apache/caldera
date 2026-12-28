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

from importlib import import_module

from app.objects.secondclass.c_fact import Fact, OriginType
from app.objects.secondclass.c_relationship import Relationship
from app.objects.secondclass.c_rule import Rule
from app.service.interfaces.i_knowledge_svc import KnowledgeServiceInterface
from app.utility.base_knowledge_svc import BaseKnowledgeService
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld


class KnowledgeService(KnowledgeServiceInterface, BaseService):
    """The service that keeps what the server knows: facts, relationships between them, and rules. Its store does the work; new and changed facts also send an event."""

    def __init__(self):
        self.log = self.add_service('knowledge_svc', self)
        self.__loaded_knowledge_module = BaseKnowledgeService()

    @staticmethod
    def _load_module(module_type, module_info):
        module = import_module(module_info['module'])
        return getattr(module, module_type)(module_info)

    async def add_fact(self, fact, constraints=None):
        if isinstance(fact, Fact):
            await self.get_service('event_svc').fire_event(exchange='fact', queue='added', fact=fact.display, constraints=constraints)
            return await self.__loaded_knowledge_module._add_fact(fact, constraints)

    async def update_fact(self, criteria, updates):
        """Change every stored fact that matches, and send the event 'updated' for facts before that.

        :param criteria: fields that a fact must have, with their values
        :param updates: fields to change, with their new values
        """
        # events are sent as JSON: name the origin type, as Fact.display does, and leave out the internal ids
        event_updates = {k: v.name if isinstance(v, OriginType) else v for k, v in updates.items()}
        event_criteria = criteria and {k: v for k, v in criteria.items() if k != '_knowledge_id'}
        await self.get_service('event_svc').fire_event(exchange='fact', queue='updated', criteria=event_criteria, updates=event_updates)
        return await self.__loaded_knowledge_module._update_fact(criteria, updates)

    async def get_facts(self, criteria, restrictions=None):
        return await self.__loaded_knowledge_module._get_facts(criteria, restrictions)

    async def delete_fact(self, criteria):
        return await self.__loaded_knowledge_module._delete_fact(criteria)

    async def get_meta_facts(self, meta_fact=None, agent=None, group=None):
        return await self.__loaded_knowledge_module._get_meta_facts(meta_fact, agent, group)

    async def get_fact_origin(self, fact):
        return await self.__loaded_knowledge_module._get_fact_origin(fact)

    async def check_fact_exists(self, fact, listing=None):
        searchable = fact.display
        if not listing:
            results = await self.get_facts(criteria=searchable)
        else:
            results = any([fact == x for x in listing])
        if results:
            return True
        return False

    async def record_access(self, source_ids: set, access: BaseWorld.Access):
        """Note the access of facts and relationships, so that it stays known when what they came from is deleted. Those that have one of their own already keep it.

        :param source_ids: ids that the facts have as their source and the relationships as their origin
        :param access: the access to note
        """
        return await self.__loaded_knowledge_module._record_access(source_ids, access)

    # -- Relationships --

    async def get_relationships(self, criteria, restrictions=None):
        return await self.__loaded_knowledge_module._get_relationships(criteria, restrictions)

    async def add_relationship(self, relationship, constraints=None):
        if isinstance(relationship, Relationship):
            return await self.__loaded_knowledge_module._add_relationship(relationship, constraints)

    async def update_relationship(self, criteria, updates):
        return await self.__loaded_knowledge_module._update_relationship(criteria, updates)

    async def delete_relationship(self, criteria):
        return await self.__loaded_knowledge_module._delete_relationship(criteria)

    # --- Rules ---
    async def add_rule(self, rule, constraints=None):
        if isinstance(rule, Rule):
            return await self.__loaded_knowledge_module._add_rule(rule, constraints)

    async def get_rules(self, criteria, restrictions=None):
        return await self.__loaded_knowledge_module._get_rules(criteria)

    async def delete_rule(self, criteria):
        return await self.__loaded_knowledge_module._delete_rule(criteria)

    async def save_state(self):
        return await self.__loaded_knowledge_module._save_state()

    async def restore_state(self):
        return await self.__loaded_knowledge_module._restore_state()

    async def destroy(self):
        return self.__loaded_knowledge_module._destroy()
