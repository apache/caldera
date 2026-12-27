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
import json
import os
import sys
from base64 import b64encode
from collections import Counter
from copy import copy
from datetime import datetime, timedelta, timezone
from unittest import mock
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.objects.c_ability import Ability
from app.objects.c_adversary import Adversary
from app.objects.c_obfuscator import Obfuscator
from app.objects.c_operation import Operation
from app.objects.secondclass.c_executor import Executor
from app.objects.secondclass.c_goal import Goal
from app.objects.secondclass.c_link import Link
from app.service.interfaces.i_event_svc import EventServiceInterface
from app.service.interfaces.i_planning_svc import PlanningServiceInterface
from app.utility.base_service import BaseService
from app.objects.c_source import Source
from app.objects.c_planner import Planner
from app.objects.c_objective import Objective
from app.objects.secondclass.c_result import Result
from app.objects.secondclass.c_fact import Fact
from app.objects.secondclass.c_relationship import Relationship
from app.utility.base_object import BaseObject
from app.utility.base_world import BaseWorld

LINK1_DECIDE_TIME = MOCK_LINK_FINISH_TIME = '2021-01-01T08:00:00Z'
LINK1_COLLECT_TIME = '2021-01-01T08:01:00Z'
LINK1_FINISH_TIME = '2021-01-01T08:02:00Z'

LINK2_DECIDE_TIME = OP_START_TIME = '2021-01-01T09:00:00Z'
LINK2_COLLECT_TIME = '2021-01-01T09:01:00Z'
LINK2_FINISH_TIME = '2021-01-01T09:02:00Z'


@pytest.fixture
def operation_agent(agent):
    return agent(sleep_min=30, sleep_max=60, watchdog=0, platform='windows', host='WORKSTATION',
                 username='testagent', architecture='amd64', group='red', location=r'C:\Users\Public\test.exe',
                 pid=1234, ppid=123, executors=['psh'], privilege='User', exe_name='test.exe', contact='unknown',
                 paw='testpaw')


@pytest.fixture
def untrusted_operation_agent(operation_agent):
    agent = operation_agent
    agent.trusted = False
    return agent


@pytest.fixture
def op_agent_creation_time(operation_agent):
    return operation_agent.created.strftime(BaseObject.TIME_FORMAT)


@pytest.fixture
def operation_adversary(adversary):
    return adversary(adversary_id='123', name='test adversary', description='test adversary desc')


@pytest.fixture
def operation_link():
    def _generate_link(command, plaintext_command, paw, ability, executor, pid=0, decide=None, collect=None, finish=None, **kwargs):
        generated_link = Link(command, plaintext_command, paw, ability, executor, **kwargs)
        generated_link.pid = pid
        if decide:
            generated_link.decide = decide
        if collect:
            generated_link.collect = collect
        if finish:
            generated_link.finish = finish
        return generated_link
    return _generate_link


@pytest.fixture
def encoded_command():
    def _encode_command(command_str):
        return b64encode(command_str.encode('utf-8')).decode()
    return _encode_command


@pytest.fixture
def setup_op_config():
    BaseWorld.apply_config(name='main', config={'exfil_dir': '/tmp/caldera',
                                                'reports_dir': '/tmp'})


@pytest.fixture
def op_for_event_logs(operation_agent, operation_adversary, executor, ability, operation_link, encoded_command,
                      parse_datestring):
    op = Operation(name='test', agents=[operation_agent], adversary=operation_adversary)
    op.set_start_details()
    command_1 = 'whoami'
    command_2 = 'hostname'
    executor_1 = executor(name='psh', platform='windows', command=command_1)
    executor_2 = executor(name='psh', platform='windows', command=command_2)
    ability_1 = ability(ability_id='123', tactic='test tactic', technique_id='T0000', technique_name='test technique',
                        name='test ability', description='test ability desc', executors=[executor_1])
    ability_2 = ability(ability_id='456', tactic='test tactic', technique_id='T0000', technique_name='test technique',
                        name='test ability 2', description='test ability 2 desc', executors=[executor_2])
    link_1 = operation_link(id='link-1', ability=ability_1, paw=operation_agent.paw, executor=executor_1,
                            command=encoded_command(command_1), plaintext_command=encoded_command(command_1), status=0, host=operation_agent.host, pid=789,
                            decide=parse_datestring(LINK1_DECIDE_TIME),
                            collect=parse_datestring(LINK1_COLLECT_TIME),
                            finish=LINK1_FINISH_TIME)
    link_2 = operation_link(id='link-2', ability=ability_2, paw=operation_agent.paw, executor=executor_2,
                            command=encoded_command(command_2), plaintext_command=encoded_command(command_2), status=0, host=operation_agent.host, pid=7890,
                            decide=parse_datestring(LINK2_DECIDE_TIME),
                            collect=parse_datestring(LINK2_COLLECT_TIME),
                            finish=LINK2_FINISH_TIME)
    discarded_link = operation_link(ability=ability_2, paw=operation_agent.paw, executor=executor_2,
                                    command=encoded_command(command_2), plaintext_command=encoded_command(command_2), status=-2, host=operation_agent.host, pid=7891,
                                    decide=parse_datestring('2021-01-01T10:00:00Z'))
    op.chain = [link_1, link_2, discarded_link]
    return op


@pytest.fixture
def event_log_op_start_time(op_for_event_logs):
    return op_for_event_logs.start.strftime(BaseObject.TIME_FORMAT)


@pytest.fixture
def fake_event_svc(event_loop):
    class FakeEventService(BaseService, EventServiceInterface):
        def __init__(self):
            self.fired = {}

        def reset(self):
            self.fired = {}

        async def observe_event(self, callback, exchange=None, queue=None):
            pass

        async def fire_event(self, exchange=None, queue=None, timestamp=True, **callback_kwargs):
            self.fired[exchange, queue] = callback_kwargs

    service = FakeEventService()
    service.add_service('event_svc', service)

    yield service

    BaseService.remove_service('event_svc')


@pytest.fixture
def fake_planning_svc(event_loop, make_test_link, test_agent):
    class FakePlanningService(BaseService, PlanningServiceInterface):
        def __init__(self):
            self.fired = {}

        async def get_cleanup_links(self, operation, agent):
            cleanup_link = make_test_link(135, link_paw=test_agent.paw, link_cleanup=1, link_status=0)
            return [cleanup_link]

        def get_links(self, operation, buckets, agent, trim):
            pass

        def generate_and_trim_links(self, agent, operation, abilities, trim):
            pass

        async def call_ability_plugin_hooks(self, ability, executor):
            return ''

        def explain_incapable(self, agent, ability):
            pass

        async def fill_in_facts(self, command, facts, executor):
            return command

        def sort_links(self, links):
            pass

    service = FakePlanningService()
    service.add_service('planning_svc', service)

    yield service

    BaseService.remove_service('planning_svc')


