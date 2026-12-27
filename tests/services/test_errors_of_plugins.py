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
"""An operation ends, and says why a step is missing, whatever goes wrong in the code of a plugin.

The operation, its agent and the services are real; stand_in_plugin.py has one piece of each kind that core calls. The tests find
the pieces and the places in core that call them, and let each piece fail in turn.
"""
import ast
import asyncio
import inspect
import logging
import pickle
import sys
import textwrap
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from cryptography.fernet import Fernet

import app.service.app_svc
from app.objects.c_ability import Ability
from app.objects.c_adversary import Adversary
from app.objects.c_obfuscator import Obfuscator
from app.objects.c_objective import Objective
from app.objects.c_operation import Operation
from app.objects.c_planner import Planner
from app.objects.c_source import Source
from app.objects.secondclass.c_executor import Executor
from app.objects.secondclass.c_fact import Fact
from app.objects.secondclass.c_goal import Goal
from app.objects.secondclass.c_parser import Parser
from app.objects.secondclass.c_requirement import Requirement
from app.service.app_svc import AppService
from app.service.contact_svc import ContactService
from app.service.data_svc import DataService
from app.service.event_svc import EventService
from app.service.file_svc import FileSvc
from app.service.knowledge_svc import KnowledgeService
from app.service.learning_svc import LearningService
from app.service.planning_svc import PlanningService
from app.service.rest_svc import RestService
from app.utility.base_object import BaseObject
from app.utility.base_service import BaseService
from app.utility.base_world import MAX_ERROR_LENGTH, BaseWorld
from tests.services import stand_in_plugin as plugin
from tests.stopped_clock import TOO_LONG

APP = Path(app.service.app_svc.__file__).parents[1]
BEACON = dict(paw='one', platform='linux', executors=['sh'], group='red', host='host', username='user', privilege='User',
              contact='HTTP', server='http://127.0.0.1:8888')
STEPS = ['first', 'made', 'checked', 'last']  # the plugin makes the command of the second one and decides about the third one
ERRORS = [RuntimeError('what the plugin says'), TimeoutError(), asyncio.CancelledError()]

# Functions of core that load a module by its name, or call something out of a table, but not while an operation runs.
NOT_WHILE_RUNNING = {
    'api/v2/managers/config_api_manager.py:_check_main_config_value': 'the table has functions of core',
    'api/v2/managers/fact_api_manager.py:_convert_fact_values': 'the table has fields of core',
    'api/v2/managers/fact_api_manager.py:filter_relationship_updates': 'the table has fields of core',
    'contacts/contact_gist.py:_get_payload_content': 'needs an account at GitHub',
    'contacts/contact_slack.py:_get_payload_content': 'needs an account at Slack',
    'objects/c_plugin.py:_load_module': 'at the start of the server or of a plugin',
    'service/app_svc.py:register_contact_tunnels': 'at the start of the server',
    'service/app_svc.py:register_contacts': 'at the start of the server',
    'service/auth_svc.py:_get_login_handler_from_config': 'at the start of the server',
    'service/data_svc.py:_apply_special_extension_hooks': 'at the start of the server or of a plugin',
    'service/data_svc.py:_load_data_encoders': 'at the start of the server or of a plugin',
    'service/data_svc.py:_load_packers': 'at the start of the server or of a plugin',
    'service/knowledge_svc.py:_load_module': 'nothing calls it',
    'service/learning_svc.py:add_parsers': 'at the start of the server',
    'service/plugin_svc.py:_start': 'at the start of a plugin',
    'service/plugin_svc.py:enable': 'at the start of a plugin',
    'utility/base_planning_svc.py:_build_single_test_variant': 'the table has facts of core',
    'utility/base_planning_svc.py:fill_in': 'the table has facts of core',
    'utility/base_world.py:check_module_version': 'at the start of the server',
    'utility/base_world.py:check_requirement': 'at the start of the server',
    'utility/doctor.py:meets_comparator': 'the table has functions of Python',
    'utility/older_interface.py:_name_callers': 'it gets functions of core',
}


def find_pieces(owner=plugin):
    """The functions of the plugin: name -> its owner, a class or the module, and its name there."""
    for name, value in vars(owner).items():
        if getattr(value, '__module__', None) == plugin.__name__ and value is not plugin.enable:
            if inspect.isclass(value):
                yield from find_pieces(value)
            elif inspect.isfunction(value):
                yield value.__qualname__, (owner, name)


