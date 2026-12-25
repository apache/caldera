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
import calendar
import itertools
import re
from datetime import datetime
from pathlib import Path

import pytest
from croniter import croniter

from app.objects.c_schedule import Schedule, ScheduleSchema

# The first and the last value of each field, the names of its values, and what else the last value is called at the end of a range,
# as cron has them. Day 7 is Sunday too.
FIELDS = dict(
    minute=(0, 59, {}, []),
    hour=(0, 23, {}, []),
    day=(1, 31, {}, ['L']),
    month=(1, 12, dict(enumerate(calendar.month_abbr)), []),
    weekday=(0, 7, {day: calendar.day_abbr[day - 1] for day in range(7)}, ['0', '00', 'Sun']))
STEPS = ['', '/1', '/2', '/03', '/5', '/30']
REFUSED = {'schedule': ['Invalid cron syntax for schedule field.']}


def _entries(first, last, names, ends):
    """Every form an entry of a field can have, with the values that cron takes it for: each value (without names: those at both ends
    and in the middle) in all its spellings, alone, at both ends of a range, and with a step."""
    some = range(first, last + 1) if names else sorted({first, first + 1, (first + last) // 2, last - 1, last})
    spelled = {number: [str(number), '0%d' % number, *filter(None, [names.get(number)])] for number in some}
    ranges = [('*', first, last)] + [
        ('%s-%s' % (one, two), low, high) for low, high in itertools.combinations_with_replacement(some, 2)
        for one in spelled[low] for two in spelled[high] + (ends if high == last and low > first else [])]
    for step in STEPS:
        width = int(step[1:] or 1)
        for text, low, high in ranges:
            yield text + step, set(range(low, high + 1, width))
        for number, texts in spelled.items():
            for text in texts:
                yield text + step, set(range(number, last + 1, width)) if step else {number}


class TestSchedule:

    @pytest.mark.parametrize('field, least', dict(minute=426, hour=426, day=474, month=4434, weekday=2292).items())
    def test_every_form_of_an_entry_has_the_meaning_it_has_in_cron(self, field, least):
        first, last, names, ends = FIELDS[field]
        place, same = list(FIELDS).index(field), 7 if field == 'weekday' else 100
        entries = dict(_entries(first, last, names, ends))
        assert len(entries) >= least  # as many as on 23 Dec 2026
        entries.update({'%s,%s' % (one, two): entries[one] | entries[two] for one, two in itertools.pairwise(list(entries))})
        wrong = {}
        for text, meant in entries.items():
            fields = ['0'] * 2 + ['*'] * 3
            fields[place] = text
            schedule = Schedule(schedule=' '.join(fields), task=None)
            assert ScheduleSchema().validate(dict(schedule=schedule.schedule), partial=True) == {}, schedule.schedule
            read = croniter(schedule.cron, datetime(2026, 12, 23)).expanded[place]
            read = {value % same for value in (range(first, last + 1) if '*' in read else read)}
            if read != {value % same for value in meant}:
                wrong[text] = read
        assert wrong == {}

    @pytest.mark.parametrize('text', ['0 0 0-0 * *', '0 0 * 0-0 *', '0 0 * * fri#2,sat-sat', '60-60 * * * *', '5-5/0 * * * *', '0 0 L-L * *',
                                      '0 0 * mon-mon *', '5-5', ''])
    def test_a_text_that_the_scheduler_cannot_read_is_refused(self, text):
        assert ScheduleSchema().validate(dict(schedule=text), partial=True) == REFUSED

    @pytest.mark.parametrize('field', FIELDS)
    def test_a_number_that_is_too_long_for_int_is_refused(self, field, long_number):
        """In each place of an entry, also when it has only zeros before a valid number."""
        first = FIELDS[field][0]
        accepted = []
        for long, entry in itertools.product((long_number, long_number.replace('9', '0') + str(first)), (
                '{long}', '{long}-{one}', '{one}-{long}', '{long}-{long}', '{long}/2', '{one}/{long}', '{one}-{one}/{long}', '*/{long}', '{one},{long}-{one}')):
            fields = ['0'] * 2 + ['*'] * 3
            fields[list(FIELDS).index(field)] = entry.format(long=long, one=first)
            if ScheduleSchema().validate(dict(schedule=' '.join(fields)), partial=True) != REFUSED:
                accepted.append((entry, long[0]))
        assert accepted == []

    @pytest.mark.parametrize('text', ['4 3 * * *', '*/15 * * * *', '0 9-17/2 1,15 JAN-MAR MON-FRI', '0 0 L * *', '0 0 * * fri#2',
                                      '0 0 * * L5', '@daily', '0 0 * * 0 30', '0 0 1 1 * 0 2030/2'])
    def test_any_other_text_stays_as_it_is(self, text):
        assert Schedule(schedule=text, task=None).cron == text

    def test_croniter_gets_every_schedule_in_the_form_it_reads_as_cron(self):
        app = Path(__file__).resolve().parents[2] / 'app'
        calls = [node for path in app.rglob('*.py') for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))) if isinstance(node, ast.Call)]
        given = [ast.unparse(call) for call in calls if re.search(r'(^|\.)croniter(\.is_valid|\.match|\.match_range|\.expand)?$', ast.unparse(call.func))]
        assert len(given) >= 3  # as many as on 24 Dec 2026
        assert [text for text in given if not re.search(r'croniter[.\w]*\((\w+\.cron\b|cron_for_croniter\()', text)] == []
