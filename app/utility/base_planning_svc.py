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

import copy
import itertools
import logging
import pickle
import re
from base64 import b64decode

from app.objects.secondclass.c_fact import doubles_quotes, stands_in_quotes
from app.utility.base_service import BaseService
from app.utility.base_obfuscator import CannotObfuscateError
from app.utility.rule_set import RuleSet


class BasePlanningService(BaseService):
    """Makes links that an agent can run from links with variables: fills in facts, checks requirements, obfuscates, and leaves out what was done.

    PlanningService extends it. An agent uses it for abilities that it gets without an operation.
    """

    # Matches facts/variables.
    # Group 1 returns the trait, including any limits
    # Ex: '#{server.malicious.url}' => 'server.malicious.url'
    # Ex: '#{host.file.path[filters(technique=T1005,max=3)]}' => 'host.file.path[filters(technique=T1005,max=3)]'
    re_variable = re.compile(r'#{(.*?)}', flags=re.DOTALL)

    # Matches facts/variables that contain limits, denoted by brackets in the fact name.
    # Ex: Matches '#{host.file.path[filters(technique=T1005,max=3)]}'
    # Ex: Does not match: '#{server.malicious.url}'
    # Ex: Does not match: '#{server.malicious.url} ${list[0]}'
    # Ex: Does not match: '#{host.file.path[filters(max=1)][0]}', because a limit is the last thing in its variable
    # Group 1 returns the variable. The pattern takes the rest of the line too, so only the first limit of a command counts,
    # which is one line when it is planned.
    re_limited = re.compile(r'(#{[^{}\n]+\[filters\([^{}\[\n]+\)\]}).*')

    # Matches the trait of a limited fact
    # Group 0 returns the trait excluding any limits
    # Ex: Does not match non-limited fact '#{server.malicious.url}'
    # Ex: #{host.file.path[filters(technique=T1005,max=3)]} => 'host.file.path'
    re_trait = re.compile(r'(?<=\{).+?(?=\[)')

    # Matches trait limits.
    # Group 0 returns the specific filters.
    # Ex: '#{host.file.path[filters(technique=T1005,max=3)]}' => 'technique=T1005,max=3'
    re_index = re.compile(r'(?<=\[filters\().+?(?=\)\])')

    def __init__(self, global_variable_owners=None):
        """Base class for Planning Service

        Args:
            global_variable_owners: List of objects/classes that expose an is_global_variable() method that accepts
                an 'unwrapped' variable string (e.g. 'foo.bar.baz' and NOT '#{foo.bar.baz}') and returns True if
                it is a global variable.
        """
        self._global_variable_owners = list(global_variable_owners or ())
        self._cached_requirement_modules = {}

    def add_global_variable_owner(self, global_variable_owner):
        """Adds a global variable owner to the internal registry.

        These will be used for identification of global variables when performing variable-fact substitution.

        Args:
            global_variable_owner: An object that exposes an is_global_variable(...) method and accepts a string
                containing a bare/unwrapped variable.
        """
        self._global_variable_owners.append(global_variable_owner)

    def is_global_variable(self, variable):
        return any(x.is_global_variable(variable) for x in self._global_variable_owners)

    async def trim_links(self, operation, links, agent, notes=None):
        """
        Trim links in supplied list. Where 'trim' entails:
            - adding all possible test variants
            - removing completed links (i.e. agent has already completed)
            - removing links that did not have template fact variables replaced by fact values

        :param operation:
        :param links:
        :param agent:
        :param notes: list that gets (step id, ability id, paw, code, text) for every step whose links are all removed
        :return: trimmed list of links
        """
        links[:] = await self.add_test_variants(links, agent, facts=await operation.all_facts(), rules=operation.rules, operation=operation,
                                                trim_unset_variables=True, trim_missing_requirements=True, notes=notes)
        links = await self._obfuscate_links(agent, operation.obfuscator, links, notes)
        links = await self.remove_completed_links(operation, agent, links, notes)
        return links

    async def add_test_variants(self, links, agent, facts=(), rules=(), operation=None,
                                trim_unset_variables=False, trim_missing_requirements=False, notes=None):
        """
        Create a list of all possible links for a given set of templates

        :param links:
        :param agent:
        :param facts:
        :param rules:
        :param operation:
        :param trim_unset_variables:
        :param trim_missing_requirements:
        :param notes: see trim_links()
        :return: updated list of links
        """
        link_variants = []
        rule_set = RuleSet(rules=rules)

        for link in links:
            try:
                decoded_test = agent.replace(link.command, file_svc=self.get_service('file_svc'))
                # In the order of the command, because a set has another one after each start of the server
                variables = list(dict.fromkeys(x for x in re.findall(self.re_variable, decoded_test) if not self.is_global_variable(x)))
            except Exception as ex:
                logging.error('The variables of the ability %s could not be checked: %r' % (link.ability.ability_id, ex))
                self._note(notes, link, link.ability, agent, 'no_command', 'The variables could not be checked: %s' % self.describe_error(ex))
                continue

            if not link.host:
                link.host = agent.host  # Required to allow host specific parsers to work

            if not variables:
                # apply_id() modifies link.command so the order of these operations matter
                link.command = self.encode_string(decoded_test)
                link.apply_id(agent.host)
                unset = re.findall(self.re_variable, self.decode_bytes(link.command))
                if unset and trim_unset_variables:
                    self._note(notes, link, link.ability, agent, 'value_missing', 'No value for %s' % ', '.join(sorted(set(unset))))
                continue

            # A trait that the profile step sets never gets its value from the known facts.
            link_facts = [f for f in link.step_facts.values() if f] + [f for f in facts if f.trait not in link.step_facts]
            relevant_facts = await self._build_relevant_facts(variables, link_facts)
            valid_facts = [await self._trim_by_limit(
                decoded_test,
                (await rule_set.apply_rules(facts=fact_set))[0]
            ) for fact_set in relevant_facts]
            combos = list(itertools.product(*valid_facts))

            if trim_unset_variables:
                combos = [combo for combo in combos if not await self._has_unset_variables(combo, variables)]
                if not combos:
                    self._note(notes, link, link.ability, agent,
                               *self._explain_missing_values(link, agent, variables, relevant_facts, valid_facts))
            if trim_missing_requirements and combos:
                missing = await self._get_missing_requirements(link, combos, operation)
                combos = [combo for combo, module in zip(combos, missing) if module is None]
                if not combos:
                    self._note(notes, link, link.ability, agent, 'condition_not_met',
                               'Condition not met: %s' % ', '.join(sorted(set(missing))))

            different = {}  # the same value can be known twice, given and found by an agent: that makes one command
            for combo in combos:
                different.setdefault(tuple(fact.unique for fact in combo), combo)

            for combo in different.values():
                try:
                    copy_test = copy.copy(decoded_test)
                    variant, score, used = await self._build_single_test_variant(copy_test, combo, link.executor.name)

                    copy_link = pickle.loads(pickle.dumps(link))    # nosec
                    copy_link.command = self.encode_string(variant)
                    copy_link.score = score
                    copy_link.used.extend(used)
                    copy_link.apply_id(agent.host)
                    link_variants.append(copy_link)
                except Exception as ex:
                    logging.error('Could not create test variant: %s.\nLink=%s' % (ex, link.__dict__))
                    self._note(notes, link, link.ability, agent, 'no_command', 'The command could not be built, see the server log')

        if trim_unset_variables:
            links = await self.remove_links_with_unset_variables(links)

        return links + link_variants

    @staticmethod
    async def remove_completed_links(operation, agent, links, notes=None):
        """
        Remove any links that have already been completed by the operation for the agent

        :param operation:
        :param links:
        :param agent:
        :param notes: see trim_links()
        :return: updated list of links
        """
        completed_links = [lnk for lnk in operation.chain if lnk.paw == agent.paw and (lnk.finish or lnk.can_ignore())]

        def is_completed(link):
            """Tell if this link is already finished or discarded for the agent.

            One of a profile step is compared only with links of the same step, by the values that it uses or by its command.
            """
            if link.step_id is None:
                return any(link == done for done in completed_links if done.step_id is None)
            return any(link.used_the_same(done) or link.plaintext_command == done.plaintext_command
                       for done in completed_links if done.step_id == link.step_id)

        singleton_links = await BasePlanningService._list_historic_duplicate_singletons(operation)

        remaining = []
        for lnk in links:
            ran = next((x for x in singleton_links if lnk.command == x.command), None)
            if lnk.ability.repeatable or not (is_completed(lnk) or ran):
                remaining.append(lnk)
            elif ran:
                BasePlanningService._note(notes, lnk, lnk.ability, agent, 'already_done', 'Already done on %s' % (ran.host or ran.paw))
        return remaining

    @staticmethod
    async def remove_links_with_unset_variables(links):
        """
        Remove any links that contain variables that have not been filled in.

        :param links:
        :return: updated list of links
        """
        links[:] = [s_link for s_link in links if not
                    BasePlanningService.re_variable.findall(b64decode(s_link.command).decode('utf-8'))]
        return links

    async def _has_unset_variables(self, combo, variable_set):
        variables_present = [any(c.name in var for c in combo) for var in variable_set]
        return not all(variables_present)

    @staticmethod
    def _note(notes, step, ability, agent, code, text):
        """
        Keep why a step gives an agent no link, if the caller asked for it

        :param notes: list of the caller, or None
        :param step: profile step, or a link of it; None if the profile has no steps with their own values
        """
        if notes is not None:
            notes.append((step.step_id if step else None, ability.ability_id, agent.paw, code, text))

    @staticmethod
    def _explain_missing_values(link, agent, variables, relevant_facts, valid_facts):
        """
        Tell why the variables of a link cannot be filled in

        :return: code and text for the notes
        """
        traits = [variable.split('[')[0] for variable in variables]
        missing = sorted(set(trait for trait, known in zip(traits, relevant_facts) if not known))
        if any(trait in link.step_facts for trait in missing):
            only_elsewhere = [trait for trait in missing if trait in link.step_facts]
            return 'value_missing', 'The step has no value for %s on %s' % (', '.join(only_elsewhere), agent.platform)
        if missing:
            return 'value_missing', 'No value for %s' % ', '.join(missing)
        blocked = sorted(set(trait for trait, valid in zip(traits, valid_facts) if not valid))
        return 'value_blocked', 'All values for %s are blocked by a rule' % ', '.join(blocked)

    async def _get_missing_requirements(self, link, combos, operation):
        """
        Get for each of the combos the module of the first requirement that the link does not meet with these facts, or None.
        If one cannot be checked, the link meets it with no combo: it is not for core to say that the condition does not matter.
        """
        try:
            return [await self._get_missing_requirement(link, combo, operation) for combo in combos]
        except Exception as ex:
            logging.error('The conditions of the ability %s could not be checked: %r' % (link.ability.ability_id, ex))
            return ['it could not be checked: %s' % self.describe_error(ex)] * len(combos)

    async def _get_missing_requirement(self, link, combo, operation):
        """
        Get the module of the first requirement that the link does not meet with these facts, or None
        """
        copy_used = list(link.used)
        link.used.extend(combo)
        missing = None if link.cleanup else await self._find_unmet_requirement(link, operation)
        link.used = copy_used
        return missing

    @staticmethod
    async def remove_links_above_visibility(links, operation):
        links[:] = [s_link for s_link in links if operation.visibility >= s_link.visibility.score]
        return links

    async def _obfuscate_links(self, agent, obfuscator, links, notes=None):
        """
        Obfuscate the command of each link. One that cannot be obfuscated is left out, because it must not run in plain text.
        """
        obfuscated = []
        for link in links:
            try:
                obfuscated += await self.obfuscate_commands(agent, obfuscator, [link])
            except Exception as ex:
                logging.error('The obfuscator %s could not change the command of the ability %s: %r' % (obfuscator, link.ability.ability_id, ex))
                # The text of any other error can hold the command, whole or in part, and must not make it readable.
                reason = str(ex) if isinstance(ex, CannotObfuscateError) else '%s, see the server log' % type(ex).__name__
                self._note(notes, link, link.ability, agent, 'no_command', 'The obfuscator %s could not change the command: %s' % (obfuscator, reason))
        return obfuscated

    async def obfuscate_commands(self, agent, obfuscator, links):
        """Change the commands of links with an obfuscator. `plaintext_command` of each link keeps the command as it was before.

        :param agent: the agent that is to run the commands
        :param obfuscator: the name of the obfuscator
        :param links: list of Link, changed in place
        :return: the same list
        :raises CannotObfuscateError: the obfuscator is not on the server, or does not know the shell of a link on the platform of the agent
        """
        found = await self.get_service('data_svc').locate('obfuscators', match=dict(name=obfuscator))
        if not found:
            raise CannotObfuscateError('it is not on the server')
        mod = found[0].load(agent)
        for s_link in links:
            s_link.plaintext_command = s_link.command
            s_link.command = self.encode_string(mod.run(s_link))
        return links

    @staticmethod
    async def _list_historic_duplicate_singletons(operation):
        """
        Generate a list of successfully run singleton abilities for a given operation
        :param operation: Operation to scan
        :return: List of command hashes for succeeded singleton abilities
        """
        singleton = [k for k in operation.chain if k.status == k.states['SUCCESS'] and k.ability.singleton]
        return [x for x in singleton if x]

    @staticmethod
    async def _remove_links_of_duplicate_singletons(agent_links):
        """
        Filter links across agents
        :param agent_links: array of agent links
        :return: Flattened, filtered list of links
        """

        links = []
        parallel_list = []
        for agent_list in agent_links:
            for individual_link in agent_list:
                if not individual_link.ability.singleton:
                    links.append(individual_link)
                else:
                    compare = (individual_link.command_hash if individual_link.command_hash else
                               individual_link.command)
                    if compare not in parallel_list:
                        parallel_list.append(compare)
                        links.append(individual_link)
        return links

    @staticmethod
    async def _build_single_test_variant(copy_test, combo, executor):
        """
        Replace all variables with facts from the combo to build a single test variant
        """
        score, used, facts = 0, list(), dict()
        for var in combo:
            score += (score + var.score)
            used.append(var)
            facts.setdefault(var.trait, var)

        def fill_in(variable):
            """Return the value to put in the place of a variable, a match of the pattern below, escaped for the shell and the quotes that it stands in."""
            before = copy_test[:variable.start()]
            in_quotes = stands_in_quotes(before, executor, [fact.value for fact in facts.values()])
            return facts[variable.group(1)].escaped(executor, in_quotes, doubles_quotes(before, executor))

        if facts:
            # Matches a complete fact with one of the given traits
            # Ex: Matches ${a}
            # Ex: Matches ${a.b.c}
            # Ex: Matches ${a.b.c[filters(max=3)]}
            pattern = r'#{(%s)(?=[\[}]).*?}' % '|'.join(map(re.escape, facts))
            copy_test = re.sub(pattern, fill_in, copy_test, flags=re.DOTALL)
        return copy_test, score, used

    @staticmethod
    def _is_fact_bound(fact):
        return not fact['link_id']

    @staticmethod
    async def _build_relevant_facts(variables, facts):
        """
        Create a list of facts which are relevant to the given ability's defined variables

        Returns: (list) of lists, with each inner list providing all known values for the corresponding fact trait
        """
        relevant_facts = []
        for v in variables:
            variable_facts = []
            for fact in [f for f in facts if f.trait == v.split('[')[0]]:
                variable_facts.append(fact)
            relevant_facts.append(variable_facts)
        return relevant_facts

    async def _find_unmet_requirement(self, link, operation):
        """
        enforce any defined requirements on the link; returns the module of the first one that is not met, or None
        """
        for req_inst in link.ability.requirements:
            if req_inst.module not in operation.planner.ignore_enforcement_modules:
                for rel_match in req_inst.relationship_match:
                    requirements_info = dict(module=req_inst.module, enforcements=rel_match)
                    cache_key = str(requirements_info)
                    if cache_key not in self._cached_requirement_modules:
                        self._cached_requirement_modules[cache_key] = await self.load_module('Requirement', requirements_info)
                    requirement = self._cached_requirement_modules[cache_key]
                    if not await requirement.enforce(link, operation):
                        return req_inst.module
        return None

    async def _trim_by_limit(self, decoded_test, facts):
        """Apply a filter in a command, such as #{trait[filters(max=3)]}, to the known values of one variable. Only the first one on each line counts.

        :param decoded_test: the command as plain text
        :param facts: the facts that the variable can have
        :return: copies of the facts that pass the filter for their trait; `facts` as it is if no filter is for them or none of them passes
        """
        limited_facts = []
        for limit in re.findall(self.re_limited, decoded_test):
            trait_match = re.search(self.re_trait, limit)
            limit_definitions = re.search(self.re_index, limit)
            if not (trait_match and limit_definitions):
                # Not a '#{trait[filters(...)]}' limit (e.g. a bracket in the command itself):
                # there is nothing to trim, so leave the command alone.
                continue
            limited = pickle.loads(pickle.dumps(facts))     # nosec
            trait = trait_match.group(0).split('#{')[-1]
            for limiter in limit_definitions.group(0).split(','):
                limited = self._apply_limiter(trait=trait, limiter=limiter.split('='), facts=limited)
            if limited:
                limited_facts.extend(limited)
        if limited_facts:
            return limited_facts
        return facts

    @staticmethod
    def _apply_limiter(trait, limiter, facts):
        if limiter[0] == 'max':
            return sorted([f for f in facts if f.trait == trait], key=lambda k: (-k.score))[:int(limiter[1])]
        if limiter[0] == 'technique':
            return [f for f in facts if f.technique_id == limiter[1]]