@pytest.fixture
def test_ability(ability, executor):
    return ability(ability_id='123', executors=[executor(name='psh', platform='windows')])


@pytest.fixture
def make_test_link(test_ability):
    def _make_link(link_id, link_paw='123456', link_status=-3, link_cleanup=0):
        return Link(command='', paw=link_paw, ability=test_ability, id=link_id, executor=next(test_ability.executors),
                    status=link_status, cleanup=link_cleanup)
    return _make_link


@pytest.fixture
def make_test_result():
    def _make_result(link_id):
        result = dict(
            id=link_id,
            output=str(base64.b64encode('10.10.10.10'.encode('utf-8')).decode('utf-8')),
            pid=0,
            status=0
        )
        return Result(**result)
    return _make_result


@pytest.fixture
def op_with_learning_parser(ability, adversary):
    op = Operation(id='12345', name='testA', agents=[], adversary=adversary, use_learning_parsers=True)
    return op


@pytest.fixture
def op_without_learning_parser(ability, adversary):
    op = Operation(id='54321', name='testB', agents=[], adversary=adversary, use_learning_parsers=False)
    return op


@pytest.fixture
def custom_agent(test_agent, test_executor):
    def _make_agent(platform='windows', trusted=True, executor_name='psh'):
        test_executor.name = executor_name
        test_agent.platform = platform
        test_agent.executors = [test_executor.name]
        test_agent.trusted = trusted
        return test_agent
    return _make_agent


@pytest.fixture
def op_with_learning_and_seeded(ability, adversary, operation_agent, parse_datestring):
    sc = Source(id='3124', name='test', facts=[Fact(trait='domain.user.name', value='bob', source='3124'),
                                               Fact(trait='domain.user.name', value='jane', score=0, source='3124')])
    op = Operation(id='6789', name='testC', agents=[], adversary=adversary, source=sc, use_learning_parsers=True)
    # patch operation to make it 'realistic'
    op.start = parse_datestring(OP_START_TIME)
    op.adversary = op.adversary()
    op.planner = Planner(planner_id='12345', name='test_planner',
                                                  module='not.an.actual.planner', params=None)
    op.objective = Objective(id='6428', name='not_an_objective')
    t_operation_agent = operation_agent
    t_operation_agent.paw = '123456'
    op.agents = [t_operation_agent]
    return op


