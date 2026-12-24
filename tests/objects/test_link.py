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
import itertools
import json
import pickle
from datetime import datetime
from pathlib import Path
from unittest import mock

import marshmallow as ma
import pytest

from app.objects.c_adversary import Adversary
from app.objects.c_source import Source
from app.objects.secondclass.c_link import Link
from app.objects.secondclass.c_fact import Fact
from app.objects.secondclass.c_fact import OriginType
from app.objects.secondclass.c_relationship import Relationship
from app.service.interfaces.i_event_svc import EventServiceInterface
from app.utility.base_service import BaseService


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

    service.remove_service('event_svc')


class TestLink:

    def test_link_eq(self, ability, executor):
        test_executor = executor(name='psh', platform='windows')
        test_ability = ability(ability_id='123', executors=[test_executor])
        fact = Fact(trait='remote.host.fqdn', value='dc')
        # sc.exe \\dc create sandsvc binpath= "s4ndc4t.exe -originLinkID 111111"
        test_link = Link(command='c2MuZXhlIFxcZGMgY3JlYXRlIHNhbmRzdmMgYmlucGF0aD0gInM0bmRjNHQuZXhlIC1vcmlnaW5MaW5rSUQgMTExMTExIg==',
                         paw='123456', ability=test_ability, id=111111, executor=test_executor)
        test_link.used = [fact]
        # sc.exe \\dc create sandsvc binpath= "s4ndc4t.exe -originLinkID 222222"
        test_link2 = Link(command='c2MuZXhlIFxcZGMgY3JlYXRlIHNhbmRzdmMgYmlucGF0aD0gInM0bmRjNHQuZXhlIC1vcmlnaW5MaW5rSUQgMjIyMjIyIg==',
                          paw='123456', ability=test_ability, id=222222, executor=test_executor)
        test_link2.used = [fact]
        assert test_link == test_link2

    def test_link_neq(self, ability, executor):
        test_executor = executor(name='psh', platform='windows')
        test_ability = ability(ability_id='123', executors=[test_executor])
        fact_a = Fact(trait='host.user.name', value='a')
        fact_b = Fact(trait='host.user.name', value='b')
        # net user a
        test_link_a = Link(command='bmV0IHVzZXIgYQ==', paw='123456', ability=test_ability, id=111111, executor=test_executor)
        test_link_a.used = [fact_a]
        # net user b
        test_link_b = Link(command='bmV0IHVzZXIgYg==', paw='123456', ability=test_ability, id=222222, executor=test_executor)
        test_link_b.used = [fact_b]
        assert test_link_a != test_link_b

    @mock.patch.object(Link, '_emit_status_change_event')
    def test_no_status_change_event_on_instantiation(self, mock_emit_status_change_method, ability, executor):
        executor = executor('psh', 'windows')
        ability = ability(executor=executor)
        # net user a
        Link(command='bmV0IHVzZXIgYQ==', paw='123456', ability=ability, executor=executor)
        mock_emit_status_change_method.assert_not_called()

    @mock.patch.object(Link, '_emit_status_change_event')
    def test_status_change_event_fired_on_status_change(self, mock_emit_status_change_method, ability, executor):
        executor = executor('psh', 'windows')
        ability = ability(executor=executor)
        # net user a
        link = Link(command='bmV0IHVzZXIgYQ==', paw='123456', ability=ability, executor=executor, status=-3)
        link.status = -5
        mock_emit_status_change_method.assert_called_with(from_status=-3, to_status=-5)

    def test_emit_status_change_event(self, event_loop, fake_event_svc, ability, executor):
        executor = executor('psh', 'windows')
        ability = ability(executor=executor)
        # net user a
        link = Link(command='bmV0IHVzZXIgYQ==', paw='123456', ability=ability, executor=executor, status=-3)
        fake_event_svc.reset()

        event_loop.run_until_complete(
            link._emit_status_change_event(
                from_status=-3,
                to_status=-5
            )
        )

        expected_key = (Link.EVENT_EXCHANGE, Link.EVENT_QUEUE_STATUS_CHANGED)
        assert expected_key in fake_event_svc.fired

        event_kwargs = fake_event_svc.fired[expected_key]
        assert event_kwargs['link'] == link.id
        assert event_kwargs['from_status'] == -3
        assert event_kwargs['to_status'] == -5

    def test_link_agent_reported_time_not_present_when_none_roundtrip(self, ability, executor):
        test_executor = executor(name='psh', platform='windows')
        test_ability = ability(ability_id='123')
        # sc.exe \\dc create sandsvc binpath= "s4ndc4t.exe -originLinkID 111111"
        test_link = Link(command='c2MuZXhlIFxcZGMgY3JlYXRlIHNhbmRzdmMgYmlucGF0aD0gInM0bmRjNHQuZXhlIC1vcmlnaW5MaW5rSUQgMTExMTExIg==',
                         paw='123456', ability=test_ability, executor=test_executor, id=111111)
        serialized_link = test_link.display
        loaded_link = Link.load(serialized_link)

        assert 'agent_reported_time' not in serialized_link
        assert loaded_link.agent_reported_time is None

    def test_link_agent_reported_time_present_when_set_roundtrip(self, ability, executor):
        agent_reported_time = '2021-02-23T11:50:16Z'
        test_executor = executor(name='psh', platform='windows')
        test_ability = ability(ability_id='123')
        # sc.exe \\dc create sandsvc binpath= "s4ndc4t.exe -originLinkID 111111"
        test_link = Link(command='c2MuZXhlIFxcZGMgY3JlYXRlIHNhbmRzdmMgYmlucGF0aD0gInM0bmRjNHQuZXhlIC1vcmlnaW5MaW5rSUQgMTExMTExIg==',
                         paw='123456', ability=test_ability, executor=test_executor, id=111111,
                         agent_reported_time=BaseService.get_timestamp_from_string(agent_reported_time))
        serialized_link = test_link.display
        loaded_link = Link.load(serialized_link)

        assert serialized_link['agent_reported_time'] == agent_reported_time
        assert loaded_link.agent_reported_time == BaseService.get_timestamp_from_string(agent_reported_time)

    def test_link_knowledge_svc_synchronization(self, event_loop, executor, ability, data_svc, knowledge_svc, fire_event_mock):
        test_executor = executor(name='psh', platform='windows')
        test_ability = ability(ability_id='123', executors=[test_executor])
        fact = Fact(trait='remote.host.fqdn', value='dc')
        fact2 = Fact(trait='domain.user.name', value='Bob')
        relationship = Relationship(source=fact, edge='has_admin', target=fact2)
        # echo "this was a triumph"
        test_link = Link(command='ZWNobyAidGhpcyB3YXMgYSB0cml1bXBoIg==',
                         paw='123456', ability=test_ability, id=111111, executor=test_executor)
        event_loop.run_until_complete(test_link.create_relationships([relationship], None))
        checkable = [(x.trait, x.value) for x in test_link.facts]
        assert (fact.trait, fact.value) in checkable
        assert (fact2.trait, fact2.value) in checkable
        knowledge_base_f = event_loop.run_until_complete(knowledge_svc.get_facts(dict(source=test_link.id)))
        assert len(knowledge_base_f) == 2
        assert test_link.id in knowledge_base_f[0].links
        knowledge_base_r = event_loop.run_until_complete(knowledge_svc.get_relationships(dict(edge='has_admin')))
        assert len(knowledge_base_r) == 1

    def test_create_relationship_source_fact(self, event_loop, ability, executor, operation, data_svc, knowledge_svc, fire_event_mock):
        test_executor = executor(name='psh', platform='windows')
        test_ability = ability(ability_id='123', executors=[test_executor])
        fact1 = Fact(trait='remote.host.fqdn', value='dc')
        fact2 = Fact(trait='domain.user.name', value='Bob')
        relationship = Relationship(source=fact1, edge='has_admin', target=fact2)
        # echo "Bob"
        link1 = Link(command='ZWNobyAiQm9iIg==', paw='123456', ability=test_ability, id='111111', executor=test_executor)
        operation = operation(name='test-op', agents=[],
                              adversary=Adversary(name='sample', adversary_id='XYZ', atomic_ordering=[],
                                                  description='test'),
                              source=Source(id='test-source', facts=[fact1]))
        event_loop.run_until_complete(data_svc.store(operation.source))
        event_loop.run_until_complete(operation._init_source())
        event_loop.run_until_complete(link1.create_relationships([relationship], operation))
        # echo "Bob"
        link2 = Link(command='ZWNobyAiQm9iIg==', paw='789100', ability=test_ability, id='222222', executor=test_executor)
        event_loop.run_until_complete(link2.create_relationships([relationship], operation))

        fact_store_operation_source = event_loop.run_until_complete(knowledge_svc.get_facts(dict(source=operation.source.id)))
        fact_store_operation = event_loop.run_until_complete(knowledge_svc.get_facts(dict(source=operation.id)))
        assert len(fact_store_operation_source) == 1
        assert len(fact_store_operation) == 1
        assert len(fact_store_operation_source[0].collected_by) == 2

    def test_save_discover_seeded_fact_not_in_command(self, event_loop, ability, executor, operation, knowledge_svc, data_svc, fire_event_mock):
        test_executor = executor(name='psh', platform='windows')
        test_ability = ability(ability_id='123', executors=[test_executor])
        fact1 = Fact(trait='remote.host.fqdn', value='dc')
        fact2 = Fact(trait='domain.user.name', value='Bob')
        relationship = Relationship(source=fact1, edge='has_user', target=fact2)
        # net user
        link = Link(command='bmV0IHVzZXI=', paw='123456', ability=test_ability, id='111111', executor=test_executor)
        operation = operation(name='test-op', agents=[],
                              adversary=Adversary(name='sample', adversary_id='XYZ', atomic_ordering=[],
                                                  description='test'),
                              source=Source(id='test-source', facts=[fact1, fact2]))
        event_loop.run_until_complete(data_svc.store(operation.source))
        event_loop.run_until_complete(operation._init_source())
        event_loop.run_until_complete(link.save_fact(operation, fact2, 1, relationship))

        assert fact2.origin_type == OriginType.SEEDED
        assert '123456' in fact2.collected_by

    def test_restored_link_without_newer_fields(self, ability, executor):
        """A link saved by an older version lacks the fields added since; the constructor does not run for it."""
        test_executor = executor(name='psh', platform='windows')
        link = Link(command='', paw='1', ability=ability(ability_id='123', executors=[test_executor]), executor=test_executor)
        defaults = {name: value for name, value in vars(Link).items()
                    if not name.startswith('_') and name.islower() and not callable(value)
                    and not isinstance(value, (property, classmethod, staticmethod, ma.Schema))}
        assert {'exit_code', 'fail_reason', 'cleans', 'decision', 'detections'} <= set(defaults)
        assert not any(isinstance(value, (list, dict, set)) for value in defaults.values()), 'shared by all links'
        assert not set(defaults) & set(vars(link)), 'the constructor sets it, so a restored link may lack it'
        restored = pickle.loads(pickle.dumps(link))
        json.dumps(restored.display)
        assert restored.outcome == dict(step_id=None, exit_code=None, fail_reason=None, cleans=[], decision=None, detection=None)

    def test_new_fields_are_saved_as_plain_data(self, event_loop, ability, executor, fire_event_mock):
        """An older version can only load a saved state that names no class it does not have."""
        test_executor = executor(name='psh', platform='windows')
        link = Link(command='', paw='1', ability=ability(ability_id='123', executors=[test_executor]), executor=test_executor,
                    status=-1)
        before = set(vars(link))
        link.cleans = ['456']
        link.change_status(-3, ('dana', 'account'))
        link.set_result(1, '2')
        link.add_detection(dict(state='detected', note='', evidence=[]), ('dana', 'account'))
        added = {name: value for name, value in vars(link).items() if name not in before}
        assert set(added) == {'cleans', 'decision', 'exit_code', 'fail_reason', 'detections'}
        assert json.loads(json.dumps(added)) == added

    def test_a_command_that_counts_as_failed_says_why(self):
        """The reports show the reason beside the status. So each function of the app that gives a link one of the failed states
        does it with set_result, or sets the reason as well."""
        failed = {name: value for name, value in Link().states.items() if value > Link().states['SUCCESS']}
        found, without_a_reason = [], []
        for path in (Path(__file__).parents[2] / 'app').rglob('*.py'):
            for function in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
                if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                code = [ast.unparse(node) for node in ast.walk(function) if isinstance(node, (ast.Assign, ast.Call))]
                failing = [line for line in code if any("states['%s']" % name in line or line.endswith('.status = %d' % value)
                                                        for name, value in failed.items())]
                sets_status = any('.status' in line.partition(' = ')[0] for line in failing if ' = ' in line)
                if sets_status or any('.set_result(' in line for line in failing):
                    found.append('%s in %s' % (function.name, path.name))
                if sets_status and not any('.fail_reason' in line.partition(' = ')[0] for line in code):
                    without_a_reason.append(found[-1])
        assert without_a_reason == []
        assert len(failed) >= 2 and len(found) >= 2, found

    def test_last_detection_counts_and_old_ones_are_dropped(self):
        link = Link()
        for number in range(Link.MAX_DETECTIONS + 5):
            link.add_detection(dict(state='unknown', note=str(number), evidence=[]), ('dana', 'account'))
        assert len(link.detections) == Link.MAX_DETECTIONS
        assert link.detection['note'] == str(Link.MAX_DETECTIONS + 4)
        assert Link.detections == ()

    @pytest.mark.parametrize('added, decision, expected', [
        (None, None, None),  # restored from an older version, or not in an operation
        ('2026-01-01T10:00:00Z', None, '2026-01-01T10:00:00Z'),
        ('2026-01-01T10:00:00Z', dict(state='approved', set_at='2026-01-01T11:00:00Z'), '2026-01-01T11:00:00Z'),
        ('2026-01-01T12:00:00Z', dict(state='approved', set_at='2026-01-01T11:00:00Z'), '2026-01-01T12:00:00Z'),
        ('2026-01-01T10:00:00Z', dict(state='discarded', set_at='2026-01-01T11:00:00Z'), '2026-01-01T10:00:00Z'),
        (None, dict(state='approved', set_at='2026-01-01T11:00:00Z'), '2026-01-01T11:00:00Z'),
    ])
    def test_given_at_is_the_first_moment_an_agent_could_get_it(self, added, decision, expected):
        link = Link()
        if added:
            link.added_at = added
        if decision:
            link.decision = decision
        assert link.given_at == (Link.get_timestamp_from_string(expected) if expected else link.decide)

    @pytest.mark.parametrize('before, after, state', [
        (-1, -3, 'approved'),
        (-1, -2, 'discarded'),
        (-3, -2, 'discarded'),
        (-3, -3, None),
        (-3, -1, None),
        (-2, -2, None),
    ])
    def test_decision_is_recorded(self, event_loop, fire_event_mock, before, after, state):
        link = Link(status=before)
        link.change_status(after, ('red', 'api_key'))
        assert link.status == after
        if state:
            assert link.decision.pop('set_at')
            assert link.decision == dict(state=state, set_by='red', set_by_type='api_key')
        else:
            assert link.decision is None

    @pytest.mark.parametrize('collected', [None, datetime(2026, 1, 1)], ids=['queued', 'collected'])
    def test_status_that_is_a_result_comes_with_a_finish_time(self, event_loop, fire_event_mock, collected):
        """One that a user sets again keeps its first time. A command that waits for its agent again has none."""
        states = Link().states
        results = {states['SUCCESS']: 'worked', states['ERROR']: 'failed', states['TIMEOUT']: 'timed_out', states['UNTRUSTED']: 'agent_lost'}
        for before, after in itertools.product(states.values(), repeat=2):
            link = Link()
            link.collect = collected
            link.change_status(before, ('dana', 'account'))
            first = link.finish = link.finish and '2026-01-01T00:00:00Z'
            link.change_status(after, ('dana', 'account'))
            assert link.status == after
            assert bool(link.finish) == (after in results or bool(collected) and before in results), (before, after)
            assert first is None or link.finish in (first, None)
            if after in results:
                assert link.result_state(operation_ended=False) == results[after]
                assert link.fail_reason == ('timeout' if after == states['TIMEOUT'] else None)

    def test_outcome_in_a_link_body_is_ignored(self, ability, executor):
        test_executor = executor(name='psh', platform='windows')
        link = Link(command='', paw='1', ability=ability(ability_id='123', executors=[test_executor]), executor=test_executor)
        body = dict(link.display, detection=dict(state='detected', set_by='somebody'), exit_code='7', cleans=['1'],
                    decision=dict(state='approved'), fail_reason='parser')
        assert Link.load(body).outcome == link.outcome
