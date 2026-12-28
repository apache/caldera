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

"""What the pages of the plugins can be asked. The code of the plugins tells, and a few examples for what it does not tell."""

import ast
import copy
import inspect
import json
import re
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from functools import cache
from unittest.mock import AsyncMock, Mock

from aiohttp import FormData, web

from app.contacts.utility.c_tcp_session import TCPSession
from app.objects.c_ability import Ability
from app.objects.c_adversary import Adversary
from app.objects.c_agent import Agent
from app.objects.c_obfuscator import Obfuscator
from app.objects.c_operation import Operation
from app.objects.c_source import Source
from app.objects.secondclass.c_executor import Executor
from app.objects.secondclass.c_fact import Fact, OriginType
from app.objects.secondclass.c_link import Link
from app.service.data_svc import DataService
from app.utility.base_service import BaseService
from app.utility.base_world import BaseWorld
from tests.all_plugins.plugin_files import API, plugin_of

RED, BLUE = dict(KEY='ADMIN123'), dict(KEY='BLUEADMIN123')  # of conf/default.yml
OWN = 'x'  # the name and the id of one thing of every kind, see add_things()


def data_svc() -> DataService:
    return BaseService.get_service('data_svc')


def pages() -> dict[tuple[str, str], web.AbstractRoute]:
    """The route of every page of a plugin, by method and address. The folders with files that everybody may read are not pages."""
    return {(method, route.resource.canonical): route for route in BaseService.get_service('app_svc').plugin_routes
            if hasattr(route.resource, 'add_route') for method in (('GET', 'POST') if route.method == '*' else [route.method])}


def plugin_of_page(page: tuple[str, str]) -> str:
    handler = pages()[page].handler
    return plugin_of(type(handler.__self__).__module__ if hasattr(handler, '__self__') else handler.__module__)


async def add_things(access: BaseWorld.Access = BaseWorld.Access.RED) -> None:
    """One thing of every kind that a page can be asked about, all of one team and with the name and the id OWN, and every training finished."""
    executor = Executor(name='sh', platform='linux', command='echo')
    ability = Ability(ability_id=OWN, name=OWN, description=OWN, tactic='discovery', technique_id='T1000', technique_name=OWN, executors=[executor])
    agent = Agent(paw=OWN, host=OWN, platform='linux', executors=['sh'], username=OWN)
    adversary = Adversary(adversary_id=OWN, name=OWN, description=OWN, atomic_ordering=[OWN])
    source = Source(id=OWN, name=OWN, facts=[Fact(trait='host.user.name', value=OWN, source=OWN, origin_type=OriginType.IMPORTED)])
    for thing in (ability, agent, adversary, source):
        thing.access = access
    operation = Operation(name=OWN, id=OWN, agents=[agent], adversary=adversary, source=source, access=access,
                          planner=(await data_svc().locate('planners', match=dict(name='atomic')))[0])
    operation.objective = copy.copy(data_svc().ram['objectives'][0])
    operation.set_start_details()
    link = Link(command='ZWNobw==', plaintext_command='ZWNobw==', paw=OWN, ability=ability, executor=executor, id=OWN, host=OWN, status=0)
    link.collect, link.finish = datetime.now(timezone.utc), BaseWorld.get_current_timestamp()
    operation.chain.append(link)
    for thing in (ability, agent, adversary, source, operation, Obfuscator(name=OWN, description=OWN, module='app.obfuscators.plain_text')):
        await data_svc().store(thing)
    line = Mock(read=AsyncMock(return_value=b'{}'), at_eof=Mock(return_value=False), is_closing=Mock(return_value=False))
    terminals = await BaseService.get_service('contact_svc').get_contact('tcp')
    terminals.tcp_handler.sessions.append(TCPSession(id=1, paw=OWN, reader=line, writer=line))
    for certificate in data_svc().ram.get('certifications', ()):
        for flag in [flag for badge in certificate.badges for flag in badge.flags]:
            flag.completed = True


def a_file(name: str, content: bytes) -> FormData:
    form = FormData()
    form.add_field(name, content, filename=OWN + '.png')
    return form