class TestOperation:
    def test_ran_ability_id(self, ability, adversary):
        op = Operation(name='test', agents=[], adversary=adversary)
        mock_link = MagicMock(spec=Link, ability=ability(ability_id='123'), finish=MOCK_LINK_FINISH_TIME)
        op.chain = [mock_link]
        assert op.ran_ability_id('123')

    def test_event_logs(self, event_loop, op_for_event_logs, operation_agent, file_svc, data_svc, event_log_op_start_time,
                        op_agent_creation_time, fire_event_mock):
        event_loop.run_until_complete(data_svc.remove('agents', match=dict(unique=operation_agent.unique)))
        event_loop.run_until_complete(data_svc.store(operation_agent))
        want_agent_metadata = dict(
            paw='testpaw',
            group='red',
            architecture='amd64',
            username='testagent',
            location=r'C:\Users\Public\test.exe',
            pid=1234,
            ppid=123,
            privilege='User',
            host='WORKSTATION',
            contact='unknown',
            created=op_agent_creation_time,
        )
        want_operation_metadata = dict(
            operation_name='test',
            operation_start=event_log_op_start_time,
            operation_adversary='test adversary',
        )
        want_attack_metadata = dict(
            tactic='test tactic',
            technique_name='test technique',
            technique_id='T0000',
        )
        want_outcome = dict(step_id=None, exit_code=None, fail_reason=None, cleans=[], decision=None, detection=None)
        want = [
            dict(
                **want_outcome,
                link_id='link-1',
                command='whoami',
                plaintext_command='whoami',
                delegated_timestamp=LINK1_DECIDE_TIME,
                collected_timestamp=LINK1_COLLECT_TIME,
                finished_timestamp=LINK1_FINISH_TIME,
                status=0,
                platform='windows',
                executor='psh',
                pid=789,
                agent_metadata=want_agent_metadata,
                ability_metadata=dict(
                  ability_id='123',
                  ability_name='test ability',
                  ability_description='test ability desc',
                ),
                operation_metadata=want_operation_metadata,
                attack_metadata=want_attack_metadata,
            ),
            dict(
                **want_outcome,
                link_id='link-2',
                command='hostname',
                plaintext_command='hostname',
                delegated_timestamp=LINK2_DECIDE_TIME,
                collected_timestamp=LINK2_COLLECT_TIME,
                finished_timestamp=LINK2_FINISH_TIME,
                status=0,
                platform='windows',
                executor='psh',
                pid=7890,
                agent_metadata=want_agent_metadata,
                ability_metadata=dict(
                    ability_id='456',
                    ability_name='test ability 2',
                    ability_description='test ability 2 desc',
                ),
                operation_metadata=want_operation_metadata,
                attack_metadata=want_attack_metadata,
            ),
        ]
        event_logs = event_loop.run_until_complete(op_for_event_logs.event_logs(file_svc, data_svc))
        assert event_logs == want

    @pytest.mark.usefixtures(
        "setup_op_config"
    )
    def test_writing_event_logs_to_disk(self, event_loop, op_for_event_logs, operation_agent, file_svc, data_svc,
                                        event_log_op_start_time, op_agent_creation_time, fire_event_mock):
        event_loop.run_until_complete(data_svc.remove('agents', match=dict(unique=operation_agent.unique)))
        event_loop.run_until_complete(data_svc.store(operation_agent))

        want_agent_metadata = dict(
            paw='testpaw',
            group='red',
            architecture='amd64',
            username='testagent',
            location=r'C:\Users\Public\test.exe',
            pid=1234,
            ppid=123,
            privilege='User',
            host='WORKSTATION',
            contact='unknown',
            created=op_agent_creation_time,
        )
        want_operation_metadata = dict(
            operation_name='test',
            operation_start=event_log_op_start_time,
            operation_adversary='test adversary',
        )
        want_attack_metadata = dict(
            tactic='test tactic',
            technique_name='test technique',
            technique_id='T0000',
        )
        want_outcome = dict(step_id=None, exit_code=None, fail_reason=None, cleans=[], decision=None, detection=None)
        want = [
            dict(
                **want_outcome,
                link_id='link-1',
                command='whoami',
                plaintext_command='whoami',
                delegated_timestamp=LINK1_DECIDE_TIME,
                collected_timestamp=LINK1_COLLECT_TIME,
                finished_timestamp=LINK1_FINISH_TIME,
                status=0,
                platform='windows',
                executor='psh',
                pid=789,
                agent_metadata=want_agent_metadata,
                ability_metadata=dict(
                    ability_id='123',
                    ability_name='test ability',
                    ability_description='test ability desc',
                ),
                operation_metadata=want_operation_metadata,
                attack_metadata=want_attack_metadata,
            ),
            dict(
                **want_outcome,
                link_id='link-2',
                command='hostname',
                plaintext_command='hostname',
                delegated_timestamp=LINK2_DECIDE_TIME,
                collected_timestamp=LINK2_COLLECT_TIME,
                finished_timestamp=LINK2_FINISH_TIME,
                status=0,
                platform='windows',
                executor='psh',
                pid=7890,
                agent_metadata=want_agent_metadata,
                ability_metadata=dict(
                    ability_id='456',
                    ability_name='test ability 2',
                    ability_description='test ability 2 desc',
                ),
                operation_metadata=want_operation_metadata,
                attack_metadata=want_attack_metadata,
            ),
        ]
        event_loop.run_until_complete(op_for_event_logs.write_event_logs_to_disk(file_svc, data_svc))
        target_path = f'/tmp/event_logs/operation_{op_for_event_logs.id}.json'
        assert os.path.isfile(target_path)
        try:
            with open(target_path, 'rb') as log_file:
                recorded_log = json.load(log_file)
            assert recorded_log == want
        finally:
            os.remove(target_path)

    @mock.patch.object(Operation, '_emit_state_change_event')
    def test_no_state_change_event_on_instantiation(self, mock_emit_state_change_method, fake_event_svc, adversary):
        Operation(name='test', agents=[], adversary=adversary)
        mock_emit_state_change_method.assert_not_called()

    @mock.patch.object(Operation, '_emit_state_change_event')
    def test_no_state_change_event_fired_when_setting_same_state(self, mock_emit_state_change_method, fake_event_svc,
                                                                 adversary):
        initial_state = 'running'
        op = Operation(name='test', agents=[], adversary=adversary, state=initial_state)
        op.state = initial_state
        mock_emit_state_change_method.assert_not_called()

    @mock.patch.object(Operation, '_emit_state_change_event')
    def test_state_change_event_fired_on_state_change(self, mock_emit_state_change_method, fake_event_svc, adversary):
        op = Operation(name='test', agents=[], adversary=adversary, state='running')
        op.state = 'finished'
        mock_emit_state_change_method.assert_called_with(from_state='running', to_state='finished')

    def test_emit_state_change_event(self, event_loop, fake_event_svc, adversary):
        op = Operation(name='test', agents=[], adversary=adversary, state='running')
        fake_event_svc.reset()

        event_loop.run_until_complete(
            op._emit_state_change_event(
                from_state='running',
                to_state='finished'
            )
        )

        expected_key = (Operation.EVENT_EXCHANGE, Operation.EVENT_QUEUE_STATE_CHANGED)
        assert expected_key in fake_event_svc.fired

        event_kwargs = fake_event_svc.fired[expected_key]
        assert event_kwargs['op'] == op.id
        assert event_kwargs['from_state'] == 'running'
        assert event_kwargs['to_state'] == 'finished'

    def test_with_learning_parser(self, event_loop, app_svc, file_svc, contact_svc, data_svc, learning_svc, event_svc, op_with_learning_parser,
                                  make_test_link, make_test_result, knowledge_svc, fire_event_mock):
        test_link = make_test_link(1234)
        op_with_learning_parser.add_link(test_link)
        test_result = make_test_result(test_link.id)
        event_loop.run_until_complete(data_svc.store(op_with_learning_parser))
        event_loop.run_until_complete(contact_svc._save(test_result))
        assert len(test_link.facts) == 1
        fact = test_link.facts[0]
        assert fact.trait == 'host.ip.address'
        assert fact.value == '10.10.10.10'
        knowledge_data = event_loop.run_until_complete(op_with_learning_parser.all_facts())
        assert len(knowledge_data) == 1
        assert knowledge_data[0].trait == 'host.ip.address'
        assert knowledge_data[0].value == '10.10.10.10'

    def test_without_learning_parser(self, event_loop, app_svc, contact_svc, data_svc, learning_svc, event_svc,
                                     op_without_learning_parser, make_test_link, make_test_result):
        test_link = make_test_link(5678)
        op_without_learning_parser.add_link(test_link)
        test_result = make_test_result(test_link.id)
        event_loop.run_until_complete(data_svc.store(op_without_learning_parser))
        event_loop.run_until_complete(contact_svc._save(test_result))
        assert len(test_link.facts) == 0

    def test_facts(self, event_loop, app_svc, contact_svc, file_svc, data_svc, learning_svc, fire_event_mock,
                   op_with_learning_and_seeded, make_test_link, make_test_result, knowledge_svc):
        event_loop.run_until_complete(data_svc.store(op_with_learning_and_seeded.source))
        test_link = make_test_link(9876)
        op_with_learning_and_seeded.add_link(test_link)

        test_result = make_test_result(test_link.id)
        event_loop.run_until_complete(data_svc.store(op_with_learning_and_seeded))
        event_loop.run_until_complete(op_with_learning_and_seeded._init_source())  # need to call this manually (no 'run')
        event_loop.run_until_complete(contact_svc._save(test_result))
        assert len(test_link.facts) == 1
        fact = test_link.facts[0]
        assert fact.trait == 'host.ip.address'
        assert fact.value == '10.10.10.10'

        knowledge_data = event_loop.run_until_complete(op_with_learning_and_seeded.all_facts())
        assert len(knowledge_data) == 2
        origin_set = [x.source for x in knowledge_data]
        assert op_with_learning_and_seeded.id in origin_set
        assert op_with_learning_and_seeded.source.id in origin_set

        report = event_loop.run_until_complete(op_with_learning_and_seeded.report(file_svc, data_svc))
        assert len(report['facts']) == 2

    async def test_wait_for_links_completion_ignorable_link(self, make_test_link, operation_agent):
        test_agent = operation_agent
        test_link = make_test_link(9876, test_agent.paw, Link().states['DISCARD'])
        op = Operation(name='test', agents=[test_agent], state='running')
        op.add_link(test_link)
        assert not op.ignored_links
        assert test_link in op.chain
        await op.wait_for_links_completion([test_link.id])
        assert test_link.id in op.ignored_links
        assert len(op.ignored_links) == 1
        assert test_link in op.chain

    async def test_links_that_were_not_added_take_a_moment(self, operation_agent):
        """A planner that asks for them again and again does not keep the server busy."""
        op = Operation(name='test', agents=[operation_agent], state='running')
        with mock.patch('app.objects.c_operation.asyncio.sleep', AsyncMock()) as sleeps:
            await op.wait_for_links_completion([None, None])
        assert sleeps.await_count == 1

    async def test_wait_for_links_completion_non_ignorable_link(self, make_test_link, untrusted_operation_agent, mocker,
                                                                async_return):
        test_agent = untrusted_operation_agent
        test_link = make_test_link(9876, test_agent.paw)
        op = Operation(name='test', agents=[test_agent], state='running')
        op.add_link(test_link)
        assert not op.ignored_links
        assert test_link in op.chain
        with mocker.patch('asyncio.sleep') as mock_sleep:
            mock_sleep.return_value = async_return(None)
            await op.wait_for_links_completion([test_link.id])
        assert not op.ignored_links
        assert test_link in op.chain

    @pytest.mark.parametrize('status, want_status, want_reason', [
        (-3, -4, 'agent_lost'),
        (0, 0, None),
    ])
    async def test_wait_for_completion_records_a_lost_agent(self, make_test_link, untrusted_operation_agent,
                                                            fire_event_mock, status, want_status, want_reason):
        # A link with status 0 already has its result, only the parser is still at work.
        test_link = make_test_link(9876, untrusted_operation_agent.paw, link_status=status)
        op = Operation(name='test', agents=[untrusted_operation_agent], state='running')
        op.add_link(test_link)
        await op.wait_for_completion()
        assert (test_link.status, test_link.fail_reason) == (want_status, want_reason)

    @pytest.mark.parametrize('wait', [
        lambda op: op.wait_for_completion(),
        lambda op: op.wait_for_links_completion([link.id for link in op.chain]),
    ])
    async def test_agent_lost_while_waiting_is_recorded(self, make_test_link, operation_agent, wait):
        test_link = make_test_link(9876, operation_agent.paw)
        test_link.cleanup = 1  # the only kind that wait_for_completion() waits for
        op = Operation(name='test', agents=[operation_agent], state='running')
        op.add_link(test_link)

        async def lose_the_agent(_seconds):
            operation_agent.trusted = False

        with mock.patch('app.objects.c_operation.asyncio.sleep', new=lose_the_agent):
            await wait(op)
        assert test_link.fail_reason == 'agent_lost'

    async def test_report_and_event_log_carry_the_outcome(self, op_for_event_logs, file_svc, data_svc, fire_event_mock):
        op = op_for_event_logs
        op.planner = Planner(planner_id='12345', name='test_planner', module='not.an.actual.planner', params=None)
        op.objective = Objective(id='6428', name='not_an_objective')
        first, _, discarded = op.chain
        first.step_id = 'step-1'
        first.set_result(1, '2')
        first.add_detection(dict(state='detected', note='an alert', evidence=['ALERT-1']), ('dana', 'account'))
        discarded.status = -1
        discarded.change_status(-2, ('red', 'api_key'))

        steps = (await op.report(file_svc, data_svc))['steps'][first.paw]['steps']
        logs = await op.event_logs(file_svc, data_svc)
        json.dumps([steps, logs])
        for entry in (steps[0], logs[0]):
            assert (entry['link_id'], entry['step_id']) == (first.id, 'step-1')
            assert (entry['exit_code'], entry['fail_reason']) == ('2', 'exit_code')
            assert entry['detection']['state'] == 'detected'
            assert entry['detection']['set_by'] == 'dana'
        assert steps[2]['decision']['state'] == 'discarded'
        assert steps[2]['decision']['set_by_type'] == 'api_key'

    def test_update_untrusted_agents_with_trusted(self, operation_agent, ability, adversary):
        operation_agent.trusted = True
        op = Operation(name='test', agents=[operation_agent], adversary=adversary)
        op.update_untrusted_agents(operation_agent)
        assert not op.untrusted_agents

    def test_update_untrusted_agents_with_untrusted(self, operation_agent, ability, adversary):
        operation_agent.trusted = False
        op = Operation(name='test', agents=[operation_agent], adversary=adversary)
        op.update_untrusted_agents(operation_agent)
        assert operation_agent.paw in op.untrusted_agents

    def test_update_untrusted_agents_with_trusted_no_operation_agents(self, operation_agent, ability, adversary):
        operation_agent.trusted = True
        op = Operation(name='test', agents=[], adversary=adversary)
        op.update_untrusted_agents(operation_agent)
        assert not op.untrusted_agents

    def test_update_untrusted_agents_with_untrusted_no_operation_agents(self, operation_agent, ability, adversary):
        operation_agent.trusted = False
        op = Operation(name='test', agents=[], adversary=adversary)
        op.update_untrusted_agents(operation_agent)
        assert not op.untrusted_agents

    def test_check_reason_skipped_unknown_platform(self, test_agent, test_ability):
        test_agent.platform = 'unknown'
        op = Operation(name='test', agents=[test_agent], state='running')
        reason = op._check_reason_skipped(agent=test_agent, ability=test_ability, op_facts=[], state=op.state,
                                          agent_executors=test_agent.executors, agent_ran={})
        assert reason['reason'] == 'Platform not available'
        assert reason['reason_id'] == Operation.Reason.PLATFORM.value
        assert reason['ability_id'] == test_ability.ability_id
        assert reason['ability_name'] == test_ability.name

    async def test_check_reason_skipped_valid_executor(self, test_agent, test_ability):
        test_agent.platform = 'darwin'
        op = Operation(name='test', agents=[test_agent], state='running')
        reason = op._check_reason_skipped(agent=test_agent, ability=test_ability, op_facts=[], state=op.state,
                                          agent_executors=[], agent_ran={})
        assert reason['reason'] == 'Mismatched ability platform and executor'
        assert reason['reason_id'] == Operation.Reason.EXECUTOR.value
        assert reason['ability_id'] == test_ability.ability_id
        assert reason['ability_name'] == test_ability.name

    async def test_check_reason_skipped_privilege(self, custom_agent, test_ability, mocker, test_executor):
        test_executor.name = 'psh'
        agent = custom_agent()
        test_ability.privilege = 'Elevated'
        op = Operation(name='test', agents=[agent], state='running')
        reason = op._check_reason_skipped(agent=agent, ability=test_ability, op_facts=[], state=op.state,
                                          agent_executors=agent.executors, agent_ran={})
        assert reason['reason'] == 'Ability privilege not fulfilled'
        assert reason['reason_id'] == Operation.Reason.PRIVILEGE.value
        assert reason['ability_id'] == test_ability.ability_id
        assert reason['ability_name'] == test_ability.name

    async def test_check_reason_skipped_fact_dependency(self, custom_agent, test_ability, mocker, test_executor, fact):
        test_executor.name = 'psh'
        agent = custom_agent()
        op = Operation(name='test', agents=[agent], state='running')
        with mocker.patch('app.objects.c_ability.Ability.find_executors') as mock_find_executors:
            mock_find_executors.return_value = [test_executor]
            with mocker.patch('re.findall') as mock_findall:
                mock_findall.return_value = [fact('test.fact.attribute')]
                reason = op._check_reason_skipped(agent=agent, ability=test_ability, op_facts=[], state=op.state,
                                                  agent_executors=agent.executors, agent_ran={})
        assert reason['reason'] == 'Fact dependency not fulfilled'
        assert reason['reason_id'] == Operation.Reason.FACT_DEPENDENCY.value
        assert reason['ability_id'] == test_ability.ability_id
        assert reason['ability_name'] == test_ability.name

    async def test_check_reason_skipped_link_ignored(self, custom_agent, test_ability, mocker, active_link):
        agent = custom_agent()
        op = Operation(name='test', agents=[agent], state='running')
        test_link = Link.load(active_link)
        op.chain = [test_link]
        op.ignored_links = [test_link.id]
        reason = op._check_reason_skipped(agent=agent, ability=test_ability, op_facts=[], state=op.state,
                                          agent_executors=agent.executors, agent_ran={})
        assert reason['reason'] == 'Link ignored - highly visible or discarded link'
        assert reason['reason_id'] == Operation.Reason.LINK_IGNORED.value
        assert reason['ability_id'] == test_ability.ability_id
        assert reason['ability_name'] == test_ability.name

    async def test_check_reason_skipped_untrusted(self, custom_agent, test_ability, mocker):
        agent = custom_agent(trusted=False)
        op = Operation(name='test', agents=[agent], state='running')
        reason = op._check_reason_skipped(agent=agent, ability=test_ability, op_facts=[], state=op.state,
                                          agent_executors=agent.executors, agent_ran={})
        assert reason['reason'] == 'Agent not trusted'
        assert reason['reason_id'] == Operation.Reason.UNTRUSTED.value
        assert reason['ability_id'] == test_ability.ability_id
        assert reason['ability_name'] == test_ability.name

    async def test_check_reason_skipped_op_running(self, custom_agent, test_ability, mocker):
        agent = custom_agent()
        op = Operation(name='test', agents=[agent], state='running')
        reason = op._check_reason_skipped(agent=agent, ability=test_ability, op_facts=[], state=op.state,
                                          agent_executors=agent.executors, agent_ran={})
        assert reason['reason'] == 'Operation not completed'
        assert reason['reason_id'] == Operation.Reason.OP_RUNNING.value
        assert reason['ability_id'] == test_ability.ability_id
        assert reason['ability_name'] == test_ability.name

    async def test_check_reason_skipped_other(self, custom_agent, test_ability, mocker):
        agent = custom_agent()
        op = Operation(name='test', agents=[agent], state='finished')
        reason = op._check_reason_skipped(agent=agent, ability=test_ability, op_facts=[], state=op.state,
                                          agent_executors=agent.executors, agent_ran={})
        assert reason['reason'] == 'Other'
        assert reason['reason_id'] == Operation.Reason.OTHER.value
        assert reason['ability_id'] == test_ability.ability_id
        assert reason['ability_name'] == test_ability.name

    async def test_add_ignored_link(self, make_test_link, operation_agent):
        test_agent = operation_agent
        test_link = make_test_link(9876, test_agent.paw, Link().states['DISCARD'])
        op = Operation(name='test', agents=[test_agent], state='running')
        op.add_ignored_link(test_link.id)
        assert op.ignored_links
        assert test_link.id in op.ignored_links
        assert len(op.ignored_links) == 1

    async def test_report_includes_steps_for_agents_not_in_host_group(
            self, operation_agent, operation_adversary, executor, ability, operation_link,
            encoded_command, parse_datestring, file_svc, data_svc, knowledge_svc, fire_event_mock):
        """Regression test for issue #3048: a link whose paw is absent from operation.agents
        must not cause report() to silently return None (i.e. download as 'Null')."""
        from app.objects.c_planner import Planner
        from app.objects.c_objective import Objective

        op = Operation(name='report-test', agents=[operation_agent], adversary=operation_adversary)
        op.set_start_details()
        op.planner = Planner(planner_id='testplanner', name='test_planner', module='test', params=None)
        op.objective = Objective(id='obj1', name='test objective')

        exe = executor(name='psh', platform='windows', command='whoami')
        ab = ability(ability_id='rep123', tactic='test tactic', technique_id='T0000',
                     technique_name='test technique', name='test ability',
                     description='test desc', executors=[exe])

        known_link = operation_link(
            command=encoded_command('whoami'),
            plaintext_command=encoded_command('whoami'),
            paw=operation_agent.paw,
            ability=ab, executor=exe, status=0, host=operation_agent.host, pid=1,
            decide=parse_datestring(LINK1_DECIDE_TIME),
        )
        orphan_paw = 'orphan-paw-not-in-agents'
        orphan_link = operation_link(
            command=encoded_command('id'),
            plaintext_command=encoded_command('id'),
            paw=orphan_paw,
            ability=ab, executor=exe, status=0, host='orphan-host', pid=2,
            decide=parse_datestring(LINK2_DECIDE_TIME),
        )
        op.chain = [known_link, orphan_link]

        report = await op.report(file_svc, data_svc, output=False)
        assert report is not None, 'report() must not return None when a link paw is absent from agents'
        assert 'steps' in report
        assert orphan_paw in report['steps'], 'orphan paw steps must appear in report'
        assert operation_agent.paw in report['steps'], 'known agent paw steps must appear in report'

    async def test_operation_cleanup_status(self, fake_planning_svc, operation_agent):
        services = {'planning_svc': fake_planning_svc}
        op = Operation(name='test with cleanup', agents=[operation_agent], state='running')
        assert op.state == 'running'
        assert await op.is_closeable()
        await op._cleanup_operation(services)
        assert op.state == 'cleanup'

    @pytest.mark.parametrize('state, state_after, autonomous', [
        ('running', 'paused', True), ('run_one_link', 'paused', True), ('paused', 'paused', True), ('cleanup', 'cleanup', False),
        ('finished', 'finished', False), ('out_of_time', 'out_of_time', False)])
    async def test_a_held_operation_gives_no_command(self, fire_event_mock, make_test_link, state, state_after, autonomous):
        """Commands that an agent has not fetched yet ask for approval, the others stay as they are. An operation that has only its
        cleanup left keeps none but the cleanup commands."""
        op = Operation(name='test', state=state)
        op.chain = [make_test_link(number) for number in range(3)] + [make_test_link(3, link_status=-2), make_test_link(4, link_status=-1)]
        op.chain += [make_test_link(number, link_cleanup=1) for number in (5, 6)]
        op.chain[0].collect = op.chain[1].collect = op.chain[5].collect = datetime.now(timezone.utc)
        op.chain[1].finish = '2026-01-01T00:00:00Z'
        discarded = await op.hold()
        assert (op.state, op.autonomous) == (state_after, autonomous)
        assert [link.status for link in op.chain] == [-3, -3, *([-1, -2, -1] if autonomous else [-2] * 3), -3, -1]
        assert op.ignored_links == (set() if autonomous else {op.chain[2].id, op.chain[4].id})
        assert discarded == len(op.ignored_links)

    @pytest.mark.parametrize('state', ['running', 'cleanup'])
    @pytest.mark.parametrize('deleted', [False, True])
    @pytest.mark.parametrize('collected, status, trusted, done, waits', [
        (True, -3, True, None, 26),       # the agent calls without a result: 60 seconds for the command and as many for the result
        (True, -3, True, 3, 3),           # the result comes
        (False, -3, True, 100, 100),      # the agent fetches it late
        (False, -1, True, 100, 100),      # a user has to approve it
        (True, -3, False, None, 0),       # nobody waits for an agent that is not trusted
        (False, -2, True, None, 0)])      # a user has discarded it
    async def test_an_operation_waits_for_the_commands_of_before_the_restart(self, fire_event_mock, data_svc, operation_agent, make_test_link, state,
                                                                             collected, status, trusted, done, waits, deleted):
        """If it has ended, it does not wait for an agent that a user has deleted."""
        async def sleep(_seconds):
            if not deleted:
                operation_agent.last_seen = datetime.now(timezone.utc) + timedelta(seconds=1)
            if sleeps.await_count == done:
                link.finish = 'now'

        operation_agent.trusted = trusted
        data_svc.ram['agents'] = [operation_agent]
        if deleted:
            await data_svc.remove('agents', dict(paw=operation_agent.paw))
            waits = 0 if state == 'cleanup' else 25 if waits == 26 else waits  # it is not awaited that this agent calls
        link = make_test_link(1, link_paw=operation_agent.paw, link_status=status)
        link.collect = datetime.now(timezone.utc) if collected else None
        op = Operation(name='test', agents=[operation_agent], state=state)
        op.chain = [link]
        with mock.patch('app.objects.c_operation.asyncio.sleep', AsyncMock(side_effect=sleep)) as sleeps:
            await op._wait_for_open_links()
        assert sleeps.await_count == waits
        assert (link.status, link.fail_reason) == ((link.states['TIMEOUT'], 'timeout') if done is None and waits else (status, None))
        assert bool(link.finish) == bool(waits)

    @pytest.mark.parametrize('status, ends', [
        (-3, 'lost trust'),   # the agent does not call any more
        (0, 'timed out')])    # the server stopped while it read the output
    async def test_an_operation_does_not_wait_for_ever_after_the_restart(self, fire_event_mock, data_svc, operation_agent, make_test_link, status, ends):
        async def sleep(_seconds):
            operation_agent.trusted = sleeps.await_count < 100

        operation_agent.trusted = True
        data_svc.ram['agents'] = [operation_agent]
        link = make_test_link(1, link_paw=operation_agent.paw, link_status=status)
        link.collect, link.exit_code = datetime.now(timezone.utc), None if status < 0 else '3'
        op = Operation(name='test', agents=[operation_agent])
        op.chain = [link]
        with mock.patch('app.objects.c_operation.asyncio.sleep', AsyncMock(side_effect=sleep)) as sleeps:
            await op._wait_for_open_links()
        assert (sleeps.await_count, bool(link.finish), link.fail_reason, link.exit_code) == {
            'lost trust': (100, False, None, None), 'timed out': (25, True, 'timeout', '3')}[ends]  # what the agent has said stays

    async def test_a_paused_operation_waits_for_the_user_after_a_restart(self, fire_event_mock, make_test_link):
        """It has no command left, so it would start its cleanup."""
        async def sleep(_seconds):
            if sleeps.await_count == 3:
                op.state = 'running'

        link = make_test_link(1)
        link.collect, link.finish = datetime.now(timezone.utc), 'now'
        op = Operation(name='test', state='paused')
        op.chain = [link]
        with mock.patch('app.objects.c_operation.asyncio.sleep', AsyncMock(side_effect=sleep)) as sleeps:
            await op._wait_for_open_links()
        assert sleeps.await_count == 3

    # -- Tests for issue #2988: fact source relationships should be resolved against source facts --

    def test_resolve_fact_with_value_unchanged(self, adversary):
        """A fact that already has a value should be returned as-is."""
        full_fact = Fact(trait='domain.user.name', value='alice')
        fact_list = [full_fact, Fact(trait='domain.user.name', value='bob')]
        op = Operation(name='test', agents=[], adversary=adversary)
        result = op._resolve_fact(full_fact, fact_list)
        assert result is full_fact
        assert result.value == 'alice'

    def test_resolve_fact_trait_only_resolves_to_matching_fact(self, adversary):
        """A trait-only fact (value=None) should be resolved to the first matching fact in the list."""
        stub = Fact(trait='domain.user.name', value=None)
        matched = Fact(trait='domain.user.name', value='alice')
        fact_list = [matched, Fact(trait='domain.user.password', value='secret')]
        op = Operation(name='test', agents=[], adversary=adversary)
        result = op._resolve_fact(stub, fact_list)
        assert result is matched
        assert result.value == 'alice'

    def test_resolve_fact_no_match_returns_original(self, adversary):
        """If no matching trait is found, the original stub is returned unchanged."""
        stub = Fact(trait='nonexistent.trait', value=None)
        fact_list = [Fact(trait='domain.user.name', value='alice')]
        op = Operation(name='test', agents=[], adversary=adversary)
        result = op._resolve_fact(stub, fact_list)
        assert result is stub

    async def test_init_source_seeds_relationship_with_resolved_facts(self, data_svc, knowledge_svc, fire_event_mock, adversary):
        """Relationships in a fact source that use trait-only fact references should be seeded
        with the resolved (non-null) fact values from the source's fact list. Regression test
        for issue #2988."""
        source_fact_name = Fact(trait='domain.user.name', value='admin')
        source_fact_pass = Fact(trait='domain.user.password', value='s3cr3t')
        # Relationship stubs only carry trait (value=None), as stored when created via the UI
        rel_source_stub = Fact(trait='domain.user.name', value=None)
        rel_target_stub = Fact(trait='domain.user.password', value=None)
        rel = Relationship(source=rel_source_stub, edge='has_password', target=rel_target_stub)

        source = Source(id='src-2988', name='test-2988',
                        facts=[source_fact_name, source_fact_pass],
                        relationships=[rel])
        op = Operation(name='test-2988', agents=[], adversary=adversary, source=source)
        await op._init_source()

        seeded_rels = await knowledge_svc.get_relationships(criteria=dict(origin='src-2988'))
        assert len(seeded_rels) == 1
        seeded_rel = seeded_rels[0]
        assert seeded_rel.source.value == 'admin', (
            'Relationship source fact value should be resolved from the source fact list, not None'
        )
        assert seeded_rel.target.value == 's3cr3t', (
            'Relationship target fact value should be resolved from the source fact list, not None'
        )

    @pytest.mark.parametrize('stored, saved', [(None, ['RED']), ('RED', ['APP']), ('APP', ['APP']), ('BLUE', [])])
    async def test_init_source_when_the_source_was_deleted(self, data_svc, knowledge_svc, fire_event_mock, adversary, stored, saved):
        """What is left of a deleted fact source belongs to the operation. If the other team has a fact source with its id by
        now, the operation saves nothing by that id."""
        fact = Fact(trait='host', value='value')
        source = Source(id='source-%s' % stored, name='source', facts=[fact], relationships=[Relationship(source=fact, edge='has')])
        if stored:
            now = Source(id=source.id, name='stored', facts=[])
            now.access = BaseWorld.Access[stored]
            await data_svc.store(now)
        await Operation(name='test', agents=[], adversary=adversary, source=source, access=BaseWorld.Access.RED)._init_source()

        assert [fact.access.name for fact in await knowledge_svc.get_facts(dict(source=source.id))] == saved
        assert [item.access.name for item in await knowledge_svc.get_relationships(dict(origin=source.id))] == saved

    async def test_operations_that_share_a_deleted_source_keep_their_own_facts(self, data_svc, knowledge_svc, fire_event_mock, adversary):
        """They can be made from the same Source object. Each one records its own access."""
        source = Source(id='source-shared', name='source', facts=[Fact(trait='host', value='value')])
        for access in (BaseWorld.Access.RED, BaseWorld.Access.BLUE):
            await (await data_svc.store(Operation(name='test', agents=[], adversary=adversary, source=source, access=access)))._init_source()

        assert {fact.access.name for fact in await knowledge_svc.get_facts(dict(source=source.id))} == {'RED', 'BLUE'}


