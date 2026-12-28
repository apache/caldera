import asyncio
import base64
import contextlib
import inspect
import json
import os
import signal
import uuid
from base64 import b64encode
from datetime import datetime, timezone
from unittest import mock
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.api.v2.managers.agent_api_manager import AgentApiManager
from app.objects.c_adversary import Adversary
from app.objects.c_agent import Agent
from app.objects.c_operation import Operation
from app.objects.secondclass.c_goal import Goal
from app.objects.secondclass.c_link import Link
from app.planners.atomic import LogicalPlanner
from app.service.file_svc import FileSvc
from app.service.interfaces.i_event_svc import EventServiceInterface
from app.service.interfaces.i_planning_svc import PlanningServiceInterface
from app.service.planning_svc import PlanningService
from app.service.rest_svc import RestService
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


# both ways in which an operation waits for a link
WAITS = pytest.mark.parametrize('wait', [lambda op, link: op.wait_for_links_completion([link.id]),
                                         lambda op, link: op.wait_for_completion()], ids=['links', 'operation'])


@contextlib.contextmanager
def processor_time_limit(seconds):
    """Stop code that loops without a pause. An asyncio timeout cannot do that, and a busy machine does not matter here."""
    def stop(*_):
        raise RuntimeError('still looping after %s seconds of processor time' % seconds)

    previous_handler = signal.signal(signal.SIGVTALRM, stop)
    signal.setitimer(signal.ITIMER_VIRTUAL, seconds, seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_VIRTUAL, 0)
        signal.signal(signal.SIGVTALRM, previous_handler)


async def call_method(owner, name, op, link, agent, services, **known_args):
    """Call a method with every argument that is known by its name, and with its default or a stand-in for any other."""
    known_args = dict(services, services=services, operation=op, state=op.state, link_status=op.link_status(), link=link, links=[link],
                      link_ids=[link.id], ability=link.ability, agent=agent, paw=agent.paw, agent_paw=agent.paw, agent_executors=['psh'],
                      agent_ran=set(), planner=LogicalPlanner(op, services['planning_svc']), bucket='discovery', current_bucket='discovery',
                      state_machine=['discovery'], cleanup_link_count=1, logs=[], op_facts=[], output=False, ram=dict(operations=[])) | known_args
    method = getattr(owner, name)
    result = method(*[known_args.get(arg.name, mock.MagicMock() if arg.default is arg.empty else arg.default)
                      for arg in inspect.signature(method).parameters.values()])
    if inspect.isawaitable(result):
        await result


class FakeClock:
    """Stands in for asyncio.sleep and asyncio.wait_for, so that waiting takes no time. Others act while the tested code sleeps."""

    TOO_LONG = 3600  # seconds, more than any time limit in these tests

    def __init__(self, *others):
        self.now, self.limit, self.others = 0, self.TOO_LONG, others

    async def sleep(self, seconds):
        self.now += seconds
        for act in self.others:
            await act(self.now)
        if self.now >= self.limit:
            raise asyncio.TimeoutError

    async def wait_for(self, awaitable, timeout):
        outer_limit, self.limit = self.limit, min(self.limit, self.now + timeout)
        try:
            return await awaitable
        finally:
            self.limit = outer_limit

    @contextlib.contextmanager
    def running(self):
        with mock.patch('asyncio.sleep', self.sleep), mock.patch('asyncio.wait_for', self.wait_for), processor_time_limit(5):
            yield


class PretendAgent:
    """
    An agent that calls the server like Sandcat does: every ten seconds for new commands, also while others run, and once more for each
    result. It is deleted when the clock first ticks. If a command ends before it calls again, its first call brings that result.
    """

    def __init__(self, agent, call_server, delete=None, calls_after=0, command_takes=20):
        self.agent, self.call_server, self.delete, self.calls_after = agent, call_server, delete, calls_after
        self.command_takes, self.silent_until, self.next_call, self.running = command_takes, 0, 0, []
        self.got = []  # the commands it got, since the deletion if there was one

    async def act(self, now=0):
        if self.delete and now:
            await self.delete()
            self.delete, self.got = None, []
            self.silent_until = self.next_call = FakeClock.TOO_LONG if self.calls_after is None else now + self.calls_after
        if now < self.silent_until:
            return
        ended = [link_id for link_id, end in self.running if end <= now]
        self.running = [(link_id, end) for link_id, end in self.running if end > now]
        for link_id in ended:
            await self.call_server(self.agent, results=[dict(id=link_id, output='', pid=1, status=0)])
        if now >= self.next_call:
            self.next_call = now + 10
            instructions = await self.call_server(self.agent)
            self.got += [BaseWorld.decode_bytes(new.command) for new in instructions]
            self.running += [(new.id, now + self.command_takes) for new in instructions]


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
async def stored_agent(operation_agent, data_svc):
    """An agent that is on the server. The data service is shared, so one of an earlier test can still be there."""
    await data_svc.remove('agents', match=dict(paw=operation_agent.paw))
    return await data_svc.store(operation_agent)