def examples() -> dict[tuple[str, str], object]:
    """A request for each page whose code does not tell what it takes, such as a file or a list of objects."""
    certificate = next(iter(data_svc().ram.get('certifications', ())), None)
    badge = certificate and next(badge for badge in certificate.badges if badge.flags)
    layer = dict(name='own', techniques=[dict(techniqueID='T1000', tactic='discovery', score=1)])
    found = {
        ('POST', API + 'compass/adversary'): a_file('file', json.dumps(layer).encode()),
        ('POST', API + 'debrief/logo'): a_file('header-logo', b'own'),
        ('POST', API + 'human/humans'): dict(name=OWN, platform='linux', tasks=[], task_interval=1, task_count=1, task_cluster_interval=1),
        ('POST', API + 'manx/command'): dict(session=1, cmd=OWN),
        ('POST', API + 'debrief/pdf'): {'graphs': {}, 'operations': [OWN], 'report-sections': ['statistics']},
        ('POST', API + 'response/update'): dict(adversary_id=OWN),
        ('POST', '/plugins/emu/beacons'): dict(guid=OWN, platform='linux', hostName=OWN, user=OWN, pid=1, ppid=1),
        **({} if not certificate else {
            ('POST', API + 'training/flags'): dict(name=certificate.name),
            ('POST', API + 'training/reset_flag'): dict(name=certificate.name),
            ('POST', API + 'training/certificate/issue'): dict(certificate=certificate.name, name=OWN),
            ('POST', API + 'training/certificate/issue-bytes'): dict(certificate=certificate.name, name=OWN),
            ('POST', API + 'training/certificate/reset'): dict(certificate=certificate.name),
            ('GET', '/plugin/training/solution-guides/certificates/{cert_name}'): dict(cert_name=certificate.name),
            ('GET', '/plugin/training/solution-guides/certificates/{cert_name}/badges/{badge_name}/flags/{flag_name}'): dict(
                cert_name=certificate.name, badge_name=badge.name, flag_name=badge.flags[0].name),
        }),
    }
    return {page: fields for page, fields in found.items() if page in pages()}


@cache
def names_and_words(page_class: type) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """The fields that the code of a page takes out of a request, and the words that it knows, such as the types of a graph."""
    names, words = set(), set()

    def add(found: set, node: ast.AST) -> None:
        found.add(getattr(page_class, node.attr, None) if isinstance(node, ast.Attribute) else getattr(node, 'value', None))

    with open(inspect.getfile(page_class), encoding='utf-8') as f:
        nodes = list(ast.walk(ast.parse(f.read())))
    for node in nodes:
        if isinstance(node, ast.Call) and getattr(node.func, 'attr', '') in ('get', 'pop') and node.args:
            add(names, node.args[0])
        elif isinstance(node, ast.Subscript):
            add(names, node.slice)
        elif isinstance(node, ast.Dict):
            for key in node.keys:
                add(words, key)
        elif isinstance(node, ast.Call) and getattr(node.func, 'id', '') == 'dict':
            words.update(keyword.arg for keyword in node.keywords)
    return tuple(sorted(each for each in found if isinstance(each, str) and not each.endswith('_svc')) for found in (names, words))


def usual_requests(page: tuple[str, str], value: str) -> list[dict]:
    """Ask a page with `value` in every field, once as it is and once in a list. When it has an example, ask also with `value` in one field of that."""
    handler, example = getattr(pages()[page].handler, '__self__', None), examples().get(page)
    names = names_and_words(type(handler))[0] if handler else []
    return [*(dict.fromkeys(names, usual) for usual in ([value] if page[0] == 'GET' else [value, [value]])),
            *({**example, name: value} for name in (example if isinstance(example, dict) else ()))]


def other_requests(page: tuple[str, str], value: str) -> list[dict]:
    """The same with something else in one of the fields: a word that the page may expect there, or nothing."""
    handler, plain = getattr(pages()[page].handler, '__self__', None), [value] if page[0] == 'GET' else [value, [value], [], {}]
    return [{**usual, name: other} for usual in usual_requests(page, value) for name in usual
            for other in (*plain, *names_and_words(type(handler))[1]) if other != usual[name]]


@asynccontextmanager
async def answer_of(client, method: str, path: str, fields: dict | FormData | None = None, headers: dict | None = None):
    """The fields go into the address, and into the query of a GET or the body of any other request."""
    fields = {} if fields is None else fields
    if isinstance(fields, FormData):
        kwargs = dict(data=fields)
    else:
        path = re.sub(r'\{(\w+)\}', lambda found: str(fields.get(found[1], OWN)), path)
        kwargs = dict(params=fields) if method == 'GET' else dict(json=fields)
    client.session.cookie_jar.clear()
    async with client.request(method, path, headers=headers, allow_redirects=False, **kwargs) as answer:
        yield answer


async def ask(client, *request) -> tuple[int, str]:
    """Status and text of the answer to a method, a path and, when given, fields and headers."""
    async with answer_of(client, *request) as answer:
        return answer.status, await answer.text(errors='replace')


async def is_refused(client, method: str, path: str, headers: dict) -> bool:
    """The page says no, or sends the caller to the login. A page that sends them anywhere else may have done its work first."""
    async with answer_of(client, method, path, headers=headers) as answer:
        return answer.status in (401, 403) or answer.status == 302 and answer.headers['Location'] == '/login'


async def answers(client, page: tuple[str, str], headers: dict = RED) -> list[tuple[int, str]]:
    """What a page answers when it is asked about a thing that exists. When it accepts no usual request, the others are tried too."""
    example = examples().get(page)
    if example is not None:
        return [await ask(client, *page, example, headers)]
    found = []
    for requests in (usual_requests, other_requests):
        if not any(status < 400 for status, _ in found):
            found += [await ask(client, *page, fields, headers) for fields in requests(page, OWN)]
    return found
