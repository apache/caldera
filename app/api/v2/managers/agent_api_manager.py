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

from app.api.v2.managers.base_api_manager import BaseApiManager
from app.api.v2.responses import JsonHttpNotFound


class AgentApiManager(BaseApiManager):
    def __init__(self, data_svc, file_svc):
        super().__init__(data_svc=data_svc, file_svc=file_svc)

    async def get_deploy_commands(self, ability_id: str = None):
        deployment_abilities = []
        if ability_id:
            deployment_abilities.extend(await self._data_svc.locate('abilities', {'ability_id': ability_id}))
        else:
            for deployment_id in list(self.get_config(name='agents', prop='deployments')):
                deployment_abilities.extend(await self._data_svc.locate('abilities', {'ability_id': deployment_id}))

        raw_abilities = []
        for ability in deployment_abilities:
            for executor in ability.executors:
                variations = [{'description': v.description, 'command': v.raw_command} for v in executor.variations]
                raw_abilities.append({'name': ability.name, 'platform': executor.platform, 'executor': executor.name,
                                      'description': ability.description, 'command': executor.command,
                                      'variations': variations})

        app_config = {k: v for k, v in self.get_config().items() if k.startswith('app.')}
        app_config.update({f'agents.{k}': v for k, v in self.get_config(name='agents').items()})

        return dict(abilities=raw_abilities, app_config=app_config)

    async def kill_agent(self, target_paw: str, access: dict = None):
        """Takes a paw and the caller's access -> marks that agent to stop. 404 when no agent with that paw matches
        the caller's access (as for an unknown paw); access=None, the trusted in-process path, is not checked."""
        agents = await self._data_svc.locate('agents', {'paw': target_paw})
        if access is not None:
            agents = [a for a in agents if access.get('access') and a.match(access)]
        if not agents:
            raise JsonHttpNotFound(f'Agent {target_paw} not found.')
        target = agents[0]
        await target.kill()
        return {'response': 'Ok'}