PIECES = dict(find_pieces())


def is_looked_up(node):
    """True for something out of a table with a key that the function is given, and for getattr()."""
    return isinstance(node, ast.Subscript) and not isinstance(node.slice, (ast.Constant, ast.Slice)) or \
        isinstance(node, ast.Call) and getattr(node.func, 'id', None) == 'getattr'


def find_names_of_things(function):
    """The names that a function gives to each thing of a list, and to what it looks up."""
    for node in ast.walk(function):
        if isinstance(node, (ast.For, ast.AsyncFor, ast.comprehension)):
            targets = [node.target]
        elif isinstance(node, (ast.Assign, ast.NamedExpr)) and is_looked_up(node.value):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        else:
            continue
        yield from (part.id for target in targets for part in ast.walk(target) if isinstance(part, ast.Name))


def find_places():
    """The functions of core that load a module by its name, or call something out of a list or table, or by a name they are
    given. The methods of texts, lists and dictionaries in a table do not count. Not found: a method of a thing out of a list,
    because core does that with its own objects everywhere. The plugin has one of each that is known: LearningParser, Variables.
    With each place come the lines from which it calls outside code: those of the call, or of the function that loads a module."""
    plain = {name for kind in (str, bytes, list, dict, set) for name in dir(kind)}
    for path in APP.rglob('*.py'):
        tree = ast.parse(path.read_text())
        for function in [node for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))]:
            things = set(find_names_of_things(function))
            for call in [node for node in ast.walk(function) if isinstance(node, ast.Call)]:
                name = getattr(call.func, 'attr', getattr(call.func, 'id', None))
                called = call.func.value if isinstance(call.func, ast.Attribute) else call.func
                loads = name in ('import_module', '__import__')
                if loads or name not in plain and is_looked_up(called) or isinstance(call.func, ast.Name) and name in things:
                    lines = function if loads else call
                    yield '%s:%s' % (path.relative_to(APP).as_posix(), function.name), {(str(path), n) for n in range(lines.lineno, lines.end_lineno + 1)}


def find_kinds(kind=BaseObject):
    for child in kind.__subclasses__():
        yield from ({child} if child.__module__.startswith('app.') else ())
        yield from find_kinds(child)


def find_parts_of_a_run():
    """The methods of an operation that it awaits from its start to its end."""
    names = set()
    for method in (Operation.run, Operation.cede_control_to_planner, Operation.close):
        tree = ast.parse(textwrap.dedent(inspect.getsource(method)))
        names |= {node.value.func.attr for node in ast.walk(tree) if isinstance(node, ast.Await) and isinstance(node.value, ast.Call)
                  and getattr(node.value.func.value, 'id', None) == 'self'}
    assert len(names) >= 12
    return sorted(names)


KINDS = sorted(set(find_kinds()), key=lambda kind: kind.__name__)
KINDS_WITH_HOOKS = [kind for kind in KINDS if 'HOOKS' in vars(kind)]
KINDS_WITH_A_MODULE = [kind.__name__ for kind in KINDS if 'module' in inspect.signature(kind.__init__).parameters]


def find_with_module(thing, seen):
    """The objects below this one that name the module of the plugin."""
    if id(thing) not in seen:
        seen.add(id(thing))
        if isinstance(thing, BaseObject):
            yield from ([thing] if getattr(thing, 'module', None) == plugin.__name__ else [])
            thing = vars(thing)
        for part in thing.values() if isinstance(thing, dict) else thing if isinstance(thing, (list, tuple)) else ():
            yield from find_with_module(part, seen)


