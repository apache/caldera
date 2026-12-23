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

"""A step of a profile gives an agent a command, or the operation has a reason for it, in a word that the API describes.

Varied are every field of an ability, of its command and of the step, every field that an agent can be given, and every
setting of an operation that is a text, a number or a switch, one at a time. All of them come from the schemas, and the fields
with a list of words from the schema of the steps report. A new one is tested without a change here, except that a new field with words needs a
line in the first test, which tells where the code writes them.
"""

import ast
import inspect
from pathlib import Path
from unittest import mock

import marshmallow as ma
import pytest

from app.api.v2.schemas.operation_steps_schemas import DetectionCountsSchema, OperationStepsSchema
from app.objects.c_ability import Ability, AbilitySchema
from app.objects.c_adversary import STEP_PLATFORMS, Adversary, StepMetadataSchema
from app.objects.c_agent import Agent, AgentSchema
from app.objects.c_obfuscator import Obfuscator
from app.objects.c_objective import Objective
from app.objects.c_operation import Operation, OperationSchema
from app.objects.c_planner import Planner
from app.objects.c_source import Source
from app.objects.secondclass.c_executor import ExecutorSchema
from app.objects.secondclass.c_goal import Goal

APP = Path(__file__).parents[2] / 'app'
TREES = [ast.parse(path.read_text()) for path in sorted(APP.rglob('*.py'))]
FUNCTIONS = [node for tree in TREES for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))]

# Valid values for the fields that need one of their own.
EXAMPLES = dict(privilege='Elevated', platform='linux', requirements=[dict(module='never.met', relationship_match=[{}])],
                server='http://own:1', upstream_dest='http://own:1', jitter='0/0',
                executor_facts=dict(linux=[dict(trait='file.name', value='own')]))
OBFUSCATORS = sorted(path.stem for path in (APP / 'obfuscators').glob('*.py') if path.stem != '__init__')
# The settings of an operation that take a word out of a list.
CHOICES = dict(obfuscator=OBFUSCATORS, state=Operation.get_states())


def described_words(schema: ma.Schema) -> dict[str, set[str]]:
    """The fields of the steps report that take a word out of a list, at any depth, by the schema that has them."""
    found = {}
    for name, field in schema.fields.items():
        field = getattr(field, 'inner', field)
        words = {word for check in field.validators if isinstance(check, ma.validate.OneOf) for word in check.choices}
        if words:
            found['%s.%s' % (type(schema).__name__, name)] = words
        if isinstance(field, ma.fields.Nested):
            found.update(described_words(field.schema))
    return found


WORDS = described_words(OperationStepsSchema())
CODES = WORDS['StepWithoutRunSchema.code']


def texts(node: ast.AST) -> set[str]:
    """The texts that an expression can have as its value."""
    if isinstance(node, ast.IfExp):
        return texts(node.body) | texts(node.orelse)
    if isinstance(node, ast.BoolOp):
        return set().union(*map(texts, node.values))
    if isinstance(node, ast.Dict):
        return set().union(*map(texts, node.values))
    return {node.value} if isinstance(node, ast.Constant) and isinstance(node.value, str) else set()


def called(node: ast.AST) -> str:
    return getattr(node.func, 'attr', getattr(node.func, 'id', '')) if isinstance(node, ast.Call) else ''


def set_to(name: str, nodes=TREES) -> set[str]:
    """The texts that the code gives a variable, an attribute, a keyword or a key with this name."""
    found = set()
    for node in (node for tree in nodes for node in ast.walk(tree)):
        if isinstance(node, ast.keyword) and node.arg == name:
            found |= texts(node.value)
        for target in node.targets if isinstance(node, ast.Assign) else ():
            pairs = zip(target.elts, node.value.elts) if isinstance(target, ast.Tuple) and isinstance(node.value, ast.Tuple) else \
                [(target, node.value)]
            found |= {text for place, value in pairs for text in texts(value)
                      if name in (getattr(place, 'id', ''), getattr(place, 'attr', ''), *(texts(place.slice) if isinstance(place, ast.Subscript) else ()))}
    return found


def codes_of_notes() -> set[str]:
    """The texts that the code passes to a function that takes a `code` and its `text`, also through a function that returns
    both, or in the list `notes`."""
    places = {function.name: [arg.arg for arg in function.args.args if arg.arg != 'self'].index('code') for function in FUNCTIONS
              if {'code', 'text'} <= {arg.arg for arg in function.args.args}}
    assert len(places) >= 2, places
    found, sources = set(), set()
    for node in (node for tree in TREES for node in ast.walk(tree)):
        for argument in node.args[places[called(node)]:places[called(node)] + 1] if called(node) in places else ():
            found |= texts(argument)
            sources |= {called(argument.value)} if isinstance(argument, ast.Starred) else set()
        if isinstance(node, (ast.Assign, ast.AugAssign)) and 'notes' in ast.unparse(getattr(node, 'target', None) or node.targets[0]):
            found |= {text for part in ast.walk(node.value) if isinstance(part, ast.Tuple) and len(part.elts) == 5 for text in texts(part.elts[3])}
    returned = [node.value for function in FUNCTIONS if function.name in sources for node in ast.walk(function) if isinstance(node, ast.Return)]
    return found | {text for value in returned if isinstance(value, ast.Tuple) for text in texts(value.elts[0])}


