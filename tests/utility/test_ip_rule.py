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

import ipaddress

import pytest

from app.objects.secondclass.c_fact import Fact
from app.objects.secondclass.c_rule import Rule
from app.utility.rule_set import RuleAction
from app.utility.rule_set import RuleSet


class TestIPRule:
    host1 = '127.0.0.1'
    host2 = '127.0.1.0'
    host3 = '128.0.0.1'
    host4 = '127.0.0.0/23'
    host5 = '127.0.0.0/25'
    subnet1 = '127.0.0.0/24'
    fact1 = Fact(trait='host.ip.address', value=host1)
    fact2 = Fact(trait='host.ip.address', value=host2)
    fact3 = Fact(trait='host.ip.address', value=host3)
    fact4 = Fact(trait='host.ip.address', value=host4)
    fact5 = Fact(trait='host.ip.address', value=host5)
    fact6 = Fact(trait='host.ip.address', value=subnet1)
    rule = Rule(trait='host.ip.address', action=RuleAction.DENY, match=subnet1)
    rs = RuleSet(rules=[rule])

    def test_rule_serialize(self):
        rule_display = self.rule.display
        assert rule_display['trait'] == 'host.ip.address'
        assert rule_display['action'] == 'DENY'
        assert rule_display['match'] == self.subnet1

    def test_rule_deserialize(self):
        rule_serialized = {
            "trait": "host.ip.address",
            "action": "DENY",
            "match": self.subnet1,
        }
        test_rule = Rule.load(rule_serialized)
        assert test_rule.trait == 'host.ip.address'
        assert test_rule.action == RuleAction.DENY
        assert test_rule.match == self.subnet1

    async def test_is_ip_rule_match(self):
        assert await self.rs._is_ip_rule_match(self.rule, self.fact1)
        assert (not await self.rs._is_ip_rule_match(self.rule, self.fact2))
        assert (not await self.rs._is_ip_rule_match(self.rule, self.fact3))

    async def test_is_fact_allowed(self):
        assert (not await self.rs.is_fact_allowed(self.fact1))
        assert await self.rs.is_fact_allowed(self.fact2)
        assert await self.rs.is_fact_allowed(self.fact3)

    async def test_smaller_subnet(self):
        assert (not await self.rs._is_ip_rule_match(self.rule, self.fact4))
        assert await self.rs.is_fact_allowed(self.fact4)

    async def test_larger_subnet(self):
        assert (not await self.rs._is_ip_rule_match(self.rule, self.fact5))
        assert await self.rs.is_fact_allowed(self.fact5)

    async def test_same_subnet(self):
        assert await self.rs._is_ip_rule_match(self.rule, self.fact6)
        assert (not await self.rs.is_fact_allowed(self.fact6))

    async def test_address_rule_does_not_match_longer_address(self):
        rs = RuleSet(rules=[Rule(trait='host.ip.address', action=RuleAction.DENY, match='127.0.0.1')])
        assert not await rs.is_fact_allowed(Fact(trait='host.ip.address', value='127.0.0.1'))
        assert await rs.is_fact_allowed(Fact(trait='host.ip.address', value='127.0.0.10'))
        assert await rs.is_fact_allowed(Fact(trait='host.ip.address', value='127.0.0.123'))

    async def test_allow_single_address_after_deny_all(self):
        rs = RuleSet(rules=[Rule(trait='host.ip.address', action=RuleAction.DENY, match='.*'),
                            Rule(trait='host.ip.address', action=RuleAction.ALLOW, match='10.0.0.1')])
        assert await rs.is_fact_allowed(Fact(trait='host.ip.address', value='10.0.0.1'))
        assert not await rs.is_fact_allowed(Fact(trait='host.ip.address', value='10.0.0.10'))
        assert not await rs.is_fact_allowed(Fact(trait='host.ip.address', value='10.0.0.100'))

    async def test_address_rule_still_denies_network_facts(self):
        rs = RuleSet(rules=[Rule(trait='host.ip.address', action=RuleAction.DENY, match='10.0.0.1')])
        assert not await rs.is_fact_allowed(Fact(trait='host.ip.address', value='10.0.0.1/32'))
        rs = RuleSet(rules=[Rule(trait='host.ip.address', action=RuleAction.DENY, match='10.0.0.0')])
        assert not await rs.is_fact_allowed(Fact(trait='host.ip.address', value='10.0.0.0/24'))

    async def test_regex_rule_still_applies_to_ip_facts(self):
        rs = RuleSet(rules=[Rule(trait='host.ip.address', action=RuleAction.DENY, match='.*'),
                            Rule(trait='host.ip.address', action=RuleAction.ALLOW, match=r'10\.0\.0\.\d+$')])
        assert await rs.is_fact_allowed(Fact(trait='host.ip.address', value='10.0.0.10'))
        assert not await rs.is_fact_allowed(Fact(trait='host.ip.address', value='10.0.1.10'))


ADDRESSES = ('10.0.0.1', '10.0.0.0', '1.1.1.1', '127.0.0.12', '192.168.10.25')


def _is_address(text):
    try:
        return bool(ipaddress.IPv4Address(text))
    except ValueError:
        return False


def _looks_like(text):
    """The addresses that begin like this one or that this one begins with, and the ones next to it."""
    number = int(ipaddress.IPv4Address(text))
    found = {text, text[:-1], *('%s%d' % (text, digits) for digits in range(100)), *('%d%s' % (digit, text) for digit in range(1, 10))}
    return {each for each in found if _is_address(each)} | {str(ipaddress.IPv4Address(number + step)) for step in (-1, 1, 256)}


class TestRuleForAddresses:
    """A rule with an address or a network is for the addresses in it and for no other, whatever they look like as text."""

    @pytest.mark.parametrize('action', RuleAction)
    async def test_rule_is_for_its_addresses_only(self, action):
        networks = [ipaddress.IPv4Network('%s/%d' % (address, size), strict=False) for address in ADDRESSES for size in range(8, 33)]
        rules = {**{address: ipaddress.IPv4Network(address) for address in ADDRESSES}, **{str(network): network for network in networks}}
        facts = {each for address in ADDRESSES for each in _looks_like(address)}
        facts |= {str(network[position]) for network in networks for position in (0, -1)}
        # The first rule says the opposite for everything, so that the second one shows.
        other = next(each for each in RuleAction if each != action)
        wrong = []
        for match, network in rules.items():
            rule_set = RuleSet([Rule(trait='ip', action=other, match='.*'), Rule(trait='ip', action=action, match=match)])
            for value in facts:
                chosen = action if ipaddress.IPv4Address(value) in network else other
                if await rule_set.is_fact_allowed(Fact(trait='ip', value=value)) != (chosen == RuleAction.ALLOW):
                    wrong.append((match, value))
        assert wrong == []
        assert len(rules) >= 100 and len(facts) >= 150