@pytest.fixture
async def services(monkeypatch, tmp_path):
    """The services of a server with the shipped settings, in an empty folder and without contacts."""
    monkeypatch.setattr(BaseService, '_services', {})
    monkeypatch.setattr(BaseWorld, '_app_configuration', {})
    monkeypatch.setattr(FileSvc, '_get_encryptor', lambda self: Fernet(Fernet.generate_key()))
    for name, file in dict(main='default', agents='agents', payloads='payloads').items():
        BaseWorld.apply_config(name, BaseWorld.strip_yml(APP.parent / 'conf' / (file + '.yml'))[0])
    for name in ('bootstrap_abilities', 'deadman_abilities'):
        BaseWorld.set_config('agents', name, [])
    for name in ('exfil_dir', 'reports_dir'):
        BaseWorld.set_config('main', name, str(tmp_path / name))
    for kind in KINDS_WITH_HOOKS:
        monkeypatch.setattr(kind, 'HOOKS', {})
    app_svc = AppService(None)
    for service in (DataService, KnowledgeService, ContactService, EventService, FileSvc, LearningService, PlanningService, RestService):
        service()
    monkeypatch.chdir(tmp_path)
    for folder in ('data/results', 'data/sources', 'data/payloads'):
        Path(folder).mkdir(parents=True)
    Path('data/payloads/plain.txt').write_text('text')
    yield app_svc.get_services()
    tasks = asyncio.all_tasks() - {asyncio.current_task()}
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


@pytest.fixture
def fast_waits(monkeypatch):
    sleep, wait = asyncio.sleep, asyncio.wait
    monkeypatch.setattr(asyncio, 'sleep', lambda delay, *args: sleep(min(delay, 0.005), *args))
    monkeypatch.setattr(asyncio, 'wait', lambda tasks, timeout=None, **kwargs: wait(tasks, timeout=0.005, **kwargs))


@pytest.fixture
async def make_operation(services, fast_waits):
    """An operation with all pieces of the plugin. It is not started yet."""
    async def _make(steps=STEPS, **kwargs):
        await plugin.enable(services)
        data_svc = services['data_svc']
        parts = dict(first=dict(command='run first', parsers=[Parser(module=plugin.__name__, parserconfigs=[])]),
                     made=dict(code='source', language=plugin.NAME, payloads=['made.bin', 'own.made', plugin.NAME + ':plain.txt']),
                     checked=dict(command='run #{known.before} #{known.elsewhere}'), last=dict(command='run last'))
        for name, values in parts.items():
            requirements = [Requirement(module=plugin.__name__, relationship_match=[{}])] if name == 'checked' else []
            ability = Ability(ability_id=name, name=name, tactic='discovery', requirements=requirements,
                              executors=[Executor(name='sh', platform='linux', **values)])
            await ability.add_bucket('discovery')
            await data_svc.store(ability)
        await data_svc.store(Obfuscator(name=plugin.NAME, description='', module=plugin.__name__))
        await data_svc.store(Objective(id='objective', name='default', goals=[Goal()]))
        await services['contact_svc'].handle_heartbeat(**BEACON)
        operation = Operation(**{**dict(
            name='test', agents=data_svc.ram['agents'], source=Source(id='source', name='source', facts=[Fact('known.before', 'value')]),
            adversary=Adversary(name='profile', objective='objective', atomic_ordering=steps), jitter='0/0', obfuscator=plugin.NAME,
            planner=Planner(planner_id='p', name='stand-in', module=plugin.__name__, params={}), access=BaseWorld.Access.RED), **kwargs})
        operation.set_start_details()
        await data_svc.store(operation.source)
        await data_svc.store(operation)
        return operation
    return _make


@pytest.fixture
def run(services, monkeypatch):
    """Runs an operation with an agent that does what the server says, until it ends. Returns the commands that the agent got.
    The end is saved: after a restart, the operation has the same state and the same reason. One that does not end is left after some
    seconds, counted from a moment."""
    async def _run(operation, seconds=TOO_LONG, count_from=lambda: True):
        commands, saved, save_state = [], [], services['app_svc'].save_state

        async def _save_state():
            saved.append((operation.state, operation.finish, operation.stopped_because))
            await save_state()
        monkeypatch.setattr(services['app_svc'], 'save_state', _save_state)
        running, agent = asyncio.ensure_future(operation.run(services)), asyncio.ensure_future(work(services, commands))
        await run_until(count_from)
        until = asyncio.get_running_loop().time() + seconds
        while not running.done() and asyncio.get_running_loop().time() < until:
            await asyncio.sleep(0.005)
        agent.cancel()
        assert not running.done() or saved[-1:] == [(operation.state, operation.finish, operation.stopped_because)]
        return commands
    return _run


