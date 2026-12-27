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

"""What a command prints on a host is what each part of the server shows of it, whatever characters it holds.

The parts are found in the code: every function that reads a result file. The reports of an operation are its methods with
an `output` parameter.
"""

import ast
import base64
import inspect
import json
import sys
from pathlib import Path
from unittest import mock

import pytest

from app.api.v2.managers.operation_api_manager import OperationApiManager
from app.objects.c_ability import Ability
from app.objects.c_adversary import Adversary
from app.objects.c_objective import Objective
from app.objects.c_operation import Operation
from app.objects.c_planner import Planner
from app.objects.secondclass.c_executor import Executor
from app.objects.secondclass.c_link import Link
from app.objects.secondclass.c_result import Result
from app.service.app_svc import AppService
from app.service.contact_svc import ContactService
from app.service.data_svc import DataService
from app.service.file_svc import FileSvc
from app.service.knowledge_svc import KnowledgeService
from app.service.rest_svc import RestService
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld
from tests.wrong_kinds import KINDS

ROOT = Path(__file__).parents[2]
READERS = {'Operation._read_output', 'OperationApiManager.get_operation_link_result', 'RestService.display_result'}
PRINTABLE = [chr(code) for code in range(sys.maxunicode + 1) if chr(code).isprintable() and code < 0x3000]
TEXTS = {
    'each character after a backslash': ' '.join('\\' + character for character in PRINTABLE),
    'each character after two backslashes': ' '.join('\\\\' + character for character in PRINTABLE),
    'control characters': ''.join(map(chr, range(32))),
    'characters above 0xffff': '\U0001f600 \U00020000',
    'a Windows path': 'C:\\Windows\\notepad.exe C:\\release\\new',
    'JSON': json.dumps(dict(stdout='a\nb', path='C:\\new')),
    'one backslash': '\\',
    'lines': 'one\ntwo\r\nthree\n',
}


def _callers(name):
    """The functions of the app that call a method with this name, as Class.function."""
    return {'%s.%s' % (cls.name, function.name)
            for path in (ROOT / 'app').rglob('*.py') for cls in ast.walk(ast.parse(path.read_text(encoding='utf-8')))
            if isinstance(cls, ast.ClassDef) for function in cls.body if isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef))
            for node in ast.walk(function) if isinstance(node, ast.Call) and getattr(node.func, 'attr', '') == name}


def _reports():
    """The methods of an operation that put the output of its links into what they return or write."""
    return sorted(name for name, method in inspect.getmembers(Operation, inspect.isfunction)
                  if 'output' in inspect.signature(method).parameters)


def _outputs(value):
    """Every value with the name `output`, wherever it stands."""
    if isinstance(value, dict):
        return [v for k, v in value.items() if k == 'output'] + [found for v in value.values() for found in _outputs(v)]
    return [found for v in value for found in _outputs(v)] if isinstance(value, list) else []


def _on_one_line(text):
    return text.replace('\r\n', '').replace('\n', '')


