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

"""What is left of the older interface, for plugins that were written before version 5.4.0, and who still uses it.

All of it goes in the next release. These go with it: this file, app/api/older_api.py except for the answer 410, the default address of
restRequest() in static/js/shared.js, the functions of RestService that FUNCTIONS names with what only they use, such as
gui_modification() of an agent, and name_uses() at the start of a plugin.
"""

import asyncio
import functools
import inspect
import logging
import os
import re
import sys
import traceback
from typing import Callable, NamedTuple, Optional


ADDRESS, DOWNLOAD = '/api/rest', '/file/download_exfil'
LISTS = ('abilities', 'adversaries', 'agents', 'objectives', 'obfuscators', 'operations', 'planners', 'plugins', 'schedules', 'sources')
# What a request to ADDRESS still reads: its `index` -> what to use instead
READS = {
    **{kind: 'GET /api/v2/%s' % kind for kind in LISTS},
    'result': 'GET /api/v2/operations/{id}/links/{link_id}/result, or GET /api/v2/agents/{paw}/links/{link_id}/result. The output is in `result`',
    'exfil_files': 'GET /api/v2/exfil_files',
}
# The functions of the rest service that core itself does not use any more -> what to use instead
FUNCTIONS = {
    'add_manual_command': 'Link.load(...) and operation.add_link(link), or rest_svc.task_agent_with_ability(...)',
    'apply_potential_link': 'await operation.apply(link)',
    'create_schedule': "await data_svc.store(Schedule(schedule='4 3 * * *', task=operation))",
    'delete_ability': "await data_svc.remove('abilities', dict(ability_id=...)), and os.remove(...) of its file",
    'delete_agent': "await data_svc.remove('agents', dict(paw=...))",
    'display_operation_report': 'await operation.report(file_svc=..., data_svc=..., output=...), or operation.event_logs(...)',
    'download_contact_report': 'contact_svc.report.get(name, {})',
    'find_abilities': "await agent.capabilities(await data_svc.locate('abilities'))",
    'get_agent_configuration': "ability.executors and self.get_config(name='agents')",
    'get_link_pin': '(await app_svc.find_link(link_id)).pin',
    'get_potential_links': 'rest_svc.build_potential_abilities(operation), then rest_svc.build_potential_links(...)',
    'list_exfil_files': 'file_svc.list_exfilled_files()',
    'list_payloads': "read the folders: glob.glob('plugins/*/payloads/*') and glob.glob('data/payloads/*')",
    'persist_ability': 'write the yml file, then await data_svc.load_ability_file(file, access)',
    'persist_objective': 'await data_svc.store(Objective(...))',
    'update_agent_data': 'set the values of the agent: agent.group = ..., agent.sleep_max = ...',
    'update_chain_data': 'link = await app_svc.find_link(link_id), then set link.status or link.command',
    'update_operation': 'operation.state = operation.states[...], for the end also operation.finish = self.get_current_timestamp()',
    'update_planner': 'set planner.stopping_conditions, then await data_svc.store(planner)',
}
LATER = 'This goes in the next release. Use instead: %s'

PROGRAM, PAGES = ('.py',), ('.html', '.js', '.mjs', '.vue')
NOT_READ = {'_build', 'data', 'dist', 'docs', 'node_modules', 'payloads', 'test', 'tests'}  # folders of a plugin whose files ask this server for nothing
MOST_PLACES = 10  # in one line of the log
MOST_SENDERS = 100  # lines about somebody who is no plugin: a client that has signed in can give itself any name
MAY_USE = re.compile(rb'rest_svc|api/rest|download_exfil|restRequest')
FUNCTION_CALL = re.compile(r'''(?<![a-zA-Z0-9])_?rest_svc[\s\\'")\]]{0,40}\.(%s)\b''' % '|'.join(FUNCTIONS))
ADDRESS_NAMED = re.compile(r'(?<!\w)/?(%s)(?![\w/-])' % '|'.join(address[1:] for address in (ADDRESS, DOWNLOAD)))
PAGE_CALL = re.compile(r'(?<!function )\brestRequest\s*(?=\()')  # of static/js/shared.js, whose fourth argument is the address
OWN_FUNCTION = re.compile(r'function\s+restRequest\b|\brestRequest\s*=')
SCRIPT_PARTS = re.compile(r'''(["'`])(?:\\.|(?!\1).)*?\1|//[^\n]*|/\*.*?\*/|([(\[{])|([)\]}])|(,)''', re.DOTALL)
METHOD = re.compile(r'\b(get|post|put|patch|delete)\W{1,4}$', re.IGNORECASE)  # of a request, right before its address
FIRST_METHOD = re.compile(r'''\(\s*['"](\w+)''')  # the first argument of that function
INDEX = re.compile(r'''\bindex['"]?\s*:\s*['"](\w+)''')
COMMENT = ('#', '//', '*', '<!--')

