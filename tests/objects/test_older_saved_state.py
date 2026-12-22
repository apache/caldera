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
import importlib
import inspect
import textwrap
from collections.abc import Mapping, MutableMapping, MutableSequence, MutableSet
from pathlib import Path

from app.utility.base_object import BaseObject

ROOT = Path(__file__).parents[2]

# What the constructor of each class sets in version 5.3.0, so what an object saved by that version has.
SAVED_BY_5_3_0 = dict(
    Ability=(
        '_access _created _executor_map ability_id access additional_info buckets delete_payload description name plugin '
        'privilege repeatable requirements singleton tactic tags technique_id technique_name'),
    Adversary='_access _created adversary_id atomic_ordering description has_repeatable_abilities name objective plugin tags',
    Agent=(
        '_access _created _executor_change_to_assign access architecture available_contacts contact created deadman_enabled '
        'exe_name executors group host host_ip_addrs last_seen last_trusted_seen links location log origin_link_id paw '
        'pending_contact pid platform ppid privilege proxy_chain proxy_receivers server sleep_max sleep_min trusted upstream_dest '
        'username watchdog'),
    DataEncoder='_access _created description name',
    Executor=(
        '_access _created additional_info build_target cleanup code command language name parsers payloads platform timeout '
        'uploads variations'),
    Fact='_access _created collected_by created limit_count links origin_type relationships score source technique_id trait value',
    Goal='_access _created achieved count operator target value',
    Instruction='_access _created command deadman delete_payload executor id payloads sleep timeout uploads',
    Link=(
        '_access _created _pin ability agent_reported_time cleanup collect command command_hash deadman decide executor facts '
        'finish host id jitter output paw pid plaintext_command relationships score status used visibility'),
    Obfuscator='_access _created description module name',
    Objective='_access _created description goals id name',
    Operation=(
        '_access _created access adversary agents auto_close autonomous base_timeout chain finish group id ignored_links jitter '
        'last_ran link_timeout name obfuscator objective planner potential_links rules source start state untrusted_agents '
        'use_learning_parsers visibility'),
    Parser='_access _created module parserconfigs',
    ParserConfig='_access _created custom_parser_vals edge source target',
    Planner=(
        '_access _created allow_repeatable_abilities description ignore_enforcement_modules module name params planner_id plugin '
        'stopping_conditions'),
    Plugin='_access _created access address data_dir description enabled name',
    Relationship='_access _created edge origin score source target',
    Requirement='_access _created module relationship_match',
    Result='_access _created agent_reported_time exit_code id output pid status stderr',
    Rule='_access _created action match trait',
    Schedule='_access _created id schedule task',
    Source='_access _created adjustments facts id name plugin relationships rules',
    Variation='_access _command _created description',
    Visibility='_access _created _score adjustments')


def stored_classes():
    """Every class in app/objects whose objects can be part of the saved state."""
    modules = [importlib.import_module('.'.join(path.relative_to(ROOT).with_suffix('').parts))
               for path in (ROOT / 'app' / 'objects').rglob('c_*.py')]
    return {cls.__name__: cls for module in modules for _, cls in inspect.getmembers(module, inspect.isclass)
            if issubclass(cls, BaseObject) and cls.__module__.startswith('app.objects')}


def set_by_constructor(cls):
    """The attributes that the constructor of a class, or of one of its bases, sets on the object."""
    names = set()
    for base in cls.__mro__:
        if '__init__' in vars(base) and base is not object:
            for node in ast.walk(ast.parse(textwrap.dedent(inspect.getsource(base.__init__)))):
                if isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Store) and getattr(node.value, 'id', '') == 'self':
                    names.add(node.attr)
    return names


class TestOlderSavedState:
    """An object restored from the state of an older version does not run its constructor, so it lacks what was added since."""

    def test_every_new_attribute_has_a_default_on_its_class(self):
        classes = stored_classes()
        compared = set(classes) & set(SAVED_BY_5_3_0)
        added = {(name, attribute) for name in compared for attribute in set_by_constructor(classes[name]) - set(SAVED_BY_5_3_0[name].split())}
        assert len(compared) > 20
        assert {('Agent', '_marked_for_stop'), ('Link', 'step_id'), ('Planner', 'supports_steps')} <= added
        wrong = []
        for name, attribute in sorted(added):
            stored_as = '_%s' % attribute if isinstance(getattr(classes[name], attribute, None), property) else attribute
            if not hasattr(classes[name], stored_as):
                wrong.append('%s.%s: no default on the class' % (name, stored_as))
        assert wrong == []

    def test_no_default_on_a_class_can_be_changed_through_one_object(self):
        """All restored objects share the default, so a list or dict there would pass values from one object to the others."""
        defaults = [(name, attribute, value) for name, cls in stored_classes().items() for attribute, value in vars(cls).items()
                    if not attribute.startswith('__') and not attribute.isupper()]
        assert len(defaults) > 100
        assert ('Link', 'step_facts') in {(name, attribute) for name, attribute, value in defaults if isinstance(value, Mapping)}
        assert [(name, attribute) for name, attribute, value in defaults
                if isinstance(value, (MutableMapping, MutableSequence, MutableSet))] == []
