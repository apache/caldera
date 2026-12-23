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
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import marshmallow as ma
import pytest

from app.api.v2.schemas.operation_steps_schemas import OperationStepsSchema
from app.objects.c_ability import Ability
from app.objects.c_adversary import Adversary
from app.objects.c_agent import Agent
from app.objects.c_obfuscator import Obfuscator
from app.objects.c_objective import Objective
from app.objects.c_operation import Operation
from app.objects.c_planner import Planner
from app.objects.c_source import Source
from app.objects.secondclass.c_executor import Executor
from app.objects.secondclass.c_fact import Fact, OriginType
from app.objects.secondclass.c_goal import Goal
from app.objects.secondclass.c_link import Link
from app.objects.secondclass.c_relationship import Relationship
from app.objects.secondclass.c_requirement import Requirement
from app.objects.secondclass.c_rule import Rule
from app.utility.base_service import BaseService
from app.utility.rule_set import RuleAction

# The web interface tests its results page with a copy of this file. Run this test with UPDATE_EXAMPLES=1 to write it.
EXAMPLES = Path(__file__).with_name('operation_results_examples.json')
WEB = Path(__file__).parents[3] / 'plugins' / 'magma'
WEB_COPY = WEB / 'src' / 'tests' / 'fixtures' / 'operationResultsExamples.json'

# Objects that have an answer of their own. Of these, the example of an operation holds only what tells which one it is.
PARTS = dict(host_group=['paw', 'host', 'platform'], ability=['ability_id', 'name', 'tactic', 'technique_id', 'technique_name'],
             executor=['name', 'platform', 'cleanup'], planner=['id', 'name'])

DANA, KEY = ('dana', 'account'), ('red', 'api_key')


class Clock(datetime):
    """The time stands still until a test moves it, so that every run gives the same answers."""

    moment = None

    @classmethod
    def now(cls, tz=None):
        return cls.moment

    @classmethod
    def advance(cls, seconds=60):
        cls.moment += timedelta(seconds=seconds)


@pytest.fixture
def clock(api_v2_client, monkeypatch):
    Clock.moment = datetime(2026, 1, 1, 9, 0, tzinfo=timezone.utc)
    modules = [module for name, module in sys.modules.items() if name.startswith('app.') and getattr(module, 'datetime', None) is datetime]
    assert len(modules) > 5
    for module in modules:
        monkeypatch.setattr(module, 'datetime', Clock)


@pytest.fixture
async def make(api_v2_client, clock, fire_event_mock, monkeypatch):
    """Returns a function that starts an operation with a profile of the given steps."""

    class NeverMet:
        async def enforce(self, link, operation):
            return False

    async def load_never_met(*_):
        return NeverMet()

    data_svc = BaseService.get_service('data_svc')
    monkeypatch.setattr(BaseService.get_service('planning_svc'), 'load_module', load_never_met)
    await data_svc.store(Obfuscator(name='plain-text', description='', module='app.obfuscators.plain_text'))
    find, read = dict(command='hostname'), dict(command='cat #{file.name}')
    write = dict(command='touch #{file.name}', cleanup='rm #{file.name}')
    for ability_id, spec, options in [
            ('find', find, {}), ('read', read, {}), ('write', write, {}), ('once', write, dict(singleton=True)),
            ('empty', dict(command=None), {}), ('admin', find, dict(privilege='Elevated')), ('late', find, {}),
            ('windows', dict(find, platform='windows'), {}),
            ('guarded', read, dict(requirements=[Requirement(module='never.met', relationship_match=[{}])]))]:
        await data_svc.store(Ability(
            ability_id=ability_id, name='Example: %s' % ability_id, tactic='discovery', technique_id='T1083',
            technique_name='File and Directory Discovery', executors=[Executor(**dict(dict(name='sh', platform='linux'), **spec))], **options))

    async def start(name, steps, facts=(), rules=(), objective=None, computers=1):
        agents = [Agent(paw='%s-%d' % (name, number), host='lab-ws-%d' % number, platform='linux', executors=['sh'], pid=1)
                  for number in range(1, computers + 1)]
        for agent in agents:
            await data_svc.store(agent)
        source = await store_source(name, facts, rules)
        operation = Operation(name=name, id='operation-%s' % name, agents=agents, source=Source.load(Source.schema.dump(source)),
                              adversary=Adversary(adversary_id='profile-%s' % name, name=name, atomic_ordering=steps),
                              planner=Planner(name='atomic', planner_id='atomic', description=''), access=BaseService.Access.RED)
        operation.objective = objective or Objective(id='default', name='default', goals=[Goal()])
        operation.set_start_details()
        await operation._init_source()
        operation.steps_at_start = await operation._describe_steps(data_svc)
        return await data_svc.store(operation)
    return start