async def work(services, commands):
    async def _try(call):
        """Like the web server: it logs an error, and the agent gets an answer without what it asked for."""
        try:
            return await call
        except (Exception, asyncio.CancelledError):
            if asyncio.current_task().cancelling():
                raise
            logging.getLogger('aiohttp.server').exception('Error handling request')

    async def _call(**kwargs):
        return (await _try(services['contact_svc'].handle_heartbeat(**BEACON, **kwargs)) or (None, []))[1]

    while True:
        for instruction in await _call():
            commands.append(BaseWorld.decode_bytes(instruction.command))
            files = [await _try(services['file_svc'].get_file({'file': name, 'platform': 'linux', 'x-file-encoding': plugin.NAME}))
                     for name in instruction.payloads]
            await _try(services['file_svc'].save_file('sent.txt', b'text', '', encoding=plugin.NAME))
            status = 0 if all(files) else 1
            await _call(results=[dict(id=instruction.id, output=BaseWorld.encode_string('text'), stderr='', exit_code=str(status),
                                      pid=1, status=status)])
        await asyncio.sleep(0.005)


async def run_until(condition):
    until = asyncio.get_running_loop().time() + TOO_LONG
    while not condition():
        assert asyncio.get_running_loop().time() < until, 'Waited too long.'
        await asyncio.sleep(0.005)


async def look(operation, services):
    """What a user can see of it: the reasons for the steps that did not run, in both reports, and why it stopped."""
    report = await operation.report(services['file_svc'], services['data_svc'], output=True)
    steps = await operation.steps_report(services['data_svc'])
    return SimpleNamespace(
        ended=bool(operation.finish) and operation.state == Operation.States.FINISHED.value,
        stopped_because=operation.display['stopped_because'],
        reasons={step['name']: step['not_run'][0] for step in steps['steps'] if step['not_run']},
        reported={name: {entry['ability_name']: entry['reason'] for entry in report[name][0]['one']} for name in ('skipped_steps', 'skipped_abilities')})


def is_logged(error, caplog):
    """True if the log has the error at a level that the server shows with its shipped settings."""
    return any(type(error).__name__ in record.getMessage() or record.exc_info and isinstance(record.exc_info[1], type(error))
               for record in caplog.records if record.levelno >= logging.WARNING)


def let_fail(monkeypatch, piece, error):
    owner, name = PIECES[piece]

    def _fail(*args, **kwargs):
        raise error

    async def _fail_later(*args, **kwargs):
        raise error
    monkeypatch.setattr(owner, name, _fail_later if inspect.iscoroutinefunction(vars(owner)[name]) else _fail)


def assert_that_it_ended_and_said_why(seen, commands, caplog, error=None, may_stop=False):
    """The operation has ended. Each step ran, or both reports and the log have the error as the reason. The steps after it ran
    too, except if they have the same reason, or if the operation may stop and says so. No command ran in plain text."""
    assert seen.ended
    assert may_stop or not seen.stopped_because
    assert [command for command in commands if not command.startswith('hidden ')] == []
    assert set(seen.reported['skipped_steps']) == set(seen.reported['skipped_abilities']) == set(seen.reasons)
    texts = [seen.stopped_because] if seen.stopped_because else []
    texts += [entry['text'] for entry in seen.reasons.values()] + [text for report in seen.reported.values() for text in report.values()]
    said = type(error).__name__ if error else ''
    assert [text for text in texts if said not in text] == []
    assert not texts or is_logged(error, caplog)
    assert len(commands) == len(STEPS) - len(seen.reasons)


