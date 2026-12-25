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
import itertools
import re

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

    async def test_is_fact_allowed(self):
        assert (not await self.rs.is_fact_allowed(self.fact1))
        assert await self.rs.is_fact_allowed(self.fact2)
        assert await self.rs.is_fact_allowed(self.fact3)

    async def test_smaller_subnet(self):
        assert not await self.rs.is_fact_allowed(self.fact4)

    async def test_larger_subnet(self):
        assert not await self.rs.is_fact_allowed(self.fact5)

    async def test_same_subnet(self):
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

    @pytest.mark.parametrize('rules, value, allowed', [
        ([('DENY', '10.0.0.0/24')], '10.0.0.5:445', False),
        ([('DENY', '10.0.0.0/24')], '10.0.1.5:445', True),
        ([('DENY', '.*'), ('ALLOW', '10.0.0.1')], '10.0.0.1:445', True),
        ([('DENY', '.*'), ('ALLOW', '10.0.0.1')], '10.0.0.10:445', False),
        ([('DENY', '10.0.0.1')], '10.0.0.0/24', False),
        ([('DENY', '10.0.0.1')], '10.0.0.16/28', True),
        ([('DENY', '.*'), ('ALLOW', '10.0.0.0/25')], '10.0.0.0/24', False),
        ([('DENY', '.*'), ('ALLOW', '10.0.0.0/25'), ('ALLOW', '10.0.0.128/25')], '10.0.0.0/24', True),
        ([('DENY', '2001:db8::/64')], '2001:db8::5', False),
        ([('DENY', '2001:db8::5')], '[2001:DB8::5]:445', False),
        ([('DENY', '2001:db8::5')], '2001:db8::50', True),
        ([('DENY', '::/96')], '10.0.0.5', True),    # As plain numbers, one would hold the other.
        ([('DENY', '10.0.0.0/24')], '::a00:5', True),
    ])
    async def test_value_is_judged_by_its_addresses(self, rules, value, allowed):
        assert await _is_allowed([Rule(trait='ip', action=RuleAction[action], match=match) for action, match in rules], value) == allowed

    async def test_value_that_is_a_number(self):
        assert await _is_allowed([Rule(trait='ip', action=RuleAction.DENY, match='10.0.0.1')], 445)


async def _is_allowed(rules, value):
    return await RuleSet(rules).is_fact_allowed(Fact(trait='ip', value=value))


ADDRESSES = ('10.0.0.1', '10.0.0.0', '1.1.1.1', '127.0.0.12', '192.168.10.25', '2001:db8::5', 'fe80::1')


def _is_address(text):
    try:
        return bool(ipaddress.ip_address(text))
    except ValueError:
        return False


def _looks_like(text):
    """The addresses that begin like this one or that this one begins with, and the ones next to it."""
    address = ipaddress.ip_address(text)
    found = {text, text[:-1], *('%s%d' % (text, digits) for digits in range(100)), *('%d%s' % (digit, text) for digit in range(1, 10))}
    return {each for each in found if _is_address(each)} | {str(address + step) for step in (-1, 1, 256)}


def _networks_around(text):
    """The networks that hold this address: 32 sizes less the largest ones, down to the address alone."""
    address = ipaddress.ip_address(text)
    step = address.max_prefixlen // 32
    return [ipaddress.ip_network((address, size), strict=False) for size in range(8 * step, address.max_prefixlen + 1, step)]


def _texts(item):
    """Every text that an address or a network has for itself: short, long, in capitals, with a net mask."""
    own = {getattr(item, name) for name in dir(item) if not name.startswith('_') and isinstance(getattr(item, name), str)}
    found = set()
    for text in {*own, *map(str.upper, own)}:
        try:
            found |= {text} if type(item)(text) == item else set()
        except ValueError:
            pass    # A text of another kind, like the name for a reverse look-up.
    return found


def _ways_for_a_rule(network):
    """Every way in which a rule can name these addresses."""
    found = _texts(network)
    if network.version == 4:
        found.add('::ffff:%s/%d' % (network[0], 96 + network.prefixlen))
    if network.num_addresses == 1:
        found |= _texts(network[0])
        if network.version == 4:
            found |= {'::ffff:%s' % text for text in _texts(network[0])}
        found |= {'[%s]' % text for text in found if ':' in text and '/' not in text}
    return found