async def store_source(name, facts, rules=()):
    """Store a fact source the way the API does, from text."""
    source = Source.load(dict(id='source-%s' % name, name='source', facts=[dict(trait=trait, value=value) for trait, value in facts]))
    source.rules = list(rules)
    return await BaseService.get_service('data_svc').store(source)


def step(ability_id, step_id, value, group=None):
    metadata = dict(step_id=step_id, executor_facts=dict(linux=[dict(trait='file.name', value=value)]))
    return dict(ability_id=ability_id, metadata=dict(metadata, group=group) if group else metadata)


async def plan(operation, leave_out=()):
    """The planner gives a command to every step that can have one and that has none yet."""
    Clock.advance()
    links = [link for link in await BaseService.get_service('planning_svc').get_links(operation)
             if (link.step_id or link.ability.ability_id) not in leave_out]
    for link in links:
        link.id = 'command-%d' % (len(operation.chain) + 1)
        operation.add_link(link)
    return links


def collect(link):
    Clock.advance()
    link.collect = Clock.now()


def answer(link, status=0, exit_code='0'):
    collect(link)
    Clock.advance()
    link.agent_reported_time = link.collect
    link.set_result(status, exit_code)
    link.finish = link.get_current_timestamp()


def clean(operation, link, status=None):
    cleanup = Link(command=link.command, plaintext_command=link.command, paw=link.paw, host=link.host, ability=link.ability,
                   executor=link.executor, cleanup=1, id='cleanup-of-%s' % link.id, step_id=link.step_id)
    cleanup.cleans = [link.id]
    operation.add_link(cleanup)
    if status is None:
        collect(cleanup)
    else:
        answer(cleanup, status, str(status))


async def with_a_result_for_every_step(make):
    """An operation that has ended, and whose commands went every way that a command can go."""
    ways = ['worked', 'failed', 'failed-without-code', 'parser', 'timed-out', 'no-answer', 'agent-lost', 'agent-gone', 'not-taken',
            'not-approved', 'not-read', 'discarded', 'discarded-late', 'too-visible']
    operation = await make('ended', [
        'find', 'read', *(step('write', way, '/tmp/%s' % way, 'files') for way in ways), step('read', 'own', '/tmp/own'),
        'no-such-ability', 'windows', 'admin', 'empty', step('guarded', 'guarded', '/tmp/guarded'), 'late'],
        facts=[('file.name', '/tmp/given')])
    operation.autonomous = 0
    find, = await plan(operation, leave_out=['read', *ways, 'own', 'late'])
    find.change_status(find.states['EXECUTE'], DANA)
    answer(find)
    await find.create_relationships([Relationship(source=Fact('file.name', '/tmp/found'))], operation)
    knowledge_svc = BaseService.get_service('knowledge_svc')
    await knowledge_svc.add_fact(Fact('file.name', '/tmp/typed', source=operation.id, origin_type=OriginType.USER))
    await knowledge_svc.add_fact(Fact('file.name', '/tmp/old', source=operation.id))
    await store_source(operation.name, [('file.name', '/tmp/given'), ('file.name', '/tmp/later')])
    links = {link.step_id or link.used[0].value: link for link in await plan(operation, leave_out=['find', 'late'])}
    for name, link in links.items():
        if name == 'not-approved':
            continue
        link.change_status(link.states['DISCARD' if name == 'discarded' else 'EXECUTE'], KEY if name == 'discarded' else DANA)
        if name not in ways or name in ('worked', 'parser'):
            answer(link)
    links['parser'].status, links['parser'].fail_reason = links['parser'].states['ERROR'], 'parser'
    answer(links['failed'], 1, '2')
    answer(links['failed-without-code'], 1, '')
    answer(links['timed-out'], 124, '-1')
    collect(links['no-answer'])
    collect(links['not-read'])
    links['not-read'].set_result(0, '0')
    collect(links['discarded-late'])
    links['discarded-late'].change_status(links['discarded-late'].states['DISCARD'], DANA)
    collect(links['agent-lost'])
    for name in ('agent-lost', 'agent-gone'):
        links[name].set_agent_lost()
        links[name].status = links[name].states['UNTRUSTED']
    links['too-visible'].status = links['too-visible'].states['HIGH_VIZ']
    for name, status in (('worked', 0), ('failed', 1), ('timed-out', 124), ('no-answer', None)):
        clean(operation, links[name], status)
    find.add_detection(dict(state='detected', note='Alert after two minutes', evidence=['ALERT-1', 'ALERT-2']), DANA)
    for state in ('unknown', 'detected', 'not_detected', 'not_detected'):
        links['worked'].add_detection(dict(state=state, note='', evidence=['LOG-1']), KEY)
    links['failed'].add_detection(dict(state='unknown', note='Asked the monitoring team', evidence=[]), DANA)
    operation.state = operation.states['FINISHED']
    await operation._note_steps_left_out(None)
    operation.finish = operation.get_current_timestamp()
    return operation