def in_function(name: str) -> list[ast.AST]:
    return [function for function in FUNCTIONS if function.name == name]


def returned_by(name: str) -> set[str]:
    return {text for function in in_function(name) for node in ast.walk(function) if isinstance(node, ast.Return) and node.value
            for text in texts(node.value)}


class TestWords:

    def test_every_word_of_the_report_is_described(self):
        """And no word is described that the code does not use."""
        written = {
            'StepWithoutRunSchema.code': codes_of_notes() | set_to('code', [function for function in FUNCTIONS if set_to('text', [function])]) | set_to('codes'),
            'RunResultSchema.reason': set_to('fail_reason') | set_to('why_skipped'),
            'RunResultSchema.state': returned_by('result_state') | set_to('results', in_function('result_state')),
            'RunCleanupSchema.state': set_to('state', in_function('_describe_cleanup')),
            'UsedValueSchema.from': set_to('origin', in_function('_describe_value')) | set_to('origins', in_function('_describe_value')),
            'OperationStepSchema.step_known': set_to('step_known'),
            'DecisionSchema.state': set_to('state', in_function('change_status')),
            'DetectionSchema.state': set(DetectionCountsSchema().fields),  # A user chooses it; the report counts each word.
        }
        assert set(written) == set(WORDS)
        assert {name: words ^ WORDS[name] for name, words in written.items() if words != WORDS[name]} == {}
        assert sum(map(len, written.values())) >= 48

    def test_every_state_of_a_command_was_thought_of(self):
        """A state that the code of the words does not name is shown as a command that waits for its agent."""
        states = next(node for function in in_function('states') for node in ast.walk(function) if called(node) == 'dict' and node.keywords)
        named = {node.slice.value for function in in_function('result_state') for node in ast.walk(function) if isinstance(node, ast.Subscript)}
        assert len(states.keywords) >= 8
        assert {keyword.arg for keyword in states.keywords} - named == {'EXECUTE'}

    @pytest.mark.parametrize('reason', Operation.Reason)
    async def test_every_reason_of_an_older_operation_has_a_word(self, monkeypatch, reason):
        """An operation that did not record its reasons gets them from the numbers of the older report."""
        left_out = {Operation.Reason.OP_RUNNING: 'the step can still run',
                    Operation.Reason.LINK_IGNORED: 'the step has a command, so it needs no reason',
                    Operation.Reason.OTHER: 'it is not known'}
        entry = dict(step_id='a', ability_id='who', reason='text', reason_id=reason.value)
        monkeypatch.setattr(Operation, 'get_skipped_steps_by_agent', mock.AsyncMock(return_value=[dict(paw=[entry])]))
        guesses = await Operation(name='test')._guess_reasons(None)
        assert {code for code, _ in guesses.values()} <= CODES | {None}
        assert (reason in left_out) == ({code for code, _ in guesses.values()} <= {None})


def example(field, name):
    """A value for a field that is not its default."""
    if name in EXAMPLES:
        return EXAMPLES[name]
    if isinstance(field, ma.fields.Nested):
        return {key: example(inner, key) for key, inner in field.schema.fields.items()}
    if isinstance(field, ma.fields.List):
        return [example(field.inner, name)]
    if isinstance(field, ma.fields.Dict):
        return {name: name}
    return True if isinstance(field, ma.fields.Boolean) else 7 if isinstance(field, ma.fields.Integer) else 'own'


def other_values(field, name, default):
    """Values for a field beside its default: a number below and one above it, both sides of a switch, every word of a list."""
    if isinstance(field, (ma.fields.Boolean, ma.fields.Integer)):
        return [value for value in ((True, False) if isinstance(field, ma.fields.Boolean) else (0, 2 * default + 1)) if value != default]
    return CHOICES.get(name) or [example(field, name)]


def abilities_with_every_field():
    """One ability for each field of an ability or of its command, in which only this field is set."""
    basic = dict(name='sh', platform='linux', command='cat #{file.name}')
    yield 'command without text', dict(executors=[dict(name='sh', platform='linux')])
    yield 'ability without commands', dict(executors=[])
    for name, field in ExecutorSchema().fields.items():
        for value in other_values(field, name, field.load_default):
            yield 'command with %s %s' % (name, value), dict(executors=[dict(basic, **{name: value})])
    for name, field in AbilitySchema().fields.items():
        if name not in ('ability_id', 'executors', 'access'):
            yield 'ability with ' + name, dict(executors=[basic], **{name: example(field, name)})