def _ways_for_a_value(network):
    """Every way in which a value can name these addresses: also with a port, a zone, one address of the network, or spaces around it."""
    found = _ways_for_a_rule(network) | {'%s/%d' % (network[-1], network.prefixlen)}
    if network.version == 6:
        found.add('%s%%%s/%d' % (network[-1], ZONE, network.prefixlen))
    if network.num_addresses == 1:
        found |= {text.replace(']', '%%%s]' % ZONE) if ']' in text else '%s%%%s' % (text, ZONE) for text in found if ':' in text and '/' not in text}
        found |= {'%s:%d' % (text, port) for text in found for port in PORTS if ']' in text or not re.search('[:/]', text)}
    return found | {' %s\r\n' % text for text in found}


PORTS = (0, 445, 65535)
ZONE = 'Br-lan_2.10~x'    # with every kind of sign that a zone may hold


class TestRuleForAddresses:
    """A rule with an address or a network is for the addresses in it and for no other, whatever they look like as text."""

    @pytest.mark.parametrize('action', RuleAction)
    async def test_rule_is_for_its_addresses_only(self, action):
        networks = [network for address in ADDRESSES for network in _networks_around(address)]
        rules = {**{address: ipaddress.ip_network(address) for address in ADDRESSES}, **{str(network): network for network in networks}}
        facts = {each for address in ADDRESSES for each in _looks_like(address)}
        facts |= {str(network[position]) for network in networks for position in (0, -1)}
        # The first rule says the opposite for everything, so that the second one shows.
        other = next(each for each in RuleAction if each != action)
        wrong = []
        for match, network in rules.items():
            chosen_rules = [Rule(trait='ip', action=other, match='.*'), Rule(trait='ip', action=action, match=match)]
            for value in facts:
                chosen = action if ipaddress.ip_address(value) in network else other
                if await _is_allowed(chosen_rules, value) != (chosen == RuleAction.ALLOW):
                    wrong.append((match, value))
        assert wrong == []
        assert len(rules) >= 100 and len(facts) >= 150

    @pytest.mark.parametrize('some', ('255.255.255.252/30', 'ffff:ffff:ffff:ffff:ffff:ffff:ffff:fffc/126'))
    async def test_network_is_allowed_when_each_of_its_addresses_is(self, some):
        """Every list of three rules for every part of a small network, compared with the last rule for each address alone."""
        some = ipaddress.ip_network(some)
        networks = [network for size in range(some.prefixlen, some.max_prefixlen + 1) for network in some.subnets(new_prefix=size)]
        rules = [(Rule(trait='ip', action=action, match=match), addresses)
                 for action in RuleAction for match, addresses in [('.*', some), *((str(network), network) for network in networks)]]
        wrong, seen = [], set()
        for chosen in itertools.product(rules, repeat=3):
            allowed = {address: next((rule.action == RuleAction.ALLOW for rule, addresses in reversed(chosen) if address in addresses), True)
                       for address in some}
            for network in networks:
                expected = all(allowed[address] for address in network)
                seen.add((network, expected))
                if await _is_allowed([rule for rule, _ in chosen], str(network)) != expected:
                    wrong.append(([(rule.action.name, rule.match) for rule, _ in chosen], str(network)))
        assert wrong == []
        assert len(seen) == 2 * len(networks) == 14

    async def test_every_way_to_write_a_value_or_a_rule_is_judged_alike(self):
        wrong, ways, answers = [], 0, set()
        for address in ADDRESSES:
            around = _networks_around(address)
            for network in {around[-1], around[-2], around[-9]}:
                values = _ways_for_a_value(network)
                ways += len(values)
                for near in {network, network.supernet(), network.supernet(prefixlen_diff=8), *map(ipaddress.ip_network, (network[-1], network[-1] + 1))}:
                    for (first, second), match in itertools.product(itertools.permutations(RuleAction), _ways_for_a_rule(near)):
                        rules = [Rule(trait='ip', action=first, match='.*'), Rule(trait='ip', action=second, match=match)]
                        expected = network.subnet_of(near) if second == RuleAction.ALLOW else not network.overlaps(near)
                        answers.add((second, expected))
                        wrong += [(second.name, match, value) for value in values if await _is_allowed(rules, value) != expected]
        assert wrong == []
        assert ways >= 480 and len(answers) == 4

    async def test_other_text_is_judged_as_text(self):
        """What only holds an address, or is close to one, is compared with the text of the rule and nothing else."""
        around = ('http://%s/', 'user@%s', '%s-20', '%s,%s', '%s %s', '%s:', '%s:x', '%s:65536', '%s:000445', '%s/24:445', '%s/129', '%s/',
                  '[%s', '%s]', '[%s]x', '[[%s]]', '0%s', 'x%s', '%s%', '%s%en0%en1', '%s%en0:445', '%s%en0]', '[%s%en0', '%s%en0,10.0.0.9',
                  '%s%en0 10.0.0.9', '%s%en0\n10.0.0.9', '%s% 10.0.0.9', '%s%en0 10.0.0.9/64', '[%s%en0 10.0.0.9]:445')
        around_ipv4 = ('[%s]', '[%s]:445', '%s:445:445', '%s%en0')    # An IPv6 address stays one in them.
        # No filter here: what the program takes for an address by mistake must stay in the list.
        texts = {text.replace('%s', address) for address in ADDRESSES for text in (*around, *(around_ipv4 if '.' in address else ()))}
        texts |= {'host:445', 'aa:bb:cc:dd:ee:ff', '445', '10.0', '', '::1::', 'a:b'}
        matches = {text for address in ADDRESSES for text in (address, *map(str, _networks_around(address)))} | {'.*', '10', r'.*:445$', r'\d+$'}
        wrong = [(match, text) for match in matches for text in texts
                 if await _is_allowed([Rule(trait='ip', action=RuleAction.DENY, match=match)], text) != (re.match(match, text) is None)]
        assert wrong == []
        assert len(texts) >= 200

    async def test_two_addresses_in_one_value_are_judged_as_text(self):
        """Whatever sign stands between them, except the ones that belong to an address or a zone."""
        signs = [sign for sign in map(chr, range(256)) if not re.match(r'[\w.~:%-]', sign, re.ASCII)]
        wrong, seen = [], 0
        for first, second in itertools.product(ADDRESSES, (ADDRESSES[0], ADDRESSES[-1])):
            matches = {first, second, str(_networks_around(first)[-9]), str(_networks_around(second)[-9])}
            for start, sign, form in itertools.product((first, '%s%%%s' % (first, ZONE)), signs, ('%s', '[%s]', '[%s]:445')):
                text = form % (start + sign + second)
                seen += 1
                wrong += [(match, text) for match in matches
                          if await _is_allowed([Rule(trait='ip', action=RuleAction.DENY, match=match)], text) != (re.match(match, text) is None)]
        assert wrong == []
        assert seen >= 15000

    @pytest.mark.parametrize('match, others, not_others', [
        ('fe80::', ('fe80::1', 'fe80::5:1', 'fe80::/64'), ('fe80:1::1', '10.0.0.1')),
        ('fe80::1%en0', ('fe80::1%en0',), ('fe80::1%en1', 'fe80::1')),
        ('10.0.0.5:445', ('10.0.0.5:445',), ('10.0.0.5:80', '10.0.0.5', '10.0.0.0/24')),
        ('10.0.0.5/24', ('10.0.0.5/24',), ('10.0.0.7', '10.0.0.0/24')),
        ('10.0.0.0/24 ', ('10.0.0.0/24 ',), ('10.0.0.5', '10.0.0.0/24')),
        (r' 10\.', (' 10.0.0.5', ' 10.0.0.5:445'), ('10.0.0.5',)),
    ])
    async def test_rule_that_stays_a_text(self, match, others, not_others):
        rules = [Rule(trait='ip', action=RuleAction.DENY, match=match)]
        assert [await _is_allowed(rules, value) for value in others] == [False] * len(others)
        assert [await _is_allowed(rules, value) for value in not_others] == [True] * len(not_others)