async def that_still_runs(make):
    """Commands in every stage before their result, and an agent that stopped answering."""
    operation = await make('running', ['find', *(step('write', name, '/tmp/%s' % name) for name in ('works', 'runs', 'queued', 'waits')), 'late'],
                           computers=2)
    operation.autonomous = 0
    operation.agents[1].trusted = False
    links = {link.step_id: link for link in await plan(operation, leave_out=['late'])}
    for name in (None, 'works', 'runs', 'queued'):
        links[name].change_status(links[name].states['EXECUTE'], DANA)
    answer(links[None])
    answer(links['works'])
    clean(operation, links['works'])
    collect(links['runs'])
    return operation


async def with_limits(make):
    """An operation that its objective stopped after one step."""
    objective = Objective(id='limited', name='limited', description='Read one file', limits=dict(max_steps=1, max_minutes=60),
                          goals=[Goal('file.name', '', 1, '*'), Goal('host.user.name', 'admin', 2)])
    operation = await make('limited', ['once', 'find', 'late'], facts=[('file.name', '/tmp/given')], objective=objective, computers=2)
    links = await plan(operation, leave_out=['find', 'late'])
    answer(links[0])
    await links[0].create_relationships([Relationship(source=Fact('file.name', '/tmp/found'))], operation)
    for link in await plan(operation, leave_out=['once', 'late']):
        assert not operation.allows_link(link)
    await operation._note_steps_left_out(None)
    await operation._is_objective_completed()
    operation.stopped_because = operation.limit_reached()
    operation.state = operation.states['FINISHED']
    operation.finish = operation.get_current_timestamp()
    return operation


async def with_blocked_values(make):
    """No value for one step, and only a value that a rule forbids for the other. Then the time ran out."""
    operation = await make('blocked', ['read', step('write', 'own', '/tmp/forbidden')],
                           rules=[Rule(action=RuleAction.DENY, trait='file.name', match='/tmp/forbidden')])
    assert await plan(operation) == []
    operation.state = operation.states['OUT_OF_TIME']
    operation.finish = operation.get_current_timestamp()
    return operation


async def of_an_older_version(make):
    """It has no record of its steps, of the reasons, or of the step and the clean-up of a command."""
    operation = await make('older', ['find', 'write', step('write', 'again', '/tmp/again'), 'read', 'late', 'no-such-ability'],
                           facts=[('host.user.name', 'admin')])
    for link in await plan(operation, leave_out=['late']):
        answer(link)
        if link.executor.cleanup:
            clean(operation, link, 0)
    typed = Ability(ability_id='typed', name='Manual Command', tactic='auto-generated', technique_id='auto-generated',
                    technique_name='auto-generated', executors=[Executor(name='sh', platform='linux', command='id')])
    link = Link(command='', plaintext_command='', paw='older-1', host='lab-ws-1', ability=typed, executor=typed.executors, id='typed')
    link.executor = next(iter(typed.executors))
    answer(link)
    operation.add_link(link)
    for link in operation.chain:
        for name in ('step_id', 'step_facts', 'cleans', 'detections', 'decision', 'exit_code', 'fail_reason'):
            link.__dict__.pop(name, None)
    del operation.steps_at_start, operation.step_notes
    operation.state = operation.states['FINISHED']
    operation.finish = operation.get_current_timestamp()
    return operation