class TestCommandOfAPlugin:
    """The plugin for the language of an executor makes its command."""

    @pytest.fixture
    def let_plugin_say(self, monkeypatch):
        def _let(error):
            let_fail(monkeypatch, 'make_command', error)
        return _let

    @staticmethod
    async def change_made(services, **values):
        [ability] = await services['data_svc'].locate('abilities', dict(ability_id='made'))
        for executor in ability.executors:
            for name, value in values.items():
                setattr(executor, name, value)

    @pytest.mark.parametrize('error', [ConnectionError('Docker is not running'), TimeoutError('Read timed out'), AttributeError('no code')], ids=repr)
    async def test_the_step_is_skipped_and_the_reports_say_why(self, services, make_operation, run, let_plugin_say, caplog, error):
        let_plugin_say(error)
        operation = await make_operation()
        assert len(await run(operation)) == 3
        seen, text = await look(operation, services), 'The plugin for the language stand-in could not make a command: %r' % error
        assert (seen.reasons['made']['code'], seen.reasons['made']['text'], seen.stopped_because) == ('no_command', text, '')
        assert seen.reported == dict(skipped_steps={'made': text}, skipped_abilities={'made': text})
        assert [record for record in caplog.records if record.levelno == logging.ERROR and 'made' in record.getMessage() and repr(error) in record.getMessage()]

    @pytest.mark.parametrize('language', [['stand-in'], {'stand-in': 1}], ids=str)
    async def test_a_language_that_is_no_text(self, services, make_operation, run, caplog, language):
        operation = await make_operation()
        await self.change_made(services, language=language)
        commands = await run(operation)
        assert len(commands) == 3
        assert_that_it_ended_and_said_why(await look(operation, services), commands, caplog, TypeError())

    async def test_a_long_error_is_cut_in_the_reports(self, services, make_operation, run, let_plugin_say, caplog):
        error = RuntimeError('built ' * MAX_ERROR_LENGTH)
        let_plugin_say(error)
        operation = await make_operation()
        await run(operation)
        seen = await look(operation, services)
        assert 'built built' in seen.reasons['made']['text'] and len(seen.reasons['made']['text']) < 2 * MAX_ERROR_LENGTH
        assert repr(error) in caplog.text

    async def test_a_command_beside_the_code_does_not_run_without_what_the_plugin_makes(self, services, make_operation, run, let_plugin_say):
        let_plugin_say(RuntimeError('not built'))
        operation = await make_operation()
        await self.change_made(services, command='run what was not built')
        commands = await run(operation)
        assert len(commands) == 3 and not [command for command in commands if 'not built' in command]

    async def test_the_list_of_possible_commands_has_the_others(self, services, make_operation, let_plugin_say):
        let_plugin_say(RuntimeError('not built'))
        operation = await make_operation(steps=[])
        links = await services['rest_svc'].build_potential_links(operation, operation.agents, services['data_svc'].ram['abilities'])
        assert sorted(link.ability.name for link in links) == ['checked', 'first', 'last']


class TestOneStepThatAPluginCannotJudge:
    """The other steps run. The one step does not, as nobody knows if it may run, or how."""

    async def test_a_condition_that_cannot_be_checked(self, services, make_operation, run, monkeypatch, caplog):
        let_fail(monkeypatch, 'Requirement.enforce', RuntimeError('broken'))
        operation = await make_operation()
        assert sorted(await run(operation)) == ['hidden run first', 'hidden run last', 'hidden run what was built']
        text = "Condition not met: it could not be checked: RuntimeError('broken')"
        assert (await look(operation, services)).reported == dict(skipped_steps={'checked': text}, skipped_abilities={'checked': text})
        assert 'checked' in caplog.text and 'broken' in caplog.text

    async def test_a_variable_that_may_or_may_not_be_filled_in_later(self, services, make_operation, run, monkeypatch, caplog):
        let_fail(monkeypatch, 'Variables.is_global_variable', RuntimeError('broken'))
        operation = await make_operation()
        assert sorted(await run(operation)) == ['hidden run first', 'hidden run last', 'hidden run what was built']
        text = "The variables could not be checked: RuntimeError('broken')"
        assert (await look(operation, services)).reported == dict(skipped_steps={'checked': text}, skipped_abilities={'checked': text})
        assert 'checked' in caplog.text and 'broken' in caplog.text

    async def test_a_payload_whose_name_cannot_be_read(self, services, make_operation, run, caplog):
        """The settings of the payloads come from a plugin too. An entry without an id is no reason to stop looking."""
        payload_id = str(uuid.uuid4())
        BaseWorld.set_config('payloads', 'standard_payloads', dict(other=dict(description='no id'), wrong=dict(id=payload_id, obfuscation_name=42)))
        operation = await make_operation()
        [ability] = await services['data_svc'].locate('abilities', dict(ability_id='checked'))
        for executor in ability.executors:
            executor.command = 'run #{payload:%s}' % payload_id
        assert sorted(await run(operation)) == ['hidden run first', 'hidden run last', 'hidden run what was built']
        reasons = (await look(operation, services)).reported['skipped_steps']
        assert list(reasons) == ['checked'] and "TypeError(" in reasons['checked'] and "'int' object" in reasons['checked']
        assert 'checked' in caplog.text

    async def test_two_steps_with_the_same_ability_have_their_own_reasons(self, services, make_operation, run, monkeypatch):
        async def _enforce(requirement, link, operation):
            raise RuntimeError('about ' + link.used[-1].value)
        monkeypatch.setattr(plugin.Requirement, 'enforce', _enforce)
        operation = await make_operation(steps=[
            dict(ability_id='checked', metadata=dict(step_id=value, executor_facts=dict(linux=[dict(trait='known.before', value=value)])))
            for value in ('one value', 'another value')])
        assert await run(operation) == []
        report = await operation.report(services['file_svc'], services['data_svc'])
        assert [entry['reason'] for entry in report['skipped_steps'][0]['one']] == [
            "Condition not met: it could not be checked: RuntimeError('about %s')" % value for value in ('one value', 'another value')]

    async def test_a_command_that_cannot_be_obfuscated(self, services, make_operation, run, monkeypatch, caplog):
        def _run(obfuscation, link, **_):
            if link.ability.name == 'checked':
                raise RuntimeError('broken')
            return 'hidden'
        monkeypatch.setattr(plugin.Obfuscation, 'run', _run)
        operation = await make_operation()
        assert await run(operation) == ['hidden'] * 3
        text = "The obfuscator stand-in could not change the command: RuntimeError, see the server log"
        assert (await look(operation, services)).reported == dict(skipped_steps={'checked': text}, skipped_abilities={'checked': text})
        assert 'checked' in caplog.text and 'broken' in caplog.text