@pytest.fixture
async def stored_operation(data_svc):
    """A running operation that every agent joins when it calls the server for the first time."""
    operation = await data_svc.store(Operation(name='stored operation', state='running'))
    yield operation
    await data_svc.remove('operations', match=dict(id=operation.id))


@pytest.fixture
def call_server(app_svc, contact_svc, obfuscator, agent_config, fire_event_mock):
    """
    Let an agent call the server, the way a contact passes it on, and return the commands that the agent gets. When Sandcat brings
    results, it names neither its group nor its executors, and does not read the answer.
    """
    RestService()  # the operation asks this service for its agents

    async def _call_server(agent, results=()):
        profile = dict(paw=agent.paw, platform=agent.platform, contact=agent.contact)
        profile |= dict(results=results) if results else dict(group=agent.group, executors=agent.executors)
        with mock.patch.dict(BaseWorld._app_configuration, agents=agent_config):
            _, instructions = await contact_svc.handle_heartbeat(**profile)
        return [] if results else instructions
    return _call_server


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
    link_1 = operation_link(ability=ability_1, paw=operation_agent.paw, executor=executor_1,
                            command=encoded_command(command_1), plaintext_command=encoded_command(command_1), status=0, host=operation_agent.host, pid=789,
                            decide=parse_datestring(LINK1_DECIDE_TIME),
                            collect=parse_datestring(LINK1_COLLECT_TIME),
                            finish=LINK1_FINISH_TIME)
    link_2 = operation_link(ability=ability_2, paw=operation_agent.paw, executor=executor_2,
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
    sc = Source(id='3124', name='test', facts=[Fact(trait='domain.user.name', value='bob'), Fact(trait='domain.user.name', value='jane', score=0)])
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
        want = [
            dict(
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
        want = [
            dict(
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

    async def test_wait_for_links_completion_agent_already_deleted(self, make_test_link, operation_agent, mocker):
        """An unfinished link whose agent is not in the operation must not raise or be waited for."""
        test_link = make_test_link(9876, 'deleted-paw')
        op = Operation(name='test', agents=[operation_agent], state='running')
        op.add_link(test_link)
        with mocker.patch('asyncio.sleep', side_effect=AssertionError('waited for a deleted agent')):
            await op.wait_for_links_completion([test_link.id])
        assert op.chain == [test_link]
        assert not op.ignored_links

    async def test_wait_for_links_completion_agent_deleted_while_waiting(self, make_test_link, operation_agent, mocker):
        """The wait must end when the agent leaves the operation while its link is still running."""
        test_link = make_test_link(9876, operation_agent.paw)
        op = Operation(name='test', agents=[operation_agent], state='running')
        op.add_link(test_link)

        async def delete_agent(_):
            assert op.agents, 'still waiting for a deleted agent'
            op.agents = []

        with mocker.patch('asyncio.sleep', side_effect=delete_agent) as mock_sleep:
            await op.wait_for_links_completion([test_link.id])
            assert mock_sleep.await_count == 1
        assert not test_link.finish

    @pytest.mark.parametrize('delete_agent', [
        lambda data_svc, paw: RestService().delete_agent(dict(paw=paw)),
        lambda data_svc, paw: AgentApiManager(data_svc, None).remove_object_from_memory_by_id(paw, 'agents', 'paw')
    ], ids=['rest_svc', 'api_v2'])
    @WAITS
    async def test_waiting_ends_when_agent_is_deleted_on_the_server(self, wait, delete_agent, make_test_link, stored_agent,
                                                                    data_svc, planning_svc, mocker):
        """Both ways to delete an agent end the wait, although the operation still has the agent for its report."""
        op = Operation(name='test', agents=[stored_agent], state='running')
        test_link = make_test_link(9876, stored_agent.paw)
        op.add_link(test_link)

        async def delete_once(_):
            assert await data_svc.locate('agents', match=dict(paw=stored_agent.paw)), 'still waiting for a deleted agent'
            await delete_agent(data_svc, stored_agent.paw)

        with mocker.patch('asyncio.sleep', side_effect=delete_once) as mock_sleep:
            await wait(op, test_link)
            assert mock_sleep.await_count == 1
        assert op.agents == [stored_agent]
        assert not await planning_svc.generate_and_trim_links(stored_agent, op, [test_link.ability], trim=False)

    async def test_waiting_ends_when_deleted_agent_calls_again(self, make_test_link, stored_operation, stored_agent, test_agent,
                                                               call_server, data_svc, mocker):
        """The result of a link that the deleted agent had collected is lost, also while another agent is waited for."""
        op = stored_operation
        op.agents = [test_agent, stored_agent]
        other_link, lost_link = op.chain = [make_test_link(i, agent.paw, Link().states['EXECUTE']) for i, agent in enumerate(op.agents)]
        for agent in list(op.agents):
            await call_server(agent)
        assert lost_link.collect

        async def delete_agent_that_calls_again(_):
            assert not other_link.finish, 'still waiting for a deleted agent'
            await data_svc.remove('agents', match=dict(paw=stored_agent.paw))
            await call_server(stored_agent, results=[dict(id=lost_link.id, output='', pid=1, status=0)])
            other_link.finish = MOCK_LINK_FINISH_TIME

        with mocker.patch('asyncio.sleep', side_effect=delete_agent_that_calls_again):
            await op.wait_for_links_completion([other_link.id, lost_link.id])
            await op.wait_for_completion()
        assert not lost_link.finish
        assert [agent.trusted for agent in op.agents if agent.paw == stored_agent.paw] == [True]
        assert stored_agent not in op.agents

    @WAITS
    async def test_link_collected_by_new_agent_is_waited_for(self, wait, make_test_link, stored_operation, stored_agent,
                                                             call_server, data_svc, mocker):
        """A link that the deleted agent had not collected goes to the new agent, so it does finish."""
        op = stored_operation
        test_link = make_test_link(9876, stored_agent.paw, Link().states['EXECUTE'])
        op.add_link(test_link)
        await data_svc.remove('agents', match=dict(paw=stored_agent.paw))
        await call_server(stored_agent)
        assert test_link.collect

        async def finish_link(_):
            test_link.finish = MOCK_LINK_FINISH_TIME

        with mocker.patch('asyncio.sleep', side_effect=finish_link) as mock_sleep:
            await wait(op, test_link)
            assert mock_sleep.await_count == 1

    @pytest.mark.parametrize('slower_agent_first', [False, True])
    @pytest.mark.parametrize('joins_again', [True, False])
    @pytest.mark.parametrize('collected, calls_after', [(False, 0), (False, 40), (False, None), (True, 0), (True, None)])
    async def test_deleted_agent_gets_no_cleanup(self, collected, calls_after, joins_again, slower_agent_first, make_test_link,
                                                 stored_operation, stored_agent, test_agent, call_server, data_svc):
        """An agent is deleted during the final wait. Its cleanup is not waited for, and it does not get it when it calls again."""
        op = stored_operation
        op.group = stored_agent.group if joins_again else 'another group'
        op.agents = [test_agent, stored_agent] if slower_agent_first else [stored_agent]
        op.chain = [make_test_link(i, agent.paw, link_cleanup=1) for i, agent in enumerate(op.agents)]
        test_link = op.chain[-1]
        agents = [PretendAgent(test_agent, call_server, command_takes=60),
                  PretendAgent(stored_agent, call_server, lambda: data_svc.remove('agents', match=dict(paw=stored_agent.paw)), calls_after)]
        if collected:
            await agents[1].act()
            assert test_link.collect

        clock = FakeClock(*[agent.act for agent in agents])
        with clock.running():
            await op._safely_handle_cleanup(len(op.chain))
            ended_after = clock.now
            await clock.sleep(op.base_timeout)  # the operation has no end time yet, so an agent could still get commands of it
            await clock.sleep(op.base_timeout)
        assert not agents[1].got
        assert op.state != op.states['OUT_OF_TIME']
        assert all(link.finish and link.status == 0 for link in op.chain[:-1]), 'did not wait for the other agent'
        assert ended_after < (90 if slower_agent_first else 10)

    @pytest.mark.parametrize('deleted_afterwards', [False, True])
    @pytest.mark.parametrize('from_the_start', [True, False])
    async def test_cleanup_of_agent_without_trust_is_not_waited_for(self, from_the_start, deleted_afterwards, make_test_link, stored_agent, data_svc,
                                                                    fire_event_mock):
        """An agent loses its trust when it is silent for too long, or when a user takes it away."""
        op = Operation(name='test', agents=[stored_agent], state='running')
        op.chain = [make_test_link(i, stored_agent.paw, link_cleanup=i) for i in range(2)]

        async def lose_trust(_=None):
            assert stored_agent.trusted, 'still waiting for an agent without trust'
            stored_agent.trusted = False
            if deleted_afterwards:
                await data_svc.remove('agents', match=dict(paw=stored_agent.paw))

        if from_the_start:
            await lose_trust()
        with FakeClock(lose_trust).running():
            await op.wait_for_completion()
        assert {link.status for link in op.chain} == {Link().states['UNTRUSTED' if from_the_start else 'EXECUTE']}

    @pytest.mark.parametrize('calls_again', [True, False])
    async def test_agent_that_calls_again_cleans_up_only_its_own_commands(self, calls_again, make_test_link, stored_operation, stored_agent,
                                                                          ability, executor, call_server, data_svc, planning_svc):
        """The commands that an agent had collected before it was deleted get no cleanup, and the operation gives up those without a result."""
        def make_link(name):
            step = ability(ability_id=name, name=name, executors=[executor(name='psh', platform='windows', command=f'do {name}', cleanup=f'undo {name}')])
            return Link(command='', paw=stored_agent.paw, ability=step, executor=next(step.executors), id=name)

        op = stored_operation
        op.agents = [stored_agent]
        op.chain = [make_link('done'), make_link('lost')]
        await call_server(stored_agent)
        op.chain[0].finish = MOCK_LINK_FINISH_TIME
        assert op.chain[1].collect
        await data_svc.remove('agents', match=dict(paw=stored_agent.paw))
        op.chain.append(make_link('own'))
        new_agent = PretendAgent(stored_agent, call_server, calls_after=0 if calls_again else None)
        clock = FakeClock(new_agent.act)
        with clock.running():
            if calls_again:
                await new_agent.act()
            await op._cleanup_operation(dict(planning_svc=planning_svc))
        assert [link.ability.name for link in op.chain if link.cleanup] == ['own'] * calls_again
        assert [link.ability.name for link in op.chain if link.finish] == ['done'] + ['own', 'own'] * calls_again
        assert op.chain[1].status == Link().states['UNTRUSTED'] or not calls_again
        assert op.state != op.states['OUT_OF_TIME']

    @pytest.mark.parametrize('group', ['stay', ''], ids=['group', 'no_group'])
    async def test_deleted_agent_stays_listed_for_the_report(self, group, agent, ability, executor, call_server, data_svc, planning_svc,
                                                             monkeypatch):
        """
        The list of agents is made again when another agent joins. A deleted agent that has a link stays in it, so that the report has
        its host. Any other agent that is gone is dropped, and one that is on the server again is listed only once.
        """
        def make_agent(paw):
            return agent(paw=paw, group='stay', platform='windows', executors=['psh'], sleep_min=1, sleep_max=1, watchdog=0)

        async def delete(*paws):
            for paw in paws:
                await data_svc.remove('agents', match=dict(paw=paw))

        monkeypatch.setattr(data_svc, 'ram', data_svc.ram | dict(agents=[], operations=[]))  # no agents of other tests
        step = ability(ability_id='stay', name='stay', executors=[executor(name='psh', platform='windows', command='do', cleanup='undo')])
        deleted = ['deleted', 'deleted_too', 'deleted_twice', 'without_link', 'without_trust', 'back', 'back_elsewhere']
        agents = {paw: await data_svc.store(make_agent(paw)) for paw in ['here', 'moved_elsewhere', *deleted]}
        op = await data_svc.store(Operation(name='test', agents=list(agents.values()), group=group, state='running'))
        op.chain = [Link(command='', paw=paw, ability=step, executor=next(step.executors), id=paw) for paw in agents if paw != 'without_link']
        next(link for link in op.chain if link.paw == 'deleted_too').finish = MOCK_LINK_FINISH_TIME
        agents['without_trust'].trusted = False
        agents['moved_elsewhere'].group = 'elsewhere'
        await delete(*deleted)
        await call_server(make_agent('joins'))
        agents['back_elsewhere'].group = 'elsewhere'
        for paw in ('deleted_twice', 'back', 'back_elsewhere'):
            await call_server(agents[paw])
        await delete('deleted_twice')
        await call_server(make_agent('joins_later'))

        on_the_server = await data_svc.locate('agents', match=dict(group=group) if group else None)
        still_deleted = [member for member in op.agents if member not in on_the_server]
        assert op.agents == on_the_server + still_deleted
        # an operation without a group has the agents of every group, so there the agent that came back takes the place of the old one
        assert {member.paw for member in still_deleted} == \
            {'deleted', 'deleted_too', 'deleted_twice', 'without_trust'} | ({'back_elsewhere'} if group else set())
        assert len({member.paw for member in op.agents}) == len(op.agents)
        for member in still_deleted:
            assert not list(await planning_svc.get_cleanup_links(op, member))
            assert not await planning_svc.generate_and_trim_links(member, op, [step], trim=False)

    @pytest.mark.parametrize('next_state', ['RUNNING', 'RUN_ONE_LINK'])
    @pytest.mark.parametrize('still_listed', [True, False])
    async def test_apply_adds_no_link_of_agent_deleted_while_paused(self, still_listed, next_state, make_test_link, stored_agent,
                                                                    data_svc, fire_event_mock, mocker):
        op = Operation(name='test', agents=[stored_agent], state='paused')

        async def delete_agent_and_go_on(_):
            await data_svc.remove('agents', match=dict(paw=stored_agent.paw))
            if not still_listed:
                op.agents = []
            op.state = op.states[next_state]

        with mocker.patch('asyncio.sleep', side_effect=delete_agent_and_go_on):
            test_link = make_test_link(9876, stored_agent.paw)
            assert await op.apply(test_link) is None
            await op.wait_for_links_completion([None, test_link.id])
        assert not op.chain
        assert op.state == op.states[next_state], 'the one link to run was used up by a link that was not added'

    @pytest.mark.parametrize('state, state_afterwards', [('RUNNING', 'RUNNING'), ('RUN_ONE_LINK', 'PAUSED')])
    @pytest.mark.parametrize('trusted, listed', [(True, True), (False, True), (True, False)])
    async def test_apply_adds_link_of_agent_on_the_server(self, trusted, listed, state, state_afterwards, make_test_link,
                                                          stored_agent, data_svc, fire_event_mock):
        """A user can add a link for an agent that is silent, or that is not part of the operation."""
        stored_agent.trusted = trusted
        op = Operation(name='test', agents=[stored_agent] if listed else [])
        op.state = op.states[state]
        test_link = make_test_link(9876, stored_agent.paw)
        assert await op.apply(test_link) == test_link.id
        assert op.chain == [test_link]
        assert op.state == op.states[state_afterwards]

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

    async def test_report_with_empty_agents_and_chain_links(
            self, operation_adversary, executor, ability, operation_link,
            encoded_command, parse_datestring, file_svc, data_svc, knowledge_svc, fire_event_mock):
        """report() should succeed when self.agents is empty but self.chain has links (deleted agents)."""
        from app.objects.c_planner import Planner
        from app.objects.c_objective import Objective

        op = Operation(name='deleted-agent-test', agents=[], adversary=operation_adversary)
        op.set_start_details()
        op.planner = Planner(planner_id='tp', name='test_planner', module='test', params=None)
        op.objective = Objective(id='obj1', name='test objective')

        exe = executor(name='psh', platform='windows', command='whoami')
        ab = ability(ability_id='del123', tactic='discovery', technique_id='T0000',
                     technique_name='test technique', name='test ability',
                     description='test desc', executors=[exe])

        link1 = operation_link(
            command=encoded_command('whoami'), plaintext_command=encoded_command('whoami'),
            paw='deleted-paw-1', ability=ab, executor=exe, status=0, host='HOST1', pid=1,
            decide=parse_datestring(LINK1_DECIDE_TIME),
        )
        op.chain = [link1]

        report = await op.report(file_svc, data_svc, output=False)
        assert report is not None
        assert report['host_group'] == [{'paw': 'deleted-paw-1'}]
        assert 'deleted-paw-1' in report['steps']
        assert len(report['steps']['deleted-paw-1']['steps']) == 1

    async def test_report_with_partial_deleted_agents(
            self, operation_agent, operation_adversary, executor, ability, operation_link,
            encoded_command, parse_datestring, file_svc, data_svc, knowledge_svc, fire_event_mock):
        """report() should include steps from both present agents and deleted agents."""
        from app.objects.c_planner import Planner
        from app.objects.c_objective import Objective

        op = Operation(name='partial-delete-test', agents=[operation_agent], adversary=operation_adversary)
        op.set_start_details()
        op.planner = Planner(planner_id='tp', name='test_planner', module='test', params=None)
        op.objective = Objective(id='obj2', name='test objective')

        exe = executor(name='psh', platform='windows', command='whoami')
        ab = ability(ability_id='pd123', tactic='discovery', technique_id='T0000',
                     technique_name='test technique', name='test ability',
                     description='test desc', executors=[exe])

        known_link = operation_link(
            command=encoded_command('whoami'), plaintext_command=encoded_command('whoami'),
            paw=operation_agent.paw, ability=ab, executor=exe, status=0,
            host=operation_agent.host, pid=1,
            decide=parse_datestring(LINK1_DECIDE_TIME),
        )
        deleted_paw = 'deleted-agent-paw'
        deleted_link = operation_link(
            command=encoded_command('hostname'), plaintext_command=encoded_command('hostname'),
            paw=deleted_paw, ability=ab, executor=exe, status=0, host='GONE', pid=2,
            decide=parse_datestring(LINK2_DECIDE_TIME),
        )
        op.chain = [known_link, deleted_link]

        report = await op.report(file_svc, data_svc, output=False)
        assert report is not None
        assert operation_agent.paw in report['steps']
        assert deleted_paw in report['steps']
        assert len(report['steps'][operation_agent.paw]['steps']) == 1
        assert len(report['steps'][deleted_paw]['steps']) == 1
        assert report['host_group'] == [operation_agent.display, {'paw': deleted_paw}]

    async def test_report_order_is_stable(self, make_test_link, operation_agent, test_agent, operation_adversary,
                                          file_svc, data_svc, knowledge_svc, fire_event_mock):
        """The report lists current agents in operation order, then deleted ones in chain order."""
        op = Operation(name='report-order-test', agents=[operation_agent, test_agent], adversary=operation_adversary,
                       planner=Planner(planner_id='tp', name='test_planner', module='test', params=None))
        op.set_start_details()
        op.objective = Objective(id='obj3', name='test objective')
        deleted_paws = ['gone-c', 'gone-a', 'gone-d', 'gone-b', 'gone-e']
        chain_paws = [deleted_paws[0], test_agent.paw, *deleted_paws[1:], operation_agent.paw, deleted_paws[0]]
        op.chain = [make_test_link(i, paw) for i, paw in enumerate(chain_paws)]

        report = await op.report(file_svc, data_svc)
        expected = [operation_agent.paw, test_agent.paw, *deleted_paws]
        assert [host['paw'] for host in report['host_group']] == expected
        assert list(report['steps']) == expected

    @pytest.mark.usefixtures('stored_agent')
    @pytest.mark.parametrize('calls_again', [False, True])
    @pytest.mark.parametrize('deleted_while_waiting', [False, True])
    @pytest.mark.parametrize('tested_class, fewest_methods', [(Operation, 40), (PlanningService, 15)])
    async def test_every_method_works_with_a_deleted_agent(
            self, tested_class, fewest_methods, deleted_while_waiting, calls_again, operation_agent, test_agent, operation_adversary,
            ability, executor, test_ability, make_test_link, agent_config, data_svc, knowledge_svc, planning_svc, obfuscator,
            fake_event_svc):
        """No method that runs an operation may fail, or loop without a limit, because an agent was deleted.

        The methods are read from the classes, so a new one is checked without a change here.
        """
        next_ability = ability(ability_id='not-run-yet', name='not run yet', buckets=['discovery'],
                               executors=[executor(name='psh', platform='windows', command='whoami')])
        await data_svc.store(next_ability)
        operation_adversary.atomic_ordering = [next_ability.ability_id]
        await data_svc.store(Objective(id='default', name='default', goals=[Goal()]))
        services = dict(data_svc=data_svc, event_svc=fake_event_svc, planning_svc=planning_svc,
                        file_svc=mock.MagicMock(spec=FileSvc), rest_svc=mock.MagicMock(spec=RestService))
        services['file_svc'].read_result_file.return_value = BaseWorld.encode_string('{}')

        def make_operation():
            op = Operation(name='test', agents=[operation_agent, test_agent], adversary=operation_adversary,
                           planner=Planner(name='atomic', module='app.planners.atomic'), source=Source(name='test'))
            op.set_start_details()
            op.objective = Objective(id='obj', name='test', goals=[Goal()])
            op.chain = [make_test_link(i, paw) for i, paw in enumerate([operation_agent.paw, operation_agent.paw, test_agent.paw])]
            op.chain[0].finish = op.chain[2].finish = MOCK_LINK_FINISH_TIME
            return op

        async def error_when_called(name):
            await data_svc.remove('agents', match=dict(paw=operation_agent.paw))
            operation_agent.trusted = True
            await data_svc.store(operation_agent)
            op = make_operation()
            running_link = op.chain[1]
            running_link.collect = datetime.now(timezone.utc)

            async def delete_agent(_=None):
                if operation_agent in await data_svc.locate('agents'):
                    await data_svc.remove('agents', match=dict(paw=operation_agent.paw))
                    if calls_again:
                        new_agent = Agent(paw=operation_agent.paw, platform=operation_agent.platform, executors=operation_agent.executors)
                        op.agents = [await data_svc.store(new_agent), test_agent]
                    return
                # an agent that called again finishes every link that it can still get
                new_links = [link for link in op.chain if link is not running_link and not link.finish]
                if not calls_again or not new_links:
                    raise asyncio.TimeoutError('still waiting for a deleted agent')
                for link in new_links:
                    link.finish = MOCK_LINK_FINISH_TIME

            if not deleted_while_waiting:
                op.agents = [test_agent]
                await delete_agent()
            try:
                with mock.patch('asyncio.sleep', side_effect=delete_agent), processor_time_limit(5):
                    await call_method(op if tested_class is Operation else planning_svc, name, op, running_link, operation_agent, services,
                                      abilities=[next_ability])
            except Exception as error:
                return repr(error)

        methods = [name for name, _ in inspect.getmembers(tested_class, inspect.isroutine)
                   if name in vars(tested_class) and name != '__init__']
        assert len(methods) > fewest_methods, 'too few methods found, so this test proves little'
        with mock.patch.dict(BaseWorld._app_configuration, main=dict(reports_dir='/tmp'), agents=agent_config):
            errors = {name: error for name in methods if (error := await error_when_called(name))}
            assert not errors
            operation_agent.trusted = True
            with mock.patch('asyncio.sleep', side_effect=asyncio.TimeoutError), processor_time_limit(5):
                assert await planning_svc.get_links(make_operation(), agent=operation_agent), 'no links, so every loop would end anyway'

    @pytest.mark.parametrize('another_joins', [False, True])
    @pytest.mark.parametrize('slower_agent_first', [False, True])
    @pytest.mark.parametrize('calls_after', [0, 40, None])
    @pytest.mark.parametrize('tested_class, fewest_waits', [(Operation, 8), (PlanningService, 3)])
    async def test_every_wait_goes_on_for_an_agent_that_calls_again(
            self, tested_class, fewest_waits, calls_after, slower_agent_first, another_joins, agent, ability, executor, call_server, data_svc,
            knowledge_svc, planning_svc):
        """
        An agent is deleted while the operation waits, and another agent can join before the deleted one calls again. Whatever
        the deleted agent can still finish after that is waited for, and no wait goes on without a time limit. It gets no cleanup
        for the commands that it had collected before.

        A method that waits is one that sleeps when nobody is deleted. All methods are tried, so a new one is checked
        without a change here.
        """
        abilities = [ability(ability_id=f'wait-{name}', name=name, buckets=['discovery'], executors=[
            executor(name='psh', platform='windows', command=f'do {name}', cleanup=f'undo {name}')]) for name in ('done', 'running', 'open', 'next')]
        for each in abilities:
            await data_svc.store(each)
        await data_svc.store(Objective(id='default', name='default', goals=[Goal()]))
        services = dict(data_svc=data_svc, event_svc=BaseService.get_service('event_svc'), planning_svc=planning_svc,
                        file_svc=mock.MagicMock(spec=FileSvc), rest_svc=mock.MagicMock(spec=RestService))

        async def try_method(name, is_deleted):
            """Run one method, and return how long it took, the state of the operation then, and which commands were finished."""
            def make_agent(paw, platform='windows'):
                return agent(paw=paw, group='waits', platform=platform, executors=['psh'], sleep_min=1, sleep_max=1, watchdog=0)

            agents = [await data_svc.store(make_agent(paw)) for paw in (['slower', 'deleted'] if slower_agent_first else ['deleted'])]
            op = await data_svc.store(Operation(
                name='test', agents=agents, group='waits', adversary=Adversary(adversary_id='waits', name='waits', atomic_ordering=['wait-next']),
                planner=Planner(name='atomic', module='app.planners.atomic'), source=Source(name='test')))
            op.set_start_details()
            op.objective = Objective(id='obj', name='test', goals=[Goal()])

            def make_link(member, of_ability):
                return Link(command='', paw=member.paw, ability=of_ability, executor=next(of_ability.executors), id=str(uuid.uuid4()))

            async def go_on(now):
                if now >= 15 and op.state == op.states['PAUSED']:
                    op.state = op.states['RUNNING']

            async def delete():
                await data_svc.remove('agents', match=dict(paw='deleted'))
                if another_joins:
                    # no command fits its platform, so the operation does not take longer because of it
                    await call_server(make_agent('joins', platform='linux'))
                    assert 'joins' in [member.paw for member in op.agents]

            pretend_agents = [PretendAgent(member, call_server, delete if is_deleted and member.paw == 'deleted' else None, calls_after,
                                           command_takes=120 if member.paw == 'slower' else 20) for member in agents]
            done, running, not_collected, _ = abilities
            op.chain = [make_link(member, each) for each in (done, running) for member in agents]
            for link in op.chain[:len(agents)]:
                link.finish = MOCK_LINK_FINISH_TIME
            for pretend_agent in pretend_agents:
                await pretend_agent.act()
            op.chain[:0] = [make_link(member, not_collected) for member in agents]  # first, so the agent is deleted while they are waited for
            op.state = op.states['PAUSED']
            clock = FakeClock(go_on, *[pretend_agent.act for pretend_agent in pretend_agents])
            with clock.running(), contextlib.suppress(asyncio.TimeoutError):
                await call_method(op if tested_class is Operation else planning_svc, name, op, make_link(agents[-1], done), agents[-1], services,
                                  abilities=abilities, link_ids=[link.id for link in op.chain], cleanup_link_count=len(op.chain))
            await data_svc.remove('operations', match=dict(id=op.id))
            await data_svc.remove('agents', match=dict(group='waits'))
            if is_deleted:
                assert not {'undo done', 'undo running'} & set(pretend_agents[-1].got), f'{name} lets a deleted agent clean up what it had collected'
            return clock.now, op.state, {(link.paw, link.ability.name, link.cleanup) for link in op.chain if link.finish}

        def can_finish(paw, name, cleanup):
            if paw == 'slower':
                return True
            if name == 'running' or cleanup:
                return False  # the result can get lost, and cleanup that was planned before the deletion is given up
            return calls_after == 0  # a command is waited for only until the next look

        waits, missed = 0, {}
        with mock.patch.dict(BaseWorld._app_configuration, main=dict(reports_dir='/tmp')):
            for name, method in vars(tested_class).items():
                if not inspect.iscoroutinefunction(method):
                    continue
                duration, _, finished = await try_method(name, is_deleted=False)
                assert duration < FakeClock.TOO_LONG, f'{name} does not even end when no agent is deleted'
                if not duration:
                    continue
                waits += 1
                duration, state, finished_with_deletion = await try_method(name, is_deleted=True)
                assert duration < FakeClock.TOO_LONG, f'{name} waits for a deleted agent without a time limit'
                assert calls_after is None or state != Operation.States.OUT_OF_TIME.value, f'{name} waits for a command that nobody can finish'
                if not_finished := {link for link in finished - finished_with_deletion if can_finish(*link)}:
                    missed[name] = not_finished
        assert waits >= fewest_waits, 'too few methods that wait, so this test proves little'
        assert not missed, 'commands that an agent could still finish were not waited for'

    async def test_init_source_seeds_relationship_with_resolved_facts(self, knowledge_svc, fire_event_mock, adversary):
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

    async def test_save_new_source_keeps_seed_source_with_same_name(self, adversary):
        """An operation may have the same name as the source it was started with. That source must not be overwritten."""
        seed = Source(id='seed-id', name='lab', facts=[Fact(trait='seed.one', value='keep')])
        op = Operation(name='lab', agents=[], adversary=adversary, source=seed)
        data_svc, rest_svc = AsyncMock(), AsyncMock()
        data_svc.locate.return_value = [seed]
        await op._save_new_source(dict(data_svc=data_svc, rest_svc=rest_svc))
        assert rest_svc.persist_source.call_args.args[1]['id'] != 'seed-id'

    async def test_save_new_source_reuses_learned_source(self, adversary):
        """Running an operation again still updates the source that the first run saved (#3261)."""
        seed = Source(id='seed-id', name='basic', facts=[])
        learned = Source(id='learned-id', name='lab', facts=[])
        op = Operation(name='lab', agents=[], adversary=adversary, source=seed)
        data_svc, rest_svc = AsyncMock(), AsyncMock()
        data_svc.locate.return_value = [learned]
        await op._save_new_source(dict(data_svc=data_svc, rest_svc=rest_svc))
        assert rest_svc.persist_source.call_args.args[1]['id'] == 'learned-id'