@pytest.fixture
async def examples(api_v2_client, api_cookies, make):
    """What the web interface gets for each operation: the operation itself and its steps."""
    answers = {}
    for story in (with_a_result_for_every_step, that_still_runs, with_limits, with_blocked_values, of_an_older_version):
        operation = await story(make)
        url = '/api/v2/operations/%s' % operation.id
        answers[operation.name] = dict(operation=shorten(await (await api_v2_client.get(url, cookies=api_cookies)).json()),
                                       steps=await (await api_v2_client.get(url + '/steps', cookies=api_cookies)).json())
    return answers


def shorten(entry, fields=None):
    if isinstance(entry, dict):
        return {name: shorten(value, PARTS.get(name)) for name, value in entry.items() if fields is None or name in fields}
    return [shorten(value, fields) for value in entry] if isinstance(entry, list) else entry


def fields_of(schema, path=''):
    """Every field that the schema describes, with its place."""
    for name, field in schema.fields.items():
        yield '%s.%s' % (path, name), field
        inner = getattr(field, 'inner', field)
        if isinstance(inner, ma.fields.Nested):
            yield from fields_of(inner.schema, '%s.%s' % (path, name))


def values_of(entry, path=''):
    """Every value of an answer with its place. The entries of a list have the same place."""
    if isinstance(entry, dict):
        for name, value in entry.items():
            yield from values_of(value, '%s.%s' % (path, name))
    elif isinstance(entry, list):
        for value in entry:
            yield from values_of(value, path)
    else:
        yield path, entry


class TestExamplesForTheWebInterface:

    async def test_the_answers_are_the_ones_in_the_file(self, examples):
        """A field that is renamed, missing or new changes the answers. Then the web interface may have to change as well."""
        if os.environ.get('UPDATE_EXAMPLES'):
            for path in [EXAMPLES] + ([WEB_COPY] if WEB_COPY.parent.is_dir() else []):
                path.write_text(json.dumps(examples, indent=1, sort_keys=True) + '\n')
        stored = json.loads(EXAMPLES.read_text())
        fields, stored_fields = ({path for path, _ in values_of(answers)} for answers in (examples, stored))
        advice = 'Run this test with UPDATE_EXAMPLES=1, give magma the new file and run the tests of magma'
        assert (sorted(fields - stored_fields), sorted(stored_fields - fields)) == ([], []), advice
        assert examples == stored, advice

    async def test_every_field_and_word_of_the_api_has_an_example(self, examples):
        """The fields and their words come from the schemas, so a new state or reason fails here until an example shows it."""
        shown, described, words = {}, {}, {}
        for example in examples.values():
            for path, value in values_of(example['steps']):
                # A command that belongs to no step is described like the others
                for place in (path, path.replace('.steps.runs', '.other_runs')):
                    shown.setdefault(place, set()).add(value)
        for path, field in fields_of(OperationStepsSchema()):
            described[path] = field
            for choices in [set(rule.choices) for rule in field.validators if isinstance(rule, ma.validate.OneOf)]:
                words[path] = choices | {None} if field.allow_none else choices
        assert len(described) >= 70 and sum(map(len, words.values())) >= 80, 'The fields were not found'
        free = tuple(path + '.' for path, field in described.items() if isinstance(field, ma.fields.Dict))
        assert {path for path in shown if not path.startswith(free)} - set(described) == set(), 'not described'
        single = {path for path, field in described.items() if not isinstance(getattr(field, 'inner', field), (ma.fields.Nested, ma.fields.Dict))}
        assert single - set(shown) == set(), 'no example'
        assert {path: choices - shown[path] for path, choices in words.items() if choices - shown[path]} == {}

    def test_the_web_interface_has_the_same_examples(self):
        if not (WEB / 'src' / 'utils' / 'operationResults.js').is_file():
            pytest.skip('This checkout has no magma with a results page')
        assert json.loads(WEB_COPY.read_text()) == json.loads(EXAMPLES.read_text()), 'Copy the file of core to magma and run its tests'