def find_planners():
    """The settings of every planner of core and of the plugins that are here, by its module. The folder of core also has what the
    user of this computer has saved, so a file there counts only for a planner of core."""
    files = [(path, module) for pattern, module in (('data/planners/*.yml', 'app.'), ('plugins/*/data/planners/*.yml', '')) for path in APP.parent.glob(pattern)]
    return {entry['module']: entry.get('params') or {} for path, module in files for entry in yaml.safe_load_all(path.read_text())
            if entry and entry['module'].startswith(module)}


PLANNERS = {plugin.__name__: {}, **find_planners()}


class TestStepsThatTheObfuscatorDoesNotKnow:
    """They are left out. The operation ends all the same, and says why."""
    REASON = 'The obfuscator stand-in could not change the command: it does not know the shell sh on linux'
    # The step "checked" has a value that another part of Caldera fills in later. Some planners never ask for it, so it is not used here.
    STEPS = ['first', 'made', 'last']

    @pytest.fixture
    def knows_nothing(self, monkeypatch):
        monkeypatch.setattr(plugin.Obfuscation, 'supported_platforms', {})

    async def assert_that_all_were_left_out(self, operation, services, commands, reason=REASON):
        seen = await look(operation, services)
        assert (commands, operation.chain, seen.ended, seen.stopped_because) == ([], [], True, '')
        assert seen.reported == {name: dict.fromkeys(self.STEPS, reason) for name in ('skipped_steps', 'skipped_abilities')}

    def test_the_planners_are_found(self):
        assert 'app.planners.atomic' in PLANNERS and len(PLANNERS) >= 2

    @pytest.mark.parametrize('module', PLANNERS)
    async def test_an_operation_without_any_command_ends(self, services, make_operation, run, knows_nothing, module):
        pytest.importorskip(module)
        operation = await make_operation(steps=self.STEPS, planner=Planner(planner_id='p', name='any', module=module, params=PLANNERS[module]))
        await self.assert_that_all_were_left_out(operation, services, await run(operation))

    async def test_all_at_once(self, services, make_operation, run, knows_nothing, monkeypatch):
        async def _discovery(planner):
            await planner.planning_svc.exhaust_bucket(planner, 'discovery', planner.operation, batch=True)
            planner.next_bucket = None
        monkeypatch.setattr(plugin.LogicalPlanner, 'discovery', _discovery)
        operation = await make_operation(steps=self.STEPS)
        await self.assert_that_all_were_left_out(operation, services, await run(operation))

    async def test_an_operation_that_asks_a_user_first(self, services, make_operation, run, knows_nothing):
        operation = await make_operation(steps=self.STEPS, autonomous=False)
        await self.assert_that_all_were_left_out(operation, services, await run(operation))

    async def test_a_command_that_waits_for_a_user_is_changed_already(self, services, make_operation, monkeypatch):
        operation = await make_operation(steps=['first'], autonomous=False)
        running = asyncio.ensure_future(operation.run(services))
        await run_until(lambda: operation.chain)
        [link] = operation.chain
        assert (link.status, BaseWorld.decode_bytes(link.command)) == (link.states['PAUSE'], 'hidden run first')
        running.cancel()

    async def test_after_a_restart_without_the_plugin(self, services, make_operation, run):
        operation = await make_operation(steps=self.STEPS)
        restored, data_svc = pickle.loads(pickle.dumps(operation)), services['data_svc']
        data_svc.ram['operations'][:], data_svc.ram['agents'][:], data_svc.ram['obfuscators'][:] = [restored], restored.agents, []
        reason = 'The obfuscator stand-in could not change the command: it is not on the server'
        await self.assert_that_all_were_left_out(restored, services, await run(restored), reason)

    async def test_the_other_steps_run_and_what_they_did_is_cleaned_up(self, services, make_operation, run, monkeypatch):
        """Clean-up commands do not go through the obfuscator, so none of them is lost."""
        operation = await make_operation(steps=self.STEPS)
        for ability in services['data_svc'].ram['abilities']:
            for executor in ability.executors:
                executor.cleanup = ['undo %s' % ability.name]
                executor.name = 'bash' if ability.name == 'made' else 'sh'
        for agent in operation.agents:
            agent.executors = ['sh', 'bash']
        monkeypatch.setitem(BEACON, 'executors', ['sh', 'bash'])
        assert sorted(await run(operation)) == ['hidden run first', 'hidden run last', 'undo first', 'undo last']
        text = 'The obfuscator stand-in could not change the command: it does not know the shell bash on linux'
        assert (await look(operation, services)).reported == dict(skipped_steps={'made': text}, skipped_abilities={'made': text})