@pytest.fixture
async def finished_link(monkeypatch, tmp_path):
    """An operation with one link that waits for its result, in a folder of its own."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / 'data' / 'results').mkdir(parents=True)
    monkeypatch.setattr(BaseService, '_services', dict(event_svc=mock.Mock(fire_event=mock.AsyncMock())))
    monkeypatch.setattr(BaseWorld, '_app_configuration', dict(main=dict(
        exfil_dir=str(tmp_path / 'exfil'), reports_dir=str(tmp_path / 'reports'), encryption_key='key', crypt_salt='salt')))
    monkeypatch.setattr(FileSvc, '_get_encryptor', lambda self: None)  # making one takes a second
    for service in (lambda: AppService(None), ContactService, DataService, FileSvc, KnowledgeService, RestService):
        service()
    executor = Executor(name='sh', platform='linux', command='id')
    operation = Operation(name='test', adversary=Adversary(name='test'), planner=Planner(name='test'), use_learning_parsers=False)
    operation.objective = Objective(name='test')
    operation.set_start_details()
    command = BaseWorld.encode_string('id')
    link = Link(command=command, plaintext_command=command, paw='paw', ability=Ability(name='test', executors=[executor]),
                executor=executor, id='link')
    operation.add_link(link)
    await BaseService.get_service('data_svc').store(operation)
    return operation, link


async def _finish(link, stdout, stderr):
    await BaseService.get_service('contact_svc')._save(Result(
        id=link.id, output=BaseWorld.encode_string(stdout), stderr=BaseWorld.encode_string(stderr), exit_code='0'))
    assert link.output


async def _report(operation, link, name):
    services = [BaseService.get_service(service) for service in ('file_svc', 'data_svc')]
    values = dict(link=link, file_svc=services[0], data_svc=services[1], output=True)
    method = getattr(operation, name)
    with mock.patch.object(services[0], 'save_file', mock.AsyncMock()) as save:
        shown = await method(**{parameter: values[parameter] for parameter in inspect.signature(method).parameters})
    return json.loads(save.call_args.args[1]) if save.called else json.loads(json.dumps(shown))


async def _results(operation, link):
    """The result of a link from the rest service, which plugins ask, and from /api/v2."""
    services = BaseService.get_services()
    return [(await services['rest_svc'].display_result(dict(link_id=link.id)))['output'],
            (await OperationApiManager(services).get_operation_link_result(
                operation.id, link.id, dict(access=(operation.access,))))['result']]


class TestOutputIsShownAsItWasPrinted:
    def test_all_parts_that_show_an_output_are_found(self):
        assert _callers('read_result_file') == READERS, 'test each function that reads a result file below'
        assert len(_reports()) >= 4

    @pytest.mark.parametrize('text', TEXTS.values(), ids=TEXTS)
    @pytest.mark.parametrize('name', _reports())
    async def test_in_the_reports_of_an_operation(self, finished_link, name, text):
        """They show each text on one line."""
        operation, link = finished_link
        await _finish(link, text, 'error ' + text)
        assert _outputs(await _report(operation, link, name)) == [
            dict(stdout=_on_one_line(text), stderr=_on_one_line('error ' + text), exit_code='0')]

    @pytest.mark.parametrize('text', TEXTS.values(), ids=TEXTS)
    async def test_in_the_result_of_a_link(self, finished_link, text):
        operation, link = finished_link
        await _finish(link, text, 'error ' + text)
        for result in await _results(operation, link):
            assert json.loads(base64.b64decode(result)) == dict(stdout=text, stderr='error ' + text, exit_code='0')

    @pytest.mark.parametrize('stdout, stderr', [('text', ''), ('', 'text')])
    async def test_an_empty_text_is_shown_as_well(self, finished_link, stdout, stderr):
        """Most commands print nothing to one of the two."""
        operation, link = finished_link
        await _finish(link, stdout, stderr)
        expected = dict(stdout=stdout, stderr=stderr, exit_code='0')
        for name in _reports():
            assert _outputs(await _report(operation, link, name)) == [expected], name
        for result in await _results(operation, link):
            assert json.loads(base64.b64decode(result)) == expected

    @pytest.mark.parametrize('saved', KINDS.values(), ids=KINDS)
    async def test_an_output_that_is_json_by_itself(self, finished_link, saved):
        """Earlier versions saved only what a command printed. That can be a number, a list or any other JSON."""
        operation, link = finished_link
        await _finish(link, 'text', '')
        BaseService.get_service('file_svc').write_result_file(link.id, BaseWorld.encode_string(json.dumps(saved)))
        for name in _reports():
            assert _outputs(await _report(operation, link, name)) == [saved], name
        for result in await _results(operation, link):
            assert json.loads(base64.b64decode(result)) == saved

    @pytest.mark.parametrize('name', _reports())
    async def test_a_link_without_its_file_has_no_output(self, finished_link, caplog, name):
        """The other links are still shown, and the log names the link."""
        operation, link = finished_link
        await _finish(link, 'text', '')
        Path('data/results', link.id).unlink()
        caplog.clear()
        assert _outputs(await _report(operation, link, name)) == [dict(stdout='', stderr='', exit_code='')]
        assert ['link %s ' % link.id in record.getMessage() for record in caplog.records if record.levelname == 'WARNING'] == [True]