_named = set()  # what the log has named since the start


class Use(NamedTuple):
    """A place in a file of a plugin that uses the older interface."""

    file: str
    line: int
    what: str
    method: Optional[str] = None  # that and the next one: of a request, if they stand beside the address
    index: Optional[str] = None

    def __str__(self):
        """The place as the log shows it, with file and line."""
        return '%s, line %d' % (self.file, self.line)


def names_callers(service: type) -> type:
    """Class decorator: the log names once each place that calls one of FUNCTIONS, and what to use there instead."""
    for name, instead in FUNCTIONS.items():
        setattr(service, name, _name_callers(getattr(service, name), instead))
    return service


def _name_callers(function: Callable, instead: str) -> Callable:
    """Wrap a function of the rest service so that the log names each place that calls it, once.

    :param function: Function or coroutine function to wrap
    :param instead: What the log says to use in its place
    :return: Function that passes everything on to the wrapped one and returns what that returns
    """
    @functools.wraps(function)
    def call(*args, **kwargs):  # not a coroutine: one that becomes a task does not know any more who made it
        """Name the caller in the log if it is new, then call the wrapped function with the same args and kwargs."""
        module, file, line = _find_caller(sys._getframe(1))
        if _take_note(function.__name__, file, line):
            who = 'The plugin %s' % module.split('.')[1] if module.startswith('plugins.') else 'Something that is no plugin'
            _write('%s calls rest_svc.%s() (%s, line %d). %s', who, function.__name__, _shorten(file), line, LATER % instead)
        return function(*args, **kwargs)
    return getattr(inspect, 'markcoroutinefunction', lambda same: same)(call)  # new in Python 3.12


def _find_caller(frame) -> tuple[str, str, int]:
    """The nearest place in a plugin on the way to a call, else the place that called."""
    places = ((inner.f_globals.get('__name__') or '', inner.f_code.co_filename, line) for inner, line in traceback.walk_stack(frame))
    first = next(places)
    return first if first[0].startswith('plugins.') else next((place for place in places if place[0].startswith('plugins.')), first)


async def name_request(method: str, address: str, plugin: Optional[str], sender: str, index: Optional[str] = None) -> None:
    """Name in the log who sent a request to the older API: once for each plugin or other sender and each thing that it asks for.

    :param plugin: The plugin whose page sent it, None if it came from somewhere else
    :param sender: What the log says in place of the plugin
    :param index: What it reads, None for a request that is refused
    """
    if not plugin and sum(what[0] is None for what in _named) >= MOST_SENDERS:
        return
    if _take_note(*([plugin] if plugin else [None, sender]), method, address, index):
        uses = await _in_thread(find_uses, plugin) if plugin else []
        places = [str(use) for use in uses if use.what == address and use.method in (method, None)
                  and (use.index in (index, None) if index else method != 'POST' or use.index not in READS)]  # a refused POST is one for something else
        _write('%s asks %s %s %s%s. %s', 'The plugin %s' % plugin if plugin else sender, method, address,
               'for "%s"' % index if index else 'and is refused', _join(places),
               LATER % READS[index] if index else '/api/v2 has taken its place, and /api/docs describes it')