class TestPlannerThatFails:

    @pytest.fixture
    def fail_after_one_step(self, monkeypatch):
        async def _discovery(planner):
            links = await planner.planning_svc.get_links(planner.operation)
            await planner.operation.wait_for_links_completion([await planner.operation.apply(links[0])])
            raise RuntimeError('lost the way')
        monkeypatch.setattr(plugin.LogicalPlanner, 'discovery', _discovery)

    async def test_the_operation_cleans_up(self, services, make_operation, run, fail_after_one_step):
        operation = await make_operation(steps=['first', 'last'])
        for ability in services['data_svc'].ram['abilities']:
            for executor in ability.executors:
                executor.cleanup = ['undo %s' % ability.name]
        assert await run(operation) == ['hidden run first', 'undo first']
        seen, text = await look(operation, services), "The planner stand-in failed: RuntimeError('lost the way')"
        assert seen.ended and seen.stopped_because == seen.reasons['last']['text'] == seen.reported['skipped_steps']['last'] == text

    async def test_the_operation_waits_for_a_user_if_it_does_not_close_itself(self, services, make_operation, run, fail_after_one_step):
        operation = await make_operation(auto_close=False)
        await run(operation, seconds=0.5, count_from=lambda: operation.stopped_because)
        seen = await look(operation, services)
        assert not seen.ended and operation.state == 'running' and 'lost the way' in seen.stopped_because
        operation.state = 'cleanup'
        await run_until(lambda: operation.finish)
        assert (await look(operation, services)).stopped_because == seen.stopped_because

    async def test_the_reason_goes_when_the_planner_works_after_a_restart(self, services, make_operation, run):
        operation = await make_operation()
        operation.stopped_because = 'The planner failed before the restart.'
        assert len(await run(operation)) == len(STEPS)
        assert operation.finish and operation.stopped_because == ''

    async def test_a_server_that_stops_does_not_end_the_operation(self, services, make_operation):
        operation = await make_operation()
        running = asyncio.ensure_future(operation.run(services))
        await run_until(lambda: operation.chain)
        running.cancel()
        await asyncio.gather(running, return_exceptions=True)
        assert running.cancelled() and (operation.state, operation.finish, operation.stopped_because) == ('running', None, '')

    async def test_a_planner_that_fails_after_a_user_ended_the_operation(self, services, make_operation, run, monkeypatch, caplog):
        async def _discovery(planner):
            planner.operation.state = 'cleanup'
            raise RuntimeError('lost the way')
        monkeypatch.setattr(plugin.LogicalPlanner, 'discovery', _discovery)
        operation = await make_operation()
        await run(operation)
        seen = await look(operation, services)
        assert seen.ended and seen.stopped_because == '' and seen.reasons['first']['text'] == 'The operation was ended'
        assert 'lost the way' in caplog.text

    @pytest.mark.parametrize('part', find_parts_of_a_run())
    async def test_an_error_around_the_planner(self, services, make_operation, run, monkeypatch, part):
        async def _fail(*_, **__):
            raise RuntimeError('not saved')
        operation = await make_operation()
        with monkeypatch.context() as patch:
            patch.setattr(Operation, part, _fail)
            await run(operation)
        seen = await look(operation, services)
        assert seen.ended
        if part == 'write_event_logs_to_disk':  # After the end: nothing was stopped.
            assert (seen.stopped_because, seen.reasons) == ('', {})
        else:
            assert "RuntimeError('not saved')" in seen.stopped_because