class TestTheEndAfterARestart:
    """An operation that has ended when the server starts gets its cleanup done, whatever was done of it before."""

    @pytest.fixture
    async def operation(self, monkeypatch, fire_event_mock, operation_agent, planning_svc, data_svc, knowledge_svc):
        """An operation with two commands, the first one is done. The clock jumps to the time that something waits for."""
        def select(timeout):
            nonlocal skipped
            skipped += timeout or 0
            return real_select(0 if timeout else timeout)

        loop, skipped = asyncio.get_running_loop(), 0
        real_time, real_select, real_datetime = loop.time, loop._selector.select, datetime

        class Moment(datetime):
            @classmethod
            def now(cls, tz=None):
                return real_datetime.now(tz) + timedelta(seconds=skipped)

        monkeypatch.setattr(loop, 'time', lambda: real_time() + skipped)
        for name, module in list(sys.modules.items()):
            if (name == __name__ or name.startswith('app.')) and getattr(module, 'datetime', None) is real_datetime:
                monkeypatch.setattr(module, 'datetime', Moment)
        monkeypatch.setattr(loop._selector, 'select', select)
        planner = Planner(planner_id='test', name='test', module='app.planners.atomic', params={})
        adversary = Adversary('test', 'test', '', ['0', '1'])
        op = Operation(name='test', agents=[operation_agent], planner=planner, adversary=adversary, source=Source(name='test'))
        await data_svc.store(operation_agent)
        await data_svc.store(Obfuscator(name='plain-text', description='test', module='app.obfuscators.plain_text'))
        op.objective = Objective(name='test', goals=[Goal()])
        for number in range(2):
            executor = Executor(name='psh', platform='windows', command='do %d' % number, cleanup=['undo %d' % number])
            ability = await data_svc.store(Ability(ability_id=str(number), name='test', tactic='test', executors=[executor]))
            op.add_link(Link(command=op.encode_string(executor.command), paw=operation_agent.paw, ability=ability, executor=executor))
        op.chain[0].collect, op.chain[0].finish, op.chain[0].status = datetime.now(timezone.utc), 'now', 0
        return op

    @staticmethod
    async def _run(op, planning_svc, user):
        """As long as the server has the agent and trusts it, it fetches each command that it may have, and has done it at its next beacon. user is
        called after 1000 seconds, and once more after 2000.
        -> The commands that the agent got"""
        async def be_the_agent():
            while True:
                known = await BaseService.get_service('data_svc').locate('agents', dict(paw=op.agents[0].paw, trusted=1))
                for link in op.chain if known else ():
                    if link.collect and not link.finish:
                        link.finish, link.status = 'now', 0
                    elif link.is_open():
                        link.collect = datetime.now(timezone.utc)
                        got.append(op.decode_bytes(link.command))
                await asyncio.sleep(10)

        got, app_svc = [], AsyncMock()
        agent, calls = asyncio.create_task(be_the_agent()), [asyncio.get_running_loop().call_later(seconds, user) for seconds in (1000, 2000)]
        with mock.patch.multiple(Operation, write_event_logs_to_disk=AsyncMock(), _save_new_source=AsyncMock(), _load_objective=AsyncMock()):
            await asyncio.wait_for(op.run(dict(planning_svc=planning_svc, event_svc=AsyncMock(), app_svc=app_svc)), 100000)
        for task in (agent, *calls):
            task.cancel()
        app_svc.save_state.assert_awaited_once()
        return got

    @pytest.mark.parametrize('killed', [False, True], ids=['stopped', 'killed'])
    @pytest.mark.parametrize('left', ['open', 'not approved', 'fetched'])
    @pytest.mark.parametrize('planned', [0, 1, 2])
    @pytest.mark.parametrize('ended', [*Operation.get_finished_states(), 'objective'])
    async def test_each_cleanup_command_is_given_once(self, operation, planning_svc, ended, planned, left, killed):
        """The server ended when so many cleanup commands were planned. The user approves all that waits, late: after a kill the
        whole cleanup at once, and in an operation that always asks for approval its last command before."""
        def approve():
            times.append(sum(link.status == link.states['PAUSE'] for link in operation.chain))
            for link in operation.chain:
                if link.status == link.states['PAUSE']:
                    link.status = link.states['EXECUTE']

        last, times = operation.chain[1], []
        operation.autonomous = left != 'not approved'
        last.status = operation.link_status()
        last.collect = datetime.now(timezone.utc) if left == 'fetched' else None
        if ended == 'objective':
            operation.objective.goals[0].achieved = True
        else:
            operation.state = ended
        assert await operation.is_finished()
        operation.chain += list(await planning_svc.get_cleanup_links(operation, operation.agents[0]))[:planned]
        assert len(operation.chain) == 2 + planned
        if killed:
            await operation.hold()
        got = await self._run(operation, planning_svc, approve)
        assert times == ([2] if killed else [1 + planned, 2 - planned][:1 + (planned < 2)] if left == 'not approved' else [])
        assert operation.finish
        assert operation.state == 'finished' or operation.state == ended == 'out_of_time'
        assert sorted(got) == (['do 1'] if not killed and left != 'fetched' else []) + ['undo 0', 'undo 1']

    @pytest.mark.parametrize('gone', ['stays away', 'comes back', 'came back and was lost', 'not deleted, but lost'])
    @pytest.mark.parametrize('left', ['open', 'fetched'])
    @pytest.mark.parametrize('state', ['running', *Operation.get_finished_states(), 'objective'])
    async def test_an_agent_that_a_user_has_deleted(self, operation, planning_svc, data_svc, state, left, gone):
        """An operation that has ended gives up after a while, as it does without a restart. One that runs waits until a user ends it.
        Neither gives a command twice if the agent comes back, as a new one that the operation does not have in its list. That one
        cleans up only what it did itself, so nothing if the operation has ended."""
        def user():
            if state == 'running' and not operation.finish:
                operation.state = 'cleanup'

        def come_back():
            new = copy(agent)
            new.created = datetime.now(timezone.utc)
            data_svc.ram['agents'].append(new)

        agent = operation.agents[0]
        operation.chain[1].collect = datetime.now(timezone.utc) if left == 'fetched' else None
        if state == 'objective':
            operation.objective.goals[0].achieved = True
        else:
            operation.state = state
        if gone == 'not deleted, but lost':
            agent.trusted = False
        else:
            await data_svc.remove('agents', dict(paw=agent.paw))
        if gone == 'comes back':
            asyncio.get_running_loop().call_later(100, come_back)
        elif gone == 'came back and was lost':
            (await data_svc.store(copy(agent))).trusted = False
        got = await self._run(operation, planning_svc, user) + ['do 1'] * (left == 'fetched')
        assert operation.finish
        assert max(Counter(got).values(), default=0) <= 1, got
        if gone == 'comes back':
            assert sorted(got) == (['do 1'] if left == 'fetched' else [] if state in Operation.get_finished_states() else ['do 1', 'undo 1'])

    async def test_a_user_ends_an_operation_that_waits(self, operation, planning_svc):
        """The user looks at it after a kill, and does not want it to go on."""
        await operation.hold()
        assert operation.state == 'paused'
        got = await self._run(operation, planning_svc, lambda: setattr(operation, 'state', 'cleanup'))
        assert operation.finish
        assert sorted(got) == ['undo 0', 'undo 1']