def values_of(cls, fields, left_out=()):
    """(field, value) for every field that the constructor takes, which gives the default too."""
    given = inspect.signature(cls.__init__).parameters
    return [(name, value) for name, field in fields.items() if name not in left_out for value in other_values(field, name, given[name].default)]


ABILITIES = dict(abilities_with_every_field())
WITH_COMMAND = 'command with command own'  # The ability that every agent of its platform has a command for.
STEP_VALUES = {name: example(field, name) for name, field in StepMetadataSchema().fields.items()}
SETTINGS = values_of(Operation, {name: field for name, field in OperationSchema().load_fields.items()
                                 if isinstance(field, (ma.fields.String, ma.fields.Integer, ma.fields.Boolean))})
AGENT_VALUES = values_of(Agent, AgentSchema().load_fields, left_out=['paw'])  # Each agent has a paw of its own already.
CASES = [('nothing', None, None), *(('operation', *case) for case in SETTINGS), *(('agents', *case) for case in AGENT_VALUES)]


@pytest.fixture(scope='module', autouse=True)
def use_own_config(own_config):
    """Every test of this file starts from the shipped settings."""


@pytest.fixture
async def operation(data_svc, knowledge_svc, planning_svc, file_svc, fire_event_mock, monkeypatch):
    """An operation whose profile uses each ability twice, with a value of the step and without one, and has a step for each
    field that a step can have."""
    class NeverMet:
        async def enforce(self, link, operation):
            return False

    monkeypatch.setattr(planning_svc, 'load_module', mock.AsyncMock(return_value=NeverMet()))
    for collection in data_svc.ram.values():
        collection.clear()
    for name, fields in ABILITIES.items():
        await data_svc.store(Ability.load(dict(dict(fields, ability_id=name), name=fields.get('name', name))))
    for name, module in (('plain-text', 'plain_text'), *zip(OBFUSCATORS, OBFUSCATORS)):
        await data_svc.store(Obfuscator(name=name, description='', module='app.obfuscators.' + module))
    steps = [entry for name in ABILITIES for entry in (name, dict(ability_id=name, metadata=dict(
        step_id=name, executor_facts=EXAMPLES['executor_facts'])))]
    steps += [dict(ability_id=WITH_COMMAND, metadata={'step_id': 'step with ' + name, name: value}) for name, value in STEP_VALUES.items()]
    operation = Operation(name='test', agents=[Agent(paw=platform, platform=platform, executors=['sh'], privilege='User') for platform in STEP_PLATFORMS],
                          adversary=Adversary(name='profile', atomic_ordering=steps), planner=Planner(name='test'), source=Source(id='source', name='source'))
    for agent in operation.agents:
        await data_svc.store(agent)
    operation.objective = Objective(name='test', goals=[Goal()])
    operation.set_start_details()
    return operation


class TestEveryStepHasACommandOrAReason:

    def test_the_kinds_of_steps_and_settings_are_found(self):
        assert len(ABILITIES) >= 29 and WITH_COMMAND in ABILITIES and len(STEP_VALUES) >= 3
        assert len(SETTINGS) >= 18 and len(AGENT_VALUES) >= 27 and len(OBFUSCATORS) >= 2

    @pytest.mark.parametrize('whose, name, value', CASES, ids=['%s-%s-%s' % case for case in CASES])
    async def test_no_step_is_left_out_without_a_word(self, operation, planning_svc, whose, name, value):
        for changed in dict(nothing=[], operation=[operation], agents=operation.agents)[whose]:
            setattr(changed, name, value)
        for agent in (None, *operation.agents):
            operation.step_notes = None
            links = await planning_svc.get_links(operation, agent=agent)
            assert links or whose != 'nothing' or agent and agent.platform != 'linux'
            given = {(operation._step_key(link.step_id, link.ability.ability_id), link.paw) for link in links}
            silent = [(key, paw) for step in operation.adversary.steps for key in [operation._step_key(step.step_id, step.ability_id)]
                      for paw in [one.paw for one in ([agent] if agent else operation.agents)]
                      if (key, paw) not in given and operation.step_notes.get(key, {}).get(paw, {}).get('code') not in CODES]
            assert silent == []

    async def test_every_step_of_a_deleted_agent_says_so(self, operation, planning_svc, data_svc):
        """The operation still has a deleted agent in its list. The agent gets no command, and each step has that reason."""
        steps = {operation._step_key(step.step_id, step.ability_id) for step in operation.adversary.steps}
        for gone in operation.agents:
            await data_svc.remove('agents', dict(paw=gone.paw))
            for agent in (None, gone):
                operation.step_notes = None
                links = await planning_svc.get_links(operation, agent=agent)
                assert gone.paw not in [link.paw for link in links]
                assert {key: operation.step_notes.get(key, {}).get(gone.paw, {}).get('code') for key in steps} == dict.fromkeys(steps, 'agent_lost')
