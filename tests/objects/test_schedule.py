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

import calendar
import itertools
from datetime import datetime

import pytest
from croniter import croniter

from app.objects.c_schedule import Schedule

# The first and the last value of each field, and its names from the second value on, as cron has them. Day 7 is Sunday too.
FIELDS = dict(
    minute=(0, 59, []),
    hour=(0, 23, []),
    day=(1, 31, []),
    month=(1, 12, list(calendar.month_abbr)[1:]),
    weekday=(0, 7, [calendar.day_abbr[day - 1] for day in range(7)]))
STEPS = ['', '/1', '/2', '/3', '/5', '/30']


def _entries(first, last, names):
    """Every form an entry of a field can have, at both ends and in the middle, with the values that cron takes it for."""
    some = sorted({first, first + 1, (first + last) // 2, last - 1, last})
    ranges = [('*', first, last)] + [('%d-%d' % pair, *pair) for pair in itertools.combinations_with_replacement(some, 2)]
    ranges += [('%s-%s' % (name, name), number, number) for number, name in enumerate(names, first)]
    singles = [(str(number), number) for number in some] + [(name, number) for number, name in enumerate(names, first)]
    for step in STEPS:
        width = int(step[1:] or 1)
        for text, low, high in ranges:
            yield text + step, set(range(low, high + 1, width))
        for text, number in singles:
            yield text + step, set(range(number, last + 1, width)) if step else {number}


class TestSchedule:

    @pytest.mark.parametrize('field', FIELDS)
    def test_every_form_of_an_entry_has_the_meaning_it_has_in_cron(self, field):
        first, last, names = FIELDS[field]
        place, same = list(FIELDS).index(field), 7 if field == 'weekday' else 100
        entries = dict(_entries(first, last, names))
        entries.update({'%s,%s' % (one, two): entries[one] | entries[two] for one, two in itertools.pairwise(list(entries))})
        assert len(entries) >= 240
        wrong = {}
        for text, meant in entries.items():
            fields = ['0'] * 2 + ['*'] * 3
            fields[place] = text
            schedule = Schedule(schedule=' '.join(fields), task=None)
            assert croniter.is_valid(schedule.schedule), schedule.schedule
            read = croniter(schedule.cron, datetime(2026, 12, 23)).expanded[place]
            read = {value % same for value in (range(first, last + 1) if '*' in read else read)}
            if read != {value % same for value in meant}:
                wrong[text] = read
        assert wrong == {}

    @pytest.mark.parametrize('text', ['4 3 * * *', '*/15 * * * *', '0 9-17/2 1,15 JAN-MAR MON-FRI', '0 0 L * *', '0 0 * * fri#2',
                                      '0 0 * * L5', '@daily', '0 0 * * 0 30', '0 0 1 1 * 0 2030/2'])
    def test_any_other_text_stays_as_it_is(self, text):
        assert Schedule(schedule=text, task=None).cron == text
