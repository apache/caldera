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
import base64
import gc
import marshmallow as ma
import os
import uuid
import pytest

from aiohttp import web
from unittest.mock import AsyncMock, MagicMock

from app.api.rest_api import RestApi
from app.objects.c_ability import Ability
from app.objects.c_agent import Agent
from app.objects.c_adversary import Adversary
from app.objects.secondclass.c_executor import Executor
from app.objects.secondclass.c_fact import Fact
from app.objects.c_objective import Objective
from app.objects.c_operation import Operation
from app.service.rest_svc import RestService
from app.utility.base_world import BaseWorld


@pytest.mark.usefixtures(
    "data_svc",
    "setup_rest_svc_test"
)
class TestRestSvc:

    def test_delete_operation(self, event_loop, rest_svc, data_svc, monkeypatch):
        # It takes its objective and goes no further: its planner does not exist, so it would end during the test.
        monkeypatch.setattr(Operation, 'run', lambda operation, services: operation._load_objective(services.get('data_svc')))
        # PART A: Create an operation
        expected_operation = {'name': 'My Test Operation',
                              'adversary': {'description': 'an empty adversary profile', 'name': 'ad-hoc',
                                            'adversary_id': 'ad-hoc', 'atomic_ordering': [],
                                            'objective': '495a9828-cab1-44dd-a0ca-66e58177d8cc',
                                            'tags': [], 'has_repeatable_abilities': False, 'plugin': None}, 'state': 'finished',
                              'planner': {'name': 'test', 'description': None, 'module': 'test',
                                          'stopping_conditions': [], 'params': {}, 'allow_repeatable_abilities': False,
                                          'ignore_enforcement_modules': [], 'id': '123', 'plugin': '', 'supports_steps': False}, 'jitter': '2/8',
                              'host_group': [{'trusted': True, 'architecture': 'unknown', 'watchdog': 0,
                                              'contact': 'unknown', 'username': 'unknown', 'links': [], 'sleep_max': 8,
                                              'exe_name': 'unknown', 'executors': ['pwsh', 'psh'], 'ppid': 0,
                                              'sleep_min': 2, 'server': '://None:None', 'platform': 'windows',
                                              'host': 'unknown', 'paw': '123', 'pid': 0,
                                              'display_name': 'unknown$unknown', 'group': 'red', 'location': 'unknown',
                                              'privilege': 'User', 'proxy_receivers': {}, 'proxy_chain': [],
                                              'origin_link_id': '', 'deadman_enabled': False,
                                              'available_contacts': ['unknown'], 'pending_contact': 'unknown',
                                              'host_ip_addrs': [], 'upstream_dest': '://None:None', 'status': 'alive'}],
                              'visibility': 50, 'autonomous': 1, 'chain': [], 'auto_close': False,
                              'obfuscator': 'plain-text', 'use_learning_parsers': False,
                              'group': '',
                              'source': '',
                              'objective': {'goals': [{'value': 'complete',
                                                                'operator': '==',
                                                                'target': 'exhaustion',
                                                                'achieved': False,
                                                                'count': 1048576}],
                                            'percentage': 0.0, 'description': '', 'limits': {},
                                            'run_every_step': True,
                                            'id': '495a9828-cab1-44dd-a0ca-66e58177d8cc',
                                            'name': 'default'},
                              'stopped_because': '',
                              'progress': {'steps_used': 0, 'minutes_used': 0,
                                           'goals': [{'target': 'exhaustion', 'achieved': False, 'facts': []}]}}
        internal_rest_svc = rest_svc(event_loop)
        operation = event_loop.run_until_complete(internal_rest_svc.create_operation(access=dict(
            access=(internal_rest_svc.Access.RED, internal_rest_svc.Access.APP)),
            data=dict(name='My Test Operation', planner='test', source='123', state='finished')))
        operation_id = operation[0]["id"]
        expected_operation['id'] = operation_id
        found_operation = event_loop.run_until_complete(data_svc.locate('operations', match=dict(id=operation_id)))[0].display
        found_operation['host_group'][0].pop('last_seen')
        found_operation.pop('start')
        found_operation["host_group"][0].pop("created")
        assert found_operation == expected_operation

        # PART B: Delete the operation (that was created in Part A) from the data service
        # without its end, which it may have by now: its planner has no module, so it does not go on
        delete_criteria = {'id': operation_id, 'base_timeout': 180, 'link_timeout': 30,
                           'name': 'My Test Operation', 'jitter': '2/8', 'state': 'finished', 'autonomous': True,
                           'last_ran': None, 'obfuscator': 'plain-text', 'auto_close': False, 'visibility': 50,
                           'chain': [], 'potential_links': []}
        event_loop.run_until_complete(internal_rest_svc.delete_operation(
            access=dict(access=(internal_rest_svc.Access.RED, internal_rest_svc.Access.APP)),
            data=delete_criteria))
        assert event_loop.run_until_complete(data_svc.locate('operations', match=dict(id=operation_id))) == []

    def test_display_objects_scopes_operations_by_access(self, event_loop, rest_svc, data_svc):
        internal_rest_svc = rest_svc(event_loop)
        red_access = dict(access=(internal_rest_svc.Access.RED, internal_rest_svc.Access.APP))
        blue_access = dict(access=(internal_rest_svc.Access.BLUE, internal_rest_svc.Access.APP))

        operation = event_loop.run_until_complete(internal_rest_svc.create_operation(
            access=red_access,
            data=dict(name='Red Owned Operation', planner='test', source='123', state='finished')))
        operation_id = operation[0]['id']

        # A BLUE-only caller must not see the RED-owned operation
        blue_results = event_loop.run_until_complete(
            internal_rest_svc.display_objects('operations', {'id': operation_id, **blue_access}))
        assert blue_results == []

        # The RED owner must still see it
        red_results = event_loop.run_until_complete(
            internal_rest_svc.display_objects('operations', {'id': operation_id, **red_access}))
        assert len(red_results) == 1
        assert red_results[0]['id'] == operation_id

    def test_delete_operation_denies_other_access(self, event_loop, rest_svc, data_svc):
        internal_rest_svc = rest_svc(event_loop)
        red_access = dict(access=(internal_rest_svc.Access.RED, internal_rest_svc.Access.APP))
        blue_access = dict(access=(internal_rest_svc.Access.BLUE, internal_rest_svc.Access.APP))

        operation = event_loop.run_until_complete(internal_rest_svc.create_operation(
            access=red_access,
            data=dict(name='Red Owned Delete Target', planner='test', source='123', state='finished')))
        operation_id = operation[0]['id']

        # A BLUE caller cannot delete a RED-owned operation
        response = event_loop.run_until_complete(internal_rest_svc.delete_operation(
            access=blue_access, data=dict(id=operation_id)))
        assert 'Delete action completed' == response
        assert len(event_loop.run_until_complete(
            data_svc.locate('operations', match=dict(id=operation_id)))) == 1

        # The RED owner can delete it
        response = event_loop.run_until_complete(internal_rest_svc.delete_operation(
            access=red_access, data=dict(id=operation_id)))
        assert 'Delete action completed' == response
        assert event_loop.run_until_complete(data_svc.locate('operations', match=dict(id=operation_id))) == []

    def test_delete_operation_by_name_inprocess(self, event_loop, rest_svc, data_svc):
        """Regression: an in-process caller (access=None) such as training deletes by name only."""
        internal_rest_svc = rest_svc(event_loop)
        red_access = dict(access=(internal_rest_svc.Access.RED, internal_rest_svc.Access.APP))
        operation = event_loop.run_until_complete(internal_rest_svc.create_operation(
            access=red_access,
            data=dict(name='TrainingNamedOp', planner='test', source='123', state='finished')))
        operation_id = operation[0]['id']

        # training-style call: name only, no access -> must delete the matched op by name
        response = event_loop.run_until_complete(internal_rest_svc.delete_operation(data=dict(name='TrainingNamedOp')))
        assert 'Delete action completed' == response
        assert event_loop.run_until_complete(data_svc.locate('operations', match=dict(id=operation_id))) == []

    def test_delete_operation_empty_is_noop(self, event_loop, rest_svc, data_svc):
        """An empty body must delete nothing, even with an access group supplied."""
        internal_rest_svc = rest_svc(event_loop)
        red_access = dict(access=(internal_rest_svc.Access.RED, internal_rest_svc.Access.APP))
        operation = event_loop.run_until_complete(internal_rest_svc.create_operation(
            access=red_access,
            data=dict(name='EmptyGuardOp', planner='test', source='123', state='finished')))
        operation_id = operation[0]['id']

        response = event_loop.run_until_complete(internal_rest_svc.delete_operation({}, access={'access': (internal_rest_svc.Access.RED,)}))
        assert 'Delete action completed' == response
        # nothing was deleted
        assert len(event_loop.run_until_complete(data_svc.locate('operations', match=dict(id=operation_id)))) == 1

    def test_delete_adversary_positional(self, event_loop, rest_svc, data_svc, file_svc):
        """Regression: delete_adversary binds data positionally with access defaulting to None."""
        internal_rest_svc = rest_svc(event_loop)
        event_loop.run_until_complete(data_svc.store(
            Adversary(adversary_id='pos-adv', name='positional', description='test', atomic_ordering=[])))
        data = """
---
- id: pos-adv
  name: positional
  description: test
  atomic_ordering:
        """
        adversary_file = 'data/adversaries/pos-adv.yml'
        with open(adversary_file, 'w') as f:
            f.write(data)

        response = event_loop.run_until_complete(internal_rest_svc.delete_adversary(dict(adversary_id='pos-adv')))
        assert 'Delete action completed' == response
        assert event_loop.run_until_complete(
            data_svc.locate('adversaries', match=dict(adversary_id='pos-adv'))) == []
        assert not os.path.exists(adversary_file)

    def test_display_operation_report_denies_other_access(self, event_loop, rest_svc, data_svc):
        internal_rest_svc = rest_svc(event_loop)
        red_access = dict(access=(internal_rest_svc.Access.RED, internal_rest_svc.Access.APP))
        blue_access = dict(access=(internal_rest_svc.Access.BLUE, internal_rest_svc.Access.APP))
        operation = event_loop.run_until_complete(internal_rest_svc.create_operation(
            access=red_access,
            data=dict(name='Red Report Op', planner='test', source='123', state='finished')))
        op_id = operation[0]['id']

        with pytest.raises(web.HTTPForbidden):
            event_loop.run_until_complete(internal_rest_svc.display_operation_report(
                {'op_id': op_id, 'format': 'unsupported'}, access=blue_access))

        # owner passes the access gate (unsupported format short-circuits afterward)
        result = event_loop.run_until_complete(internal_rest_svc.display_operation_report(
            {'op_id': op_id, 'format': 'unsupported'}, access=red_access))
        assert result == ''

    def test_display_operation_report_missing_returns_404(self, event_loop, rest_svc, data_svc):
        internal_rest_svc = rest_svc(event_loop)
        red_access = dict(access=(internal_rest_svc.Access.RED, internal_rest_svc.Access.APP))
        with pytest.raises(web.HTTPNotFound):
            event_loop.run_until_complete(internal_rest_svc.display_operation_report(
                {'op_id': 'does-not-exist'}, access=red_access))

    def test_update_operation_denies_other_access(self, event_loop, rest_svc, data_svc):
        internal_rest_svc = rest_svc(event_loop)
        red_access = dict(access=(internal_rest_svc.Access.RED, internal_rest_svc.Access.APP))
        blue_access = dict(access=(internal_rest_svc.Access.BLUE, internal_rest_svc.Access.APP))
        operation = event_loop.run_until_complete(internal_rest_svc.create_operation(
            access=red_access,
            data=dict(name='Red Update Op', planner='test', source='123', state='finished')))
        op_id = operation[0]['id']

        with pytest.raises(web.HTTPForbidden):
            event_loop.run_until_complete(internal_rest_svc.update_operation(op_id, access=blue_access))

        # owner passes the access gate (no state/autonomous/obfuscator change -> returns None)
        assert event_loop.run_until_complete(internal_rest_svc.update_operation(op_id, access=red_access)) is None

    def test_update_operation_missing_returns_404(self, event_loop, rest_svc, data_svc):
        internal_rest_svc = rest_svc(event_loop)
        red_access = dict(access=(internal_rest_svc.Access.RED, internal_rest_svc.Access.APP))
        with pytest.raises(web.HTTPNotFound):
            event_loop.run_until_complete(internal_rest_svc.update_operation('does-not-exist', access=red_access))

    def test_get_potential_links_denies_other_access(self, event_loop, rest_svc, data_svc):
        internal_rest_svc = rest_svc(event_loop)
        red_access = dict(access=(internal_rest_svc.Access.RED, internal_rest_svc.Access.APP))
        blue_access = dict(access=(internal_rest_svc.Access.BLUE, internal_rest_svc.Access.APP))
        operation = event_loop.run_until_complete(internal_rest_svc.create_operation(
            access=red_access,
            data=dict(name='Red Links Op', planner='test', source='123', state='finished')))
        op_id = operation[0]['id']

        with pytest.raises(web.HTTPForbidden):
            event_loop.run_until_complete(internal_rest_svc.get_potential_links(op_id, access=blue_access))

        # owner passes the access gate; marking the op finished short-circuits the planning machinery
        op_obj = event_loop.run_until_complete(data_svc.locate('operations', match=dict(id=op_id)))[0]
        op_obj.finish = internal_rest_svc.get_current_timestamp()
        assert event_loop.run_until_complete(internal_rest_svc.get_potential_links(op_id, access=red_access)) == []

    def test_get_potential_links_missing_returns_404(self, event_loop, rest_svc, data_svc):
        internal_rest_svc = rest_svc(event_loop)
        red_access = dict(access=(internal_rest_svc.Access.RED, internal_rest_svc.Access.APP))
        with pytest.raises(web.HTTPNotFound):
            event_loop.run_until_complete(internal_rest_svc.get_potential_links('does-not-exist', access=red_access))

    def test_display_result_denies_other_access(self, event_loop, rest_svc, data_svc, app_svc, file_svc,
                                                operation, link, adversary):
        internal_rest_svc = rest_svc(event_loop)
        internal_rest_svc.add_service('app_svc', app_svc)
        internal_rest_svc.add_service('data_svc', data_svc)
        internal_rest_svc.add_service('file_svc', file_svc)
        red_access = dict(access=(internal_rest_svc.Access.RED, internal_rest_svc.Access.APP))
        blue_access = dict(access=(internal_rest_svc.Access.BLUE, internal_rest_svc.Access.APP))

        ability_obj = event_loop.run_until_complete(data_svc.locate('abilities', match=dict(ability_id='456')))[0]
        executor_obj = list(ability_obj.executors)[0]
        op = operation(name='Red Result Op', agents=[], adversary=adversary(), id='red-result-op',
                       access=internal_rest_svc.Access.RED, state='running')
        link_obj = link(command='', paw='result-paw', ability=ability_obj, executor=executor_obj, id='red-result-link')
        op.add_link(link_obj)
        event_loop.run_until_complete(data_svc.store(op))

        with pytest.raises(web.HTTPForbidden):
            event_loop.run_until_complete(internal_rest_svc.display_result({'link_id': 'red-result-link'},
                                                                           access=blue_access))

        result = event_loop.run_until_complete(internal_rest_svc.display_result({'link_id': 'red-result-link'},
                                                                                access=red_access))
        assert 'link' in result

    def test_display_result_missing_returns_404(self, event_loop, rest_svc, data_svc, app_svc):
        internal_rest_svc = rest_svc(event_loop)
        internal_rest_svc.add_service('app_svc', app_svc)
        internal_rest_svc.add_service('data_svc', data_svc)
        red_access = dict(access=(internal_rest_svc.Access.RED, internal_rest_svc.Access.APP))
        with pytest.raises(web.HTTPNotFound):
            event_loop.run_until_complete(internal_rest_svc.display_result({'link_id': 'no-such-link'},
                                                                           access=red_access))

    def test_apply_potential_link_denies_other_access(self, event_loop, rest_svc, data_svc, app_svc,
                                                      operation, link, adversary):
        internal_rest_svc = rest_svc(event_loop)
        internal_rest_svc.add_service('app_svc', app_svc)
        internal_rest_svc.add_service('data_svc', data_svc)
        red_access = dict(access=(internal_rest_svc.Access.RED, internal_rest_svc.Access.APP))
        blue_access = dict(access=(internal_rest_svc.Access.BLUE, internal_rest_svc.Access.APP))

        ability_obj = event_loop.run_until_complete(data_svc.locate('abilities', match=dict(ability_id='456')))[0]
        executor_obj = list(ability_obj.executors)[0]
        # the link's target agent must exist and match the caller (red agent: group defaults to red)
        event_loop.run_until_complete(data_svc.store(Agent(paw='apply-paw', sleep_min=2, sleep_max=8, watchdog=0)))
        op = operation(name='Red Apply Op', agents=[], adversary=adversary(), id='red-apply-op',
                       access=internal_rest_svc.Access.RED, state='running')
        link_obj = link(command='', paw='apply-paw', ability=ability_obj, executor=executor_obj, id='red-apply-link')
        op.add_link(link_obj)
        event_loop.run_until_complete(data_svc.store(op))

        try:
            with pytest.raises(web.HTTPForbidden):
                event_loop.run_until_complete(internal_rest_svc.apply_potential_link(link_obj, access=blue_access))

            # owner passes the access gate; the running op applies the link
            assert event_loop.run_until_complete(
                internal_rest_svc.apply_potential_link(link_obj, access=red_access)) == 'red-apply-link'
        finally:
            event_loop.run_until_complete(data_svc.remove('agents', dict(paw='apply-paw')))

    def test_apply_potential_link_missing_returns_404(self, event_loop, rest_svc, data_svc, app_svc,
                                                      link, adversary):
        internal_rest_svc = rest_svc(event_loop)
        internal_rest_svc.add_service('app_svc', app_svc)
        internal_rest_svc.add_service('data_svc', data_svc)
        red_access = dict(access=(internal_rest_svc.Access.RED, internal_rest_svc.Access.APP))

        ability_obj = event_loop.run_until_complete(data_svc.locate('abilities', match=dict(ability_id='456')))[0]
        executor_obj = list(ability_obj.executors)[0]
        orphan_link = link(command='', paw='orphan-paw', ability=ability_obj, executor=executor_obj, id='orphan-link')
        with pytest.raises(web.HTTPNotFound):
            event_loop.run_until_complete(internal_rest_svc.apply_potential_link(orphan_link, access=red_access))

    def test_get_agent_configuration_scopes_by_access(self, event_loop, rest_svc, data_svc):
        internal_rest_svc = rest_svc(event_loop)
        red_access = dict(access=(internal_rest_svc.Access.RED, internal_rest_svc.Access.APP))
        blue_access = dict(access=(internal_rest_svc.Access.BLUE, internal_rest_svc.Access.APP))

        red_ability = Ability(ability_id='red-cfg', name='red config', executors=[
            Executor(name='sh', platform='linux', command='id')])
        red_ability.access = internal_rest_svc.Access.RED
        event_loop.run_until_complete(data_svc.store(red_ability))

        # RED owner sees its ability
        red_cfg = event_loop.run_until_complete(
            internal_rest_svc.get_agent_configuration(dict(ability_id='red-cfg'), access=red_access))
        assert len(red_cfg['abilities']) == 1

        # BLUE caller does not
        blue_cfg = event_loop.run_until_complete(
            internal_rest_svc.get_agent_configuration(dict(ability_id='red-cfg'), access=blue_access))
        assert blue_cfg['abilities'] == []

        # in-process caller (access=None) is unrestricted
        inproc_cfg = event_loop.run_until_complete(
            internal_rest_svc.get_agent_configuration(dict(ability_id='red-cfg')))
        assert len(inproc_cfg['abilities']) == 1

    def test_task_agent_with_ability_denies_other_access(self, event_loop, rest_svc, data_svc, planning_svc,
                                                         knowledge_svc, obfuscator, fire_event_mock):
        internal_rest_svc = rest_svc(event_loop)
        blue_access = dict(access=(internal_rest_svc.Access.BLUE, internal_rest_svc.Access.APP))

        # Use a throwaway RED agent so tasking never mutates the shared setup agent's links.
        task_agent = Agent(paw='task-agent', sleep_min=2, sleep_max=8, watchdog=0, executors=['psh'],
                           platform='windows')
        event_loop.run_until_complete(data_svc.store(task_agent))
        try:
            # a BLUE caller cannot locate the RED agent, so nothing is tasked
            blue_links = event_loop.run_until_complete(
                internal_rest_svc.task_agent_with_ability('task-agent', '123', 'plain-text', access=blue_access))
            assert blue_links == []

            # in-process caller (access=None) is unrestricted and finds the agent
            inproc_links = event_loop.run_until_complete(
                internal_rest_svc.task_agent_with_ability('task-agent', '123', 'plain-text'))
            assert len(inproc_links) >= 1

            # the facts it is given belong to the agent's team, also when the agent is deleted
            fact = Fact(trait='task.agent.fact', value='1')
            event_loop.run_until_complete(
                internal_rest_svc.task_agent_with_ability('task-agent', '123', 'plain-text', facts=[fact]))
            assert (fact.source, fact.access) == ('task-agent', internal_rest_svc.Access.RED)
        finally:
            event_loop.run_until_complete(data_svc.remove('agents', dict(paw='task-agent')))

    def test_create_operation(self, event_loop, rest_svc, data_svc):
        want = {'name': 'Test',
                'adversary': {'description': 'an empty adversary profile', 'name': 'ad-hoc', 'adversary_id': 'ad-hoc',
                              'atomic_ordering': [], 'objective': '495a9828-cab1-44dd-a0ca-66e58177d8cc', 'tags': [],
                              'has_repeatable_abilities': False, 'plugin': None},
                'state': 'finished',
                'planner': {'name': 'test', 'description': None, 'module': 'test', 'stopping_conditions': [],
                            'params': {},
                            'ignore_enforcement_modules': [], 'id': '123', 'allow_repeatable_abilities': False, 'plugin': '',
                            'supports_steps': False},
                'jitter': '2/8',
                'group': '',
                'source': '',
                'host_group': [
                    {'trusted': True, 'architecture': 'unknown', 'watchdog': 0, 'contact': 'unknown',
                     'username': 'unknown', 'links': [], 'sleep_max': 8, 'exe_name': 'unknown',
                     'executors': ['pwsh', 'psh'], 'ppid': 0, 'sleep_min': 2, 'server': '://None:None',
                     'platform': 'windows', 'host': 'unknown', 'paw': '123', 'pid': 0,
                     'display_name': 'unknown$unknown', 'group': 'red', 'location': 'unknown', 'privilege': 'User',
                     'proxy_receivers': {}, 'proxy_chain': [], 'origin_link_id': '',
                     'deadman_enabled': False, 'available_contacts': ['unknown'], 'pending_contact': 'unknown',
                     'host_ip_addrs': [], 'upstream_dest': '://None:None', 'status': 'alive'}],
                'visibility': 50, 'autonomous': 1, 'chain': [], 'auto_close': False, 'objective': '',
                'obfuscator': 'plain-text', 'use_learning_parsers': False, 'stopped_because': '',
                'progress': {'steps_used': 0, 'minutes_used': 0, 'goals': []}}
        internal_rest_svc = rest_svc(event_loop)
        operation = event_loop.run_until_complete(internal_rest_svc.create_operation(access=dict(
            access=(internal_rest_svc.Access.RED, internal_rest_svc.Access.APP)),
            data=dict(name='Test', planner='test', source='123', state='finished')))
        operation[0].pop('id')
        operation[0]['host_group'][0].pop('last_seen')
        operation[0].pop('start')
        operation[0]['host_group'][0].pop('created')
        assert want == operation[0]

    def test_create_operation_runs_on_the_loop_that_serves_it(self, event_loop, data_svc):
        """A RestService built before the serving loop starts a new v1 operation on the loop that serves the request."""
        built_before_serving = RestService()
        serving_loop = asyncio.new_event_loop()
        asyncio.set_event_loop(serving_loop)
        try:
            operation = serving_loop.run_until_complete(built_before_serving.create_operation(access=dict(
                access=(built_before_serving.Access.RED, built_before_serving.Access.APP)),
                data=dict(name='Served', group='no-agents', planner='test', source='123')))
            serving_loop.run_until_complete(asyncio.sleep(0.1))
            stored = serving_loop.run_until_complete(data_svc.locate('operations', match=dict(id=operation[0]['id'])))
            objective = stored[0].display['objective']
            assert objective
            assert 'default' == objective['name']
        finally:
            asyncio.set_event_loop(event_loop)
            serving_loop.close()

    def test_create_operation_keeps_a_waiting_operation_alive(self, event_loop, rest_svc, data_svc, monkeypatch):
        internal_rest_svc = rest_svc(event_loop)
        destroyed = []

        async def wait_on_a_future_nothing_else_holds(operation, services):
            try:
                await asyncio.get_running_loop().create_future()
            except GeneratorExit:
                destroyed.append(operation.name)
                raise

        async def create_then_collect_garbage():
            await internal_rest_svc.create_operation(access=dict(
                access=(internal_rest_svc.Access.RED, internal_rest_svc.Access.APP)),
                data=dict(name='Waiting', group='no-agents', planner='test', source='123'))
            await asyncio.sleep(0)
            gc.collect()

        monkeypatch.setattr(Operation, 'run', wait_on_a_future_nothing_else_holds)
        try:
            event_loop.run_until_complete(create_then_collect_garbage())
            assert not destroyed
        finally:
            for task in asyncio.all_tasks(event_loop):
                task.cancel()
            event_loop.run_until_complete(asyncio.sleep(0))

    def test_delete_ability(self, event_loop, rest_svc, file_svc):
        internal_rest_svc = rest_svc(event_loop)
        response = event_loop.run_until_complete(internal_rest_svc.delete_ability(
            access=dict(access=(internal_rest_svc.Access.RED, internal_rest_svc.Access.APP)),
            data=dict(ability_id='123')))
        assert 'Delete action completed' == response

    def test_persist_objective_single_new(self, event_loop, rest_svc, file_svc):
        internal_rest_svc = rest_svc(event_loop)
        req = {
                'name': 'new objective',
                'description': 'test new objective',
                'goals': [
                    {
                        'count': 1,
                        'operator': '*',
                        'target': 'host.user.name',
                        'value': 'NA'
                    }
                ]
            }
        objs = event_loop.run_until_complete(internal_rest_svc.persist_objective({'access': [BaseWorld.Access.RED]}, req))
        # clear out subobject difference
        objs[0]['goals'][0].pop('achieved')
        assert req.items() <= objs[0].items()

    def test_persist_objective_single_existing(self, event_loop, rest_svc, file_svc):
        internal_rest_svc = rest_svc(event_loop)
        req = {
                'name': 'new objective',
                'description': 'test new objective',
                'goals': [
                    {
                        'count': 1,
                        'operator': '*',
                        'target': 'host.user.name',
                        'value': 'NA'
                    }
                ]
            }
        objs = event_loop.run_until_complete(internal_rest_svc.persist_objective({'access': [BaseWorld.Access.RED]}, req))
        # clear out subobject difference
        objs[0]['goals'][0].pop('achieved')
        assert req.items() <= objs[0].items()
        # modify
        modified_req = {'id': objs[0]['id'], 'description': 'modified objective'}
        modified_objs = event_loop.run_until_complete(internal_rest_svc.persist_objective({'access': [BaseWorld.Access.RED]}, modified_req))
        assert modified_req.items() <= modified_objs[0].items()

    async def test_persist_objective_checks_limits_before_it_writes(self, data_svc):
        access = {'access': [BaseWorld.Access.RED]}
        data = {'bulk': [{'id': 'limits-good', 'name': 'good'}, {'id': 'limits-bad', 'name': 'bad', 'limits': {'max_steps': 'ten'}}]}
        with pytest.raises(ma.ValidationError):
            await RestService().persist_objective(access, data)
        for objective_id in ('limits-good', 'limits-bad'):
            assert not os.path.exists('data/objectives/%s.yml' % objective_id)
            assert not await data_svc.locate('objectives', dict(id=objective_id))

    async def test_persist_objective_keeps_limits_that_are_not_sent(self, init_base_world, data_svc, file_svc):
        access = {'access': [BaseWorld.Access.RED]}
        try:
            limits = {'max_steps': 5, 'max_minutes': 60}
            for sent, stored in (({'limits': limits}, limits), ({}, limits), ({'limits': {}}, {})):
                saved = await RestService().persist_objective(access, {'id': 'limits-kept', 'name': 'kept', **sent})
                assert saved[0]['limits'] == stored
        finally:
            os.remove('data/objectives/limits-kept.yml')

    async def test_persist_objective_does_not_drop_limits_that_cannot_be_read(self, init_base_world, data_svc, file_svc):
        await data_svc.store(Objective(id='limits-unread', name='unread'))
        objective = (await data_svc.locate('objectives', dict(id='limits-unread')))[0]
        objective.limits, objective.access = None, BaseWorld.Access.RED
        with pytest.raises(ma.ValidationError, match='cannot be read'):
            await RestService().persist_objective({'access': [BaseWorld.Access.RED]}, {'id': 'limits-unread', 'name': 'new'})
        assert not os.path.exists('data/objectives/limits-unread.yml')

    async def test_persist_objective_saves_all_or_nothing(self, init_base_world, data_svc, file_svc):
        """The second objective would lose its limits, so the first one is not saved either."""
        await data_svc.store(Objective(id='limits-unread', name='unread'))
        (await data_svc.locate('objectives', dict(id='limits-unread')))[0].limits = None
        with pytest.raises(ma.ValidationError, match='cannot be read'):
            await RestService().persist_objective({'access': [BaseWorld.Access.RED]}, {'bulk': [
                {'id': 'limits-first', 'name': 'first'}, {'id': 'limits-unread', 'name': 'new'}]})
        assert not os.path.exists('data/objectives/limits-first.yml')
        assert not await data_svc.locate('objectives', dict(id='limits-first'))

    async def test_operation_with_a_missing_objective_is_refused(self, data_svc):
        await data_svc.store(Adversary(adversary_id='no-objective', name='no objective', objective='gone'))
        operations = len(await data_svc.locate('operations'))
        with pytest.raises(ma.ValidationError, match='gone'):
            await RestService().create_operation(access=dict(access=(BaseWorld.Access.RED,)), data=dict(
                name='Test', planner='test', source='123', adversary_id='no-objective'))
        assert len(await data_svc.locate('operations')) == operations

    async def test_saving_an_adversary_keeps_the_objective_it_names(self, init_base_world, data_svc, file_svc):
        try:
            default = '495a9828-cab1-44dd-a0ca-66e58177d8cc'
            for objective, stored in (({'objective': 'gone'}, 'gone'), ({}, default), ({'objective': ''}, default),
                                      ({'objective': []}, default), ({'objective': {'id': 'gone', 'name': 'shown whole'}}, 'gone')):
                adversary = {'id': 'names-objective', 'name': 'test', 'description': 'test', 'atomic_ordering': [], **objective}
                saved = await RestService().persist_adversary({'access': [BaseWorld.Access.RED]}, adversary)
                assert saved[0]['objective'] == stored
                os.remove('data/adversaries/names-objective.yml')
        finally:
            if os.path.exists('data/adversaries/names-objective.yml'):
                os.remove('data/adversaries/names-objective.yml')

    @pytest.mark.parametrize('change', [{'objective': {'name': 'no id'}}, {'name': ['no text']}, {'phases': {'1': ['step']}}])
    async def test_adversary_that_could_not_be_loaded_again_is_not_saved(self, init_base_world, data_svc, file_svc, change):
        """The last case: a profile has its steps under one name only, the current or the old one."""
        path = 'data/adversaries/not-ruined.yml'
        content = 'id: not-ruined\nname: test\n'
        try:
            with open(path, 'w') as f:
                f.write(content)
            await data_svc.load_yaml_file(Adversary, path, BaseWorld.Access.RED)
            with pytest.raises(ma.ValidationError):
                await RestService().persist_adversary({'access': [BaseWorld.Access.RED]}, {
                    'id': 'not-ruined', 'name': 'new', 'atomic_ordering': [], **change})
            with open(path) as f:
                assert f.read() == content
            assert (await data_svc.locate('adversaries', dict(adversary_id='not-ruined')))[0].name == 'test'
        finally:
            os.remove(path)
            await data_svc.remove('adversaries', dict(adversary_id='not-ruined'))

    def test_delete_adversary(self, event_loop, rest_svc, file_svc):
        internal_rest_svc = rest_svc(event_loop)
        data = """
---
- id: 123
  name: test
  description: test
  atomic_ordering:
        """
        with open('data/adversaries/123.yml', 'w') as f:
            f.write(data)
        response = event_loop.run_until_complete(internal_rest_svc.delete_adversary(
            access=dict(access=(internal_rest_svc.Access.RED, internal_rest_svc.Access.APP)),
            data=dict(adversary_id='123')))
        assert 'Delete action completed' == response
        assert not os.path.exists('data/adversaries/123.yml')

    @pytest.mark.parametrize('adversary_file_exists', [True, False])
    def test_delete_adversary_keeps_other_object_with_same_id(self, event_loop, rest_svc, data_svc, file_svc, adversary_file_exists):
        internal_rest_svc = rest_svc(event_loop)
        object_id = str(uuid.uuid4())
        # core deletes the file of a profile that it has
        event_loop.run_until_complete(data_svc.store(Adversary(adversary_id=object_id, name='test', description='test', atomic_ordering=[])))
        adversary_file = 'data/adversaries/%s.yml' % object_id
        source_file = 'data/sources/%s.yml' % object_id
        try:
            with open(source_file, 'w') as f:
                f.write('id: %s\nname: source with the same id\nfacts: []\n' % object_id)
            if adversary_file_exists:
                with open(adversary_file, 'w') as f:
                    f.write('id: %s\nname: test\ndescription: test\natomic_ordering: []\n' % object_id)
            event_loop.run_until_complete(internal_rest_svc.delete_adversary(data=dict(adversary_id=object_id)))
            assert not os.path.exists(adversary_file)
            assert os.path.exists(source_file)
        finally:
            for path in (adversary_file, source_file):
                if os.path.exists(path):
                    os.remove(path)

    def test_persist_source_does_not_overwrite_other_object_with_same_id(self, event_loop, rest_svc, file_svc):
        internal_rest_svc = rest_svc(event_loop)
        object_id = str(uuid.uuid4())
        adversary_file = 'data/adversaries/%s.yml' % object_id
        source_file = 'data/sources/%s.yml' % object_id
        adversary_yaml = 'id: %s\nname: test\ndescription: test\natomic_ordering: []\n' % object_id
        try:
            with open(adversary_file, 'w') as f:
                f.write(adversary_yaml)
            event_loop.run_until_complete(internal_rest_svc.persist_source(
                {'access': [BaseWorld.Access.RED]}, dict(id=object_id, name='source with the same id', facts=[])))
            with open(adversary_file) as f:
                assert f.read() == adversary_yaml
            assert os.path.exists(source_file)
        finally:
            for path in (adversary_file, source_file):
                if os.path.exists(path):
                    os.remove(path)

    def test_delete_adversary_denies_other_access(self, event_loop, rest_svc, data_svc, file_svc):
        internal_rest_svc = rest_svc(event_loop)
        red_access = dict(access=(internal_rest_svc.Access.RED, internal_rest_svc.Access.APP))
        blue_access = dict(access=(internal_rest_svc.Access.BLUE, internal_rest_svc.Access.APP))

        red_adversary = Adversary(adversary_id='red-adv-only', name='red owned', description='test',
                                  atomic_ordering=[])
        red_adversary.access = internal_rest_svc.Access.RED
        event_loop.run_until_complete(data_svc.store(red_adversary))

        data = """
---
- id: red-adv-only
  name: red owned
  description: test
  atomic_ordering:
        """
        adversary_file = 'data/adversaries/red-adv-only.yml'
        with open(adversary_file, 'w') as f:
            f.write(data)

        # A BLUE caller cannot delete a RED-owned adversary, in memory or on disk
        response = event_loop.run_until_complete(internal_rest_svc.delete_adversary(
            access=blue_access, data=dict(adversary_id='red-adv-only')))
        assert 'Delete action completed' == response
        assert event_loop.run_until_complete(
            data_svc.locate('adversaries', match=dict(adversary_id='red-adv-only'))) != []
        assert os.path.exists(adversary_file)

        # The RED owner can delete it, in memory and on disk
        response = event_loop.run_until_complete(internal_rest_svc.delete_adversary(
            access=red_access, data=dict(adversary_id='red-adv-only')))
        assert 'Delete action completed' == response
        assert event_loop.run_until_complete(
            data_svc.locate('adversaries', match=dict(adversary_id='red-adv-only'))) == []
        assert not os.path.exists(adversary_file)

    def test_delete_agent(self, event_loop, rest_svc, file_svc):
        internal_rest_svc = rest_svc(event_loop)
        response = event_loop.run_until_complete(internal_rest_svc.delete_agent(
            access=dict(access=(internal_rest_svc.Access.RED, internal_rest_svc.Access.APP)),
            data=dict(paw='123')))
        assert 'Delete action completed' == response

    def test_update_agent_data_denies_other_access(self, event_loop, rest_svc, data_svc):
        internal_rest_svc = rest_svc(event_loop)
        red_access = dict(access=(internal_rest_svc.Access.RED, internal_rest_svc.Access.APP))
        blue_access = dict(access=(internal_rest_svc.Access.BLUE, internal_rest_svc.Access.APP))

        # The agent stored in setup_rest_svc_test has paw='123' and defaults to group='red'
        agent = event_loop.run_until_complete(data_svc.locate('agents', match=dict(paw='123')))[0]
        assert agent.sleep_min == 2
        assert agent.sleep_max == 8

        # A BLUE caller cannot modify a RED-owned agent
        response = event_loop.run_until_complete(internal_rest_svc.update_agent_data(
            dict(paw='123', sleep_min=99, sleep_max=99, watchdog=1), blue_access))
        assert response is None
        assert agent.sleep_min == 2
        assert agent.sleep_max == 8
        assert agent.watchdog == 0

        # The RED owner can still modify it
        response = event_loop.run_until_complete(internal_rest_svc.update_agent_data(
            dict(paw='123', sleep_min=99, sleep_max=99, watchdog=1), red_access))
        assert response == agent.display
        assert agent.sleep_min == 99
        assert agent.sleep_max == 99
        assert agent.watchdog == 1

    def test_get_potential_links(self, event_loop, rest_svc, planning_svc, data_svc):
        internal_rest_svc = rest_svc(event_loop)
        internal_rest_svc.add_service('planning_svc', planning_svc)
        internal_rest_svc.add_service('data_svc', data_svc)
        links = event_loop.run_until_complete(internal_rest_svc.get_potential_links('123', '123'))
        assert 1 == len(links['links'])

    def test_apply_potential_link(self, event_loop, rest_svc, planning_svc, data_svc, app_svc):
        internal_rest_svc = rest_svc(event_loop)
        internal_rest_svc.add_service('planning_svc', planning_svc)
        internal_rest_svc.add_service('data_svc', data_svc)
        internal_rest_svc.add_service('app_svc', app_svc)
        event_loop.run_until_complete(internal_rest_svc.get_potential_links('123', '123'))
        operation = event_loop.run_until_complete(data_svc.locate('operations', match=dict(id='123'))).pop()
        link = operation.potential_links[0]
        event_loop.run_until_complete(internal_rest_svc.apply_potential_link(link))
        assert 1 == len(operation.chain)

    def test_set_single_bootstrap_ability(self, event_loop, rest_svc):
        update_data = {
            'sleep_min': 5,
            'sleep_max': 5,
            'watchdog': 0,
            'untrusted': 90,
            'implant_name': 'splunkd',
            'bootstrap_abilities': '123',
            'deadman_abilities': ''
        }
        want = ['123']
        internal_rest_svc = rest_svc(event_loop)
        agent_config = event_loop.run_until_complete(internal_rest_svc.update_agent_data(
            update_data, dict(access=(internal_rest_svc.Access.RED, internal_rest_svc.Access.APP))))
        assert agent_config.get('bootstrap_abilities') == want

    def test_set_multiple_bootstrap_ability(self, event_loop, rest_svc):
        update_data = {
            'sleep_min': 5,
            'sleep_max': 5,
            'watchdog': 0,
            'untrusted': 90,
            'implant_name': 'splunkd',
            'bootstrap_abilities': '123, 456, 789',
            'deadman_abilities': ''
        }
        want = ['123', '456', '789']
        internal_rest_svc = rest_svc(event_loop)
        agent_config = event_loop.run_until_complete(internal_rest_svc.update_agent_data(
            update_data, dict(access=(internal_rest_svc.Access.RED, internal_rest_svc.Access.APP))))
        assert agent_config.get('bootstrap_abilities') == want

    def test_clear_bootstrap_deadman_ability(self, event_loop, rest_svc):
        update_data = {
            'sleep_min': 5,
            'sleep_max': 5,
            'watchdog': 0,
            'untrusted': 90,
            'implant_name': 'splunkd',
            'bootstrap_abilities': '',
            'deadman_abilities': '',
        }
        want = []
        internal_rest_svc = rest_svc(event_loop)
        agent_config = event_loop.run_until_complete(internal_rest_svc.update_agent_data(
            update_data, dict(access=(internal_rest_svc.Access.RED, internal_rest_svc.Access.APP))))
        assert agent_config.get('bootstrap_abilities') == want
        assert agent_config.get('deadman_abilities') == want

    def test_set_single_deadman_ability(self, event_loop, rest_svc):
        update_data = {
            'sleep_min': 5,
            'sleep_max': 5,
            'watchdog': 0,
            'untrusted': 90,
            'implant_name': 'splunkd',
            'bootstrap_abilities': '',
            'deadman_abilities': '123'
        }
        want = ['123']
        internal_rest_svc = rest_svc(event_loop)
        agent_config = event_loop.run_until_complete(internal_rest_svc.update_agent_data(
            update_data, dict(access=(internal_rest_svc.Access.RED, internal_rest_svc.Access.APP))))
        assert agent_config.get('deadman_abilities') == want

    def test_set_multiple_deadman_ability(self, event_loop, rest_svc):
        update_data = {
            'sleep_min': 5,
            'sleep_max': 5,
            'watchdog': 0,
            'untrusted': 90,
            'implant_name': 'splunkd',
            'bootstrap_abilities': '',
            'deadman_abilities': '123, 456, 789'
        }
        want = ['123', '456', '789']
        internal_rest_svc = rest_svc(event_loop)
        agent_config = event_loop.run_until_complete(internal_rest_svc.update_agent_data(
            update_data, dict(access=(internal_rest_svc.Access.RED, internal_rest_svc.Access.APP))))
        assert agent_config.get('deadman_abilities') == want

    @pytest.mark.parametrize('name', ['sleep_min', 'sleep_max', 'watchdog', 'untrusted', 'implant_name'])
    def test_update_agent_data_refuses_a_default_no_agent_could_use(self, event_loop, rest_svc, monkeypatch, name):
        internal_rest_svc = rest_svc(event_loop)
        monkeypatch.setitem(BaseWorld._app_configuration, 'agents', dict(BaseWorld.get_config(name='agents')))
        before = dict(BaseWorld.get_config(name='agents'))
        for value in (['5'], {'5': 5}) + ((-1, 1.5, '-1', 'often', '') if name != 'implant_name' else (5,)):
            update_data = dict(sleep_min=7, sleep_max=8, watchdog=9, untrusted=91, implant_name='other',
                               bootstrap_abilities='', deadman_abilities='')
            with pytest.raises(web.HTTPBadRequest):
                event_loop.run_until_complete(internal_rest_svc.update_agent_data(dict(update_data, **{name: value})))
            assert BaseWorld.get_config(name='agents') == before

    def test_update_agent_data_stores_numbers(self, event_loop, rest_svc, monkeypatch):
        internal_rest_svc = rest_svc(event_loop)
        monkeypatch.setitem(BaseWorld._app_configuration, 'agents', dict(BaseWorld.get_config(name='agents')))
        config = event_loop.run_until_complete(internal_rest_svc.update_agent_data(
            dict(sleep_min='7', sleep_max=8, watchdog='0', untrusted=None, implant_name='', bootstrap_abilities=None,
                 deadman_abilities=None)))
        assert (config['sleep_min'], config['sleep_max'], config['watchdog'], config['untrusted_timer']) == (7, 8, 0, 90)
        assert config['implant_name'] == 'splunkd'

    def test_list_exfil_files_with_operation_id_returns_correct_files(self, event_loop, rest_svc, data_svc):
        """Regression test for #3155: _get_operation_exfil_folders must return paw-only keys so
        list_exfil_files does not filter out every file when an operation_id is supplied.

        The operation stored in setup_rest_svc_test has id='123' and one agent with paw='123'.
        We mock file_svc.list_exfilled_files to return a dict keyed by that paw and verify that
        list_exfil_files does NOT filter it out.
        """
        agent_paw = '123'
        # Fake exfil data keyed by paw (the directory naming convention used at upload time)
        fake_files = {agent_paw: {'subdir': {'exfil.txt': '/tmp/caldera/%s/subdir/exfil.txt' % agent_paw}}}

        mock_file_svc = MagicMock()
        mock_file_svc.list_exfilled_files.return_value = fake_files

        internal_rest_svc = rest_svc(event_loop)
        internal_rest_svc.add_service('file_svc', mock_file_svc)
        internal_rest_svc.add_service('data_svc', data_svc)

        result = event_loop.run_until_complete(internal_rest_svc.list_exfil_files({'operation_id': '123'}))
        # The agent paw '123' should appear as a key — the file must not be filtered out
        assert agent_paw in result, (
            "list_exfil_files filtered out all files; paw key missing from result: %s" % result
        )
        assert 'subdir' in result[agent_paw]
        assert 'exfil.txt' in result[agent_paw]['subdir']

    def test_is_in_exfil_dir_rejects_sibling_directory(self, event_loop, rest_svc, tmp_path):
        """Regression test for #3155: RestApi.download_exfil_file must return HTTPNotFound
        for a path that starts with exfil_dir as a prefix but is actually a sibling directory
        (e.g. caldera2/somefile when exfil_dir is caldera).

        This test exercises the production is_in_exfil_dir nested function inside
        RestApi.download_exfil_file rather than re-implementing the logic locally, so the
        test will fail if that production check is removed or broken.
        """
        BaseWorld.apply_config(name='main', config={
            'app.contact.http': '0.0.0.0',
            'plugins': [],
            'crypt_salt': 'BLAH',
            'api_key': 'ADMIN123',
            'encryption_key': 'ADMIN123',
            'exfil_dir': str(tmp_path / 'caldera'),
        })
        for name in ('caldera', 'caldera2'):
            (tmp_path / name).mkdir()
            (tmp_path / name / 'somefile').write_bytes(b'data')
        (tmp_path / 'calderaevil').write_bytes(b'data')

        # Build a minimal RestApi instance with mocked services
        mock_auth_svc = MagicMock()
        mock_auth_svc.check_permissions = AsyncMock(return_value=None)
        mock_file_svc = MagicMock()
        mock_file_svc.read_file = AsyncMock(return_value=('somefile', b'data'))

        services = {
            'data_svc': MagicMock(),
            'app_svc': MagicMock(),
            'auth_svc': mock_auth_svc,
            'file_svc': mock_file_svc,
            'rest_svc': MagicMock(),
        }
        rest_api = RestApi.__new__(RestApi)
        rest_api.log = MagicMock()
        rest_api.data_svc = services['data_svc']
        rest_api.app_svc = services['app_svc']
        rest_api.auth_svc = mock_auth_svc
        rest_api.file_svc = mock_file_svc
        rest_api.rest_svc = services['rest_svc']

        def make_request(file_path):
            """Return a mock aiohttp Request with the given file path base64-encoded."""
            encoded = base64.b64encode(file_path.encode()).decode()
            req = MagicMock()
            req.query = {'file': encoded}
            # Simulate a real aiohttp Request so check_authorization passes the type check
            from aiohttp.web_request import Request
            req.__class__ = Request
            return req

        # Sibling directory caldera2 must be rejected (HTTPNotFound)
        sibling_request = make_request(str(tmp_path / 'caldera2' / 'somefile'))
        sibling_response = event_loop.run_until_complete(
            rest_api.download_exfil_file(sibling_request)
        )
        assert sibling_response.status == 404, (
            "Sibling directory caldera2 must be rejected with 404, got %s" % sibling_response.status
        )

        # Path calderaevil must also be rejected (starts-with prefix match must require sep)
        prefix_request = make_request(str(tmp_path / 'calderaevil'))
        prefix_response = event_loop.run_until_complete(
            rest_api.download_exfil_file(prefix_request)
        )
        assert prefix_response.status == 404, (
            "Sibling path calderaevil must be rejected with 404, got %s" % prefix_response.status
        )

        # A legitimate path inside exfil_dir must be accepted (file_svc.read_file is called)
        good_request = make_request(str(tmp_path / 'caldera' / 'somefile'))
        event_loop.run_until_complete(rest_api.download_exfil_file(good_request))
        mock_file_svc.read_file.assert_called_once()

    def test_is_in_exfil_dir_fails_closed_when_exfil_dir_empty(self, event_loop, rest_svc):
        """An empty exfil_dir names no directory, so no file is inside it and a download
        is refused with 404.
        """
        BaseWorld.apply_config(name='main', config={
            'app.contact.http': '0.0.0.0',
            'plugins': [],
            'crypt_salt': 'BLAH',
            'api_key': 'ADMIN123',
            'encryption_key': 'ADMIN123',
            'exfil_dir': '',
        })

        mock_auth_svc = MagicMock()
        mock_auth_svc.check_permissions = AsyncMock(return_value=None)
        mock_file_svc = MagicMock()
        mock_file_svc.read_file = AsyncMock(return_value=('outside-exfil-dir.txt', b'file contents'))

        services = {
            'data_svc': MagicMock(),
            'app_svc': MagicMock(),
            'auth_svc': mock_auth_svc,
            'file_svc': mock_file_svc,
            'rest_svc': MagicMock(),
        }
        rest_api = RestApi.__new__(RestApi)
        rest_api.log = MagicMock()
        rest_api.data_svc = services['data_svc']
        rest_api.app_svc = services['app_svc']
        rest_api.auth_svc = mock_auth_svc
        rest_api.file_svc = mock_file_svc
        rest_api.rest_svc = services['rest_svc']

        def make_request(file_path):
            encoded = base64.b64encode(file_path.encode()).decode()
            req = MagicMock()
            req.query = {'file': encoded}
            from aiohttp.web_request import Request
            req.__class__ = Request
            return req

        response = event_loop.run_until_complete(
            rest_api.download_exfil_file(make_request('/var/tmp/outside-exfil-dir.txt'))
        )
        assert response.status == 404, (
            "A path outside the exfil directory is refused with 404 when exfil_dir is empty, "
            "got %s" % response.status
        )
        mock_file_svc.read_file.assert_not_called()
