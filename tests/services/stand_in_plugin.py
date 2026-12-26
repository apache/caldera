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
"""A plugin with one piece of every kind that core calls while an operation runs. test_errors_of_plugins.py lets each piece fail."""
import sys

from app.objects.c_data_encoder import DataEncoder
from app.objects.secondclass.c_fact import Fact
from app.objects.secondclass.c_relationship import Relationship
from app.utility.base_obfuscator import BaseObfuscator

NAME = 'stand-in'


class LogicalPlanner:
    def __init__(self, operation, planning_svc, stopping_conditions=()):
        self.operation, self.planning_svc, self.stopping_conditions = operation, planning_svc, stopping_conditions
        self.stopping_condition_met, self.next_bucket = False, 'discovery'

    async def execute(self):
        await self.planning_svc.execute_planner(self)

    async def discovery(self):
        await self.planning_svc.exhaust_bucket(self, 'discovery', self.operation)
        self.next_bucket = None


class Requirement:
    def __init__(self, requirement_info):
        pass

    async def enforce(self, link, operation):
        return True


class Obfuscation(BaseObfuscator):
    supported_platforms = dict(linux=['sh'])

    def __init__(self, agent):
        super().__init__(agent)

    def sh(self, link, **_):
        return 'hidden %s' % link.raw_command


class Parser:
    def __init__(self, parser_info):
        pass

    def parse(self, blob):
        return [Relationship(source=Fact('found.by.parser', blob))]


class LearningParser:
    def parse(self, blob):
        return [Fact('found.by.learning', blob)]


class Output:
    """The hook of Ability for what a command has printed."""

    async def postprocess(self, data):
        return data.decode()


class Packer:
    def __init__(self, file_svc):
        pass

    async def pack(self, filename, contents):
        return filename, contents


class Encoder(DataEncoder):
    def encode(self, data, **_):
        return data

    def decode(self, data, **_):
        return data


class Variables:
    def is_global_variable(self, variable):
        return variable == 'known.elsewhere'


async def make_command(ability, executor):
    executor.command = 'run what was built'


async def make_payload(headers):
    return 'plain.txt', 'plain.txt'


async def make_payload_of_kind(services, headers):
    return 'plain.txt', 'plain.txt'


def listen(event, **kwargs):
    pass


async def enable(services: dict) -> None:
    """Make the pieces known that core does not find by the name of their module."""
    from app.objects.c_ability import Ability
    from app.objects.secondclass.c_executor import Executor
    Executor.HOOKS[NAME] = make_command
    Ability.HOOKS['sh'] = Output()
    services['file_svc'].packers[NAME] = sys.modules[__name__]
    await services['file_svc'].add_special_payload('made.bin', make_payload)
    await services['file_svc'].add_special_payload('.made', make_payload_of_kind)
    await services['data_svc'].store(Encoder(NAME, ''))
    services['planning_svc'].add_global_variable_owner(Variables())
    services['learning_svc'].parsers.append(LearningParser())
    await services['event_svc'].register_global_event_listener(listen)