async def name_uses(plugin: str) -> None:
    """Name in the log the files of a plugin that use the older interface."""
    uses = await _in_thread(find_uses, plugin)
    if uses:
        _write('The plugin %s uses the older interface%s. What is left of it goes in the next release, and changes are refused already. '
               '/api/v2 has taken its place, and /api/docs describes it', plugin, _join(['%s: %s' % (use, use.what) for use in uses]))


def find_uses(plugin: str) -> list[Use]:
    """Read the program and the pages of a plugin. It finds the usual ways to write such a call, not each one that there can be."""
    uses = []
    for folder, folders, names in os.walk(os.path.join('plugins', plugin)):
        folders[:] = sorted(name for name in folders if name not in NOT_READ and not name.startswith('.'))
        for name in sorted(names):
            if name.endswith(PROGRAM + PAGES):
                uses += _find_uses_in(os.path.join(folder, name))
    return uses


def _find_uses_in(path: str) -> list[Use]:
    """Find the places in one file of a plugin that use the older interface. Lines that are comments do not count.

    :param path: File with Python code or a part of a web page
    :return: List of Use in the order of the file; empty if the file cannot be read
    """
    try:
        with open(path, 'rb') as file:
            content = file.read()
    except OSError:  # such as a link to a file that is not there
        return []
    if not MAY_USE.search(content):
        return []
    text = content.decode('utf-8', errors='replace')
    found = [(use.start(), '/' + use[1], METHOD.search(text, max(0, use.start() - 20), use.start()), INDEX.search(text, use.end(), use.end() + 200))
             for use in ADDRESS_NAMED.finditer(text)]
    if path.endswith(PROGRAM):
        found += [(use.start(), 'rest_svc.%s()' % use[1], None, None) for use in FUNCTION_CALL.finditer(text)]
    elif not OWN_FUNCTION.search(text):
        found += [(use.start(), ADDRESS, FIRST_METHOD.match(text, use.end()), INDEX.search(text, use.end(), end)) for use in PAGE_CALL.finditer(text)
                  for arguments, end in [_read_arguments(text, use.end())] if arguments and arguments < 4]
    return [Use(path, text.count('\n', 0, start) + 1, what, method and method[1].upper(), index and index[1])
            for start, what, method, index in sorted(found, key=lambda use: use[0])
            if not text[text.rfind('\n', 0, start) + 1:start].lstrip().startswith(COMMENT)]


def _read_arguments(text: str, start: int) -> tuple[int, int]:
    """How many arguments a call in a page has, and where it ends. No arguments if it has no end."""
    depth, commas = 0, 0
    for part in SCRIPT_PARTS.finditer(text, start, start + 20000):
        opens, closes, comma = part.group(2, 3, 4)
        depth += bool(opens) - bool(closes)
        commas += bool(comma) and depth == 1
        if depth == 0:
            return commas + 1, part.end()
    return 0, start


async def _in_thread(work: Callable, *args):
    """Run work, a function that takes a while, with args in a thread and return its result, so that the server goes on meanwhile."""
    return await asyncio.get_running_loop().run_in_executor(None, work, *args)


def _take_note(*what) -> bool:
    """True if the log has not named this yet."""
    is_new = what not in _named
    _named.add(what)
    return is_new


def _join(places: list[str]) -> str:
    """Join places for the end of a line in the log: in brackets, with a number for those above MOST_PLACES. Without places it is empty."""
    shown = places[:MOST_PLACES] + (['%d more' % (len(places) - MOST_PLACES)] if len(places) > MOST_PLACES else [])
    return ' (%s)' % '; '.join(shown) if shown else ''


def _shorten(file: str) -> str:
    """Files of this server without the folder that it is in."""
    return file.removeprefix(os.path.join(os.getcwd(), ''))


def _write(message: str, *values) -> None:
    """Write a warning to the log. The values are put into message as logging does it, and square brackets in them stay text."""
    # Not from the start on: the server turns off each logger that is there when it sets up its own log
    logging.getLogger('older_interface').warning(message, *values, extra=dict(markup=False))
