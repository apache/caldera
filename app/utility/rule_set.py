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

import re
from enum import Enum
import ipaddress

# 10.0.0.5:445 or [2001:db8::5]:445. Without the brackets, 2001:db8::5:445 is an address of its own.
ADDRESS_WITH_PORT = re.compile(r'(?P<address>[0-9.]+|\[[^]]+\]):(?P<port>[0-9]{1,5})')
HIGHEST_PORT = 65535
# fe80::1%en0 or fe80::1%en0/64. The library ipaddress would take any text after the '%' for the zone.
ADDRESS_WITH_ZONE = re.compile(r'[^%]+%[0-9A-Za-z._~-]+(/[0-9]+)?')


class RuleAction(Enum):
    ALLOW = 1
    DENY = 0


class RuleSet:
    """The rules of a fact source, which decide the facts that may be put into commands. Planning uses it to filter the values for a variable."""

    def __init__(self, rules):
        self.rules = rules

    async def is_fact_allowed(self, fact):
        """
        The last rule that matches the value decides, and a value that no rule matches is allowed.

        A rule with an address or a network is compared by address with a value that is an address, an address with a
        port or a network. A network is allowed only when each of its addresses is. Everything else is compared as text.
        """
        value = self._addresses_of_fact(fact)
        rules = [(rule, self._addresses_of_rule(rule) if value else None) for rule in await self._applicable_rules(fact)]
        if value is None:
            return await self._is_allowed_at(None, fact, rules)
        # Within a network the answer changes only where the addresses of a rule begin or end.
        parts = [network for _, network in rules if network and network[0] in value and network[-1] in value]
        for address in {value[0], *(part[0] for part in parts), *(part[-1] + 1 for part in parts if part[-1] != value[-1])}:
            if not await self._is_allowed_at(address, fact, rules):
                return False
        return True

    async def _is_allowed_at(self, address, fact, rules):
        """Go through the rules in order and return whether the last one that matches allows the fact; True if none matches.

        :param address: the address to look at when the value of the fact is an address or a network, else None
        :param fact: the fact, whose value is compared as text with the rules that have no network
        :param rules: pairs of a rule and its network, or None in place of the network
        """
        allowed = True
        for rule, network in rules:
            if network is None:
                matches = await self._is_regex_rule_match(rule, fact)
            else:
                matches = address in network    # Compared as text, '10.0.0.1' would also match '10.0.0.10'.
            if matches:
                allowed = await self._rule_judgement(rule.action)
        return allowed

    async def _applicable_rules(self, fact):
        applicable_rules = []
        for rule in self.rules:
            if rule.trait == fact.trait:
                applicable_rules.append(rule)
        return applicable_rules

    async def apply_rules(self, facts):
        if await self._has_rules():
            valid_facts = []
            for fact in facts:
                if await self.is_fact_allowed(fact):
                    valid_facts.append(fact)
            return [valid_facts]
        else:
            return [facts]

    async def _has_rules(self):
        return len(self.rules)

    @staticmethod
    async def _rule_judgement(action):
        if action.value == RuleAction.DENY.value:
            return False
        return True

    @staticmethod
    async def _is_regex_rule_match(rule, fact):
        """Return the match of the pattern in rule.match at the beginning of the fact's value as text, or None."""
        return re.match(rule.match, str(fact.value))

    def _addresses_of_rule(self, rule):
        """The addresses that a rule is for, or None when it is a pattern for the text."""
        # 'fe80::' stays the rule for all that begins like this, and a zone (fe80::1%en0) is lost when addresses are compared.
        if rule.match.endswith('::') or '%' in rule.match:
            return None
        return self._addresses(rule.match)

    def _addresses_of_fact(self, fact):
        """The addresses that a value stands for, with or without a port, or None when it is any other text."""
        value = str(fact.value).strip()    # as it is put into a command
        with_port = ADDRESS_WITH_PORT.fullmatch(value)
        if with_port and int(with_port['port']) <= HIGHEST_PORT:
            value = with_port['address']
        # 10.0.0.5/24 names the whole network too.
        return self._addresses(value, strict=False)

    @staticmethod
    def _addresses(text, strict=True):
        """A network for the text of a network or of an address (then it has this one address), or None."""
        in_brackets = text.startswith('[') and text.endswith(']')
        if in_brackets:
            text = text[1:-1]
        if '%' in text and not ADDRESS_WITH_ZONE.fullmatch(text):
            return None
        try:
            network = ipaddress.ip_network(ipaddress.IPv6Address(text) if in_brackets else text, strict=strict)
        except ValueError:
            return None
        # ::ffff:10.0.0.5 is another way to write 10.0.0.5.
        in_ipv4 = getattr(network[0], 'ipv4_mapped', None)
        if in_ipv4:
            return ipaddress.ip_network((in_ipv4, in_ipv4.max_prefixlen - network.max_prefixlen + network.prefixlen))
        return network