class TestOutputThatAPluginReads:

    async def test_the_output_stays_as_the_agent_sent_it(self, services, make_operation, run, monkeypatch, caplog):
        let_fail(monkeypatch, 'Output.postprocess', RuntimeError('cannot read it'))
        operation = await make_operation()
        await run(operation)
        report = await operation.report(services['file_svc'], services['data_svc'], output=True)
        assert [step['output']['stdout'] for step in report['steps']['one']['steps']] == ['text'] * len(STEPS)
        assert [fact.trait for link in operation.chain if link.ability.name == 'first' for fact in link.facts] == ['found.by.parser']
        assert 'cannot read it' in caplog.text


class TestAnyPiece:

    async def test_every_place_and_every_piece_is_used(self, services, make_operation, run, caplog):
        """With a plugin that works, the operation runs all steps, and each place in core that calls a plugin calls this one."""
        operation, called, lines = await make_operation(), set(), set()

        def _note(frame, event, _):
            caller = frame.f_back
            if event == 'call' and frame.f_code.co_filename == plugin.__file__ and caller.f_code.co_filename != plugin.__file__:
                called.add(frame.f_code.co_qualname)
                lines.add((caller.f_code.co_filename, caller.f_lineno))
        sys.setprofile(_note)
        try:
            commands = await run(operation)
        finally:
            sys.setprofile(None)
        seen = await look(operation, services)
        assert_that_it_ended_and_said_why(seen, commands, caplog)
        assert sorted(commands) == ['hidden run first', 'hidden run last', 'hidden run value #{known.elsewhere}', 'hidden run what was built']
        assert seen.reasons == {} and seen.stopped_because == ''
        places = list(find_places())
        assert {place for place, of_place in places if not of_place & lines} == set(NOT_WHILE_RUNNING), 'Give the plugin of the test a piece for each new place.'
        assert set(PIECES) - called == set()
        assert len({place for place, _ in places}) >= 29 and len(PIECES) >= 19 and len(KINDS_WITH_HOOKS) >= 2 and all(kind.HOOKS for kind in KINDS_WITH_HOOKS)

    @pytest.mark.parametrize('error', ERRORS, ids=repr)
    @pytest.mark.parametrize('piece', PIECES)
    async def test_a_piece_that_fails(self, services, make_operation, run, monkeypatch, caplog, piece, error):
        let_fail(monkeypatch, piece, error)
        operation = await make_operation()
        commands = await run(operation)
        may_stop = PIECES[piece][0] is plugin.LogicalPlanner or not isinstance(error, Exception)
        assert_that_it_ended_and_said_why(await look(operation, services), commands, caplog, error, may_stop)
        assert is_logged(error, caplog) or not isinstance(error, Exception)

    @pytest.mark.parametrize('kind', KINDS_WITH_A_MODULE)
    async def test_a_module_that_is_not_there(self, services, make_operation, run, caplog, kind):
        operation = await make_operation()
        found = [thing for thing in find_with_module([operation, services['data_svc'].ram], set()) if type(thing).__name__ == kind]
        assert found
        for thing in found:
            thing.module = 'plugins.gone.app.piece'
        commands = await run(operation)
        assert_that_it_ended_and_said_why(await look(operation, services), commands, caplog, ModuleNotFoundError(), may_stop=kind == Planner.__name__)
