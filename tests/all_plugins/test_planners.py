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

"""Every planner that the pages offer runs a small operation to its end."""

import asyncio
import json
import re

import pytest

from app.objects.c_adversary import DEFAULT_OBJECTIVE_ID
from app.objects.c_obfuscator import Obfuscator
from app.objects.c_operation import Operation
from app.objects.secondclass.c_link import Link
from app.utility.base_world import BaseWorld
from tests.all_plugins.ask_pages import RED, data_svc
from tests.all_plugins.plugin_files import plugins_to_try

OWN = 'small'  # the name of everything that belongs to these operations
VALUE = 'alice'  # the output that every faked command returns, and so the value of every fact that a step finds
# A chain of steps: each command finds a fact that the next command uses, so the steps must run in order. This is why
# the guided planner, which plans towards the facts an operation can reach rather than down the list, runs them all.
# One step has no command for the agent, to show that such a step stops nobody. Each value is (command, fact it finds).
STEPS = dict(
    start=('echo a user', 'host.found.name'),
    without_command=(None, None),
    narrow=('narrow down #{host.found.name}', 'host.found.detail'),
    use=('use #{host.found.detail}', None),
)
COMMANDS = sorted(re.sub(r'#\{[^}]+\}', VALUE, command) for command, found in STEPS.values() if command)
FOUND = next(found for command, found in STEPS.values() if found)  # a fact that a step finds
# What an operation can be after: to run every step, a fact that a step finds, and one that no step finds.
OBJECTIVES = dict(every_step=None, found=dict(target=FOUND, value=VALUE, count=1), never_found=dict(target='no.step.finds.this', value=VALUE, count=1))
FEWEST = 6  # planners on 24 Dec 2026: one of core, five of the stockpile plugin
ROUNDS = 200  # calls of the agent in which a small operation has to end; it needs about 15


async def ask(client, method: str, path: str, **fields) -> dict | list:
    async with client.request(method, '/api/v2/' + path, json=fields or None, headers=RED) as answer:
        assert answer.status == 200, (path, await answer.text())
        return await answer.json()


async def call(client, **fields) -> list[dict]:
    """An agent calls the server. Returns the commands that it gets; nobody runs them."""
    profile = dict(paw=OWN, group=OWN, host=OWN, username=OWN, platform='linux', executors=['sh'], **fields)
    async with client.post('/beacon', data=BaseWorld.encode_string(json.dumps(profile))) as answer:
        return [json.loads(command) for command in json.loads(json.loads(BaseWorld.decode_bytes(await answer.text()))['instructions'])]


async def run(client, planner: str, objective: str, status: int) -> dict:
    """The operation as the pages show it, when it has ended or the agent has called often enough. Each command ends with this status."""
    operation = await ask(client, 'POST', 'operations', name=OWN, group=OWN, auto_close=True, adversary=dict(adversary_id=objective), planner=dict(id=planner))
    for _ in range(ROUNDS):
        for command in await call(client):
            await call(client, results=[dict(id=command['id'], output=BaseWorld.encode_string(VALUE), status=status, pid=1)])
        operation = await ask(client, 'GET', 'operations/' + operation['id'])
        if operation['state'] in Operation.get_finished_states():
            print('ROUND', planner, objective, _)
            break
        await asyncio.sleep(0.01)
    return operation


def commands_of(operation: dict) -> list[str]:
    return [link['plaintext_command'] for link in operation['chain']]


@pytest.fixture
async def client(server, copy_of_caldera, monkeypatch):
    """A server with every plugin, a profile of a few steps for each objective, and an agent. Waiting takes no time."""
    for folder in ('reports_dir', 'exfil_dir'):
        monkeypatch.setitem(BaseWorld._app_configuration['main'], folder, str(copy_of_caldera / folder))
    sleep = asyncio.sleep
    monkeypatch.setattr(asyncio, 'sleep', lambda delay, *args: sleep(min(delay, 0.01), *args))
    await data_svc().store(Obfuscator(name='plain-text', description='', module='app.obfuscators.plain_text'))  # server.py stores it
    basic = 'plugins.stockpile.app.parsers.basic'
    for name, (command, found) in STEPS.items():
        parsers = [dict(module=basic, parserconfigs=[dict(source=found)])] if found else []
        executor = dict(name='sh', platform='linux', parsers=parsers, **(dict(command=command) if command else dict(code='own')))
        await ask(server, 'POST', 'abilities', ability_id=name, name=name, tactic='discovery', technique_id='T1033', technique_name=name, executors=[executor])
    for name, goal in OBJECTIVES.items():
        objective = (await ask(server, 'POST', 'objectives', name=name, description=name, goals=[goal]))['id'] if goal else DEFAULT_OBJECTIVE_ID
        await ask(server, 'POST', 'adversaries', adversary_id=name, name=name, description=name, objective=objective, atomic_ordering=list(STEPS))
    await call(server)
    return server


@pytest.fixture
async def planners(client):
    """What the pages offer -> id."""
    if 'stockpile' not in plugins_to_try():
        pytest.skip('The stockpile plugin cannot start here')
    found = {planner['name']: planner['id'] for planner in await ask(client, 'GET', 'planners')}
    assert len(found) >= FEWEST, found
    return found


class TestPlannersThatAreOffered:

    async def test_every_planner_runs_every_step(self, client, planners):
        """Each step finds a fact the next one uses, so every planner runs them all; the step without a command stops nobody."""
        for name, planner in planners.items():
            operation = await run(client, planner, 'every_step', Link().states['SUCCESS'])
            assert (operation['planner']['name'], operation['state'], operation['stopped_because'], sorted(commands_of(operation))) == \
                (name, 'finished', '', sorted(COMMANDS)), name

    @pytest.mark.parametrize('result', ['ERROR', 'SUCCESS'])
    async def test_every_planner_reaches_the_end(self, client, planners, result):
        """Whatever the objective is, whether the commands work or not, and with the results of earlier operations at hand."""
        ended = {(name, objective): await run(client, planner, objective, Link().states[result])
                 for objective in [*OBJECTIVES, *OBJECTIVES] for name, planner in planners.items()}
        assert {of: (operation['state'], operation['stopped_because']) for of, operation in ended.items()} == dict.fromkeys(ended, ('finished', ''))
        print({of: commands_of(operation) for of, operation in ended.items()})