class TestEventLogAfterAgentIsDeleted:
    """The event log must still carry what the operation recorded about an agent after that agent is deleted: the
    operation keeps its own copy of its agents, so a report does not go empty because a referenced object is gone."""

    def test_event_log_keeps_a_deleted_agents_details(self, event_loop, op_for_event_logs, operation_agent,
                                                      data_svc, fire_event_mock):
        # event_logs(output=False) does not read files, so a stub file_svc keeps the test independent of shared config.
        file_svc = MagicMock()
        # The agent is not in the data service any more (deleted), but the operation still holds it in its own list.
        event_loop.run_until_complete(data_svc.remove('agents', match=dict(paw=operation_agent.paw)))
        assert event_loop.run_until_complete(data_svc.locate('agents', match=dict(paw=operation_agent.paw))) == []
        logs = event_loop.run_until_complete(op_for_event_logs.event_logs(file_svc, data_svc))
        assert logs
        for entry in logs:
            assert entry['agent_metadata'], 'the deleted agent left an empty record in the event log'
            assert entry['agent_metadata']['paw'] == operation_agent.paw
            assert entry['agent_metadata']['host'] == operation_agent.host

    def test_every_run_step_keeps_its_agents_details_after_the_agent_is_deleted(self, event_loop, op_for_event_logs,
                                                                                data_svc, fire_event_mock):
        """Type test: it finds its own subjects (the steps that ran and the agents the operation holds) and checks that
        deleting every agent from the data service empties no step's agent record. Floor: one record per step that ran."""
        file_svc = MagicMock()  # event_logs(output=False) does not read files
        for agent in event_loop.run_until_complete(data_svc.locate('agents')):
            event_loop.run_until_complete(data_svc.remove('agents', match=dict(paw=agent.paw)))
        assert event_loop.run_until_complete(data_svc.locate('agents')) == []
        held_by_paw = {agent.paw: agent for agent in op_for_event_logs.agents}
        ran = [link for link in op_for_event_logs.chain if not link.can_ignore()]
        assert ran, 'the operation must have steps that ran for this to prove anything'
        logs = event_loop.run_until_complete(op_for_event_logs.event_logs(file_svc, data_svc))
        assert len(logs) == len(ran)  # floor: the log has one entry for each step that ran
        for entry, link in zip(logs, ran):
            held = held_by_paw[link.paw]
            assert entry['agent_metadata'], 'a deleted agent left an empty record in the event log'
            assert entry['agent_metadata']['paw'] == held.paw
            assert entry['agent_metadata']['host'] == held.host
            assert entry['agent_metadata']['created'] == held.created.strftime(BaseObject.TIME_FORMAT)
