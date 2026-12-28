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

"""Whoever finishes a training gets a certificate of its own, with the name, the training and the day."""

import ast
import base64
import json
import re
import zlib
from datetime import date

import pytest

from tests.all_plugins.ask_pages import RED, ask, data_svc
from tests.all_plugins.plugin_files import API

ISSUE = ('POST', API + 'training/certificate/issue')
ISSUE_BYTES = ('POST', API + 'training/certificate/issue-bytes')


class NameNotDrawn(Exception):
    """The certificate is there and complete, except that it shows other signs in place of the name."""


class SameFile(Exception):
    """Two certificates were issued, and both have one file."""


# Only this exact failure is expected. Whatever else goes wrong, such as a server that does not start, is a failure all the same.
NOT_DRAWN = pytest.mark.xfail(strict=True, raises=NameNotDrawn, reason='the font of the certificate has no such letters')


def texts_of_pdf(pdf: bytes) -> list[str]:
    """Every text that the pages of a file made by reportlab draw."""
    texts = []
    for stream in re.findall(rb'stream\r?\n(.*?)endstream', pdf, re.S):
        try:
            page = zlib.decompress(base64.a85decode(b'<~' + stream.strip(), adobe=True))
        except (ValueError, zlib.error):
            continue  # a picture
        texts += [ast.literal_eval('b"%s"' % text.decode('latin-1')).decode('cp1252') for text in re.findall(rb'\((.*?)\) Tj', page)]
    return texts


def finished_certificates() -> list:
    """The certificates of all plugins, as if somebody had done all their exercises."""
    certificates = data_svc().ram['certifications']
    assert len(certificates) >= 2
    for flag in [flag for certificate in certificates for badge in certificate.badges for flag in badge.flags]:
        flag.completed = True
    return certificates


async def issued_links(server, name: str) -> list[str]:
    links = []
    for certificate in finished_certificates():
        status, answer = await ask(server, *ISSUE, dict(certificate=certificate.name, name=name), RED)
        assert status == 200, answer
        links.append(json.loads(answer)['download'])
    return links


@pytest.mark.parametrize('name', ['Jane Doe', 'Zoë Müller', pytest.param('Łukasz Żak', marks=NOT_DRAWN), pytest.param('李雷', marks=NOT_DRAWN)])
async def test_a_certificate_shows_who_got_it_for_what_and_when(server, name):
    without_name = []
    for certificate in finished_certificates():
        days = {date.today()}
        status, answer = await ask(server, *ISSUE_BYTES, dict(certificate=certificate.name, name=name), RED)
        days.add(date.today())  # it can be midnight in between
        assert status == 200, answer
        texts = texts_of_pdf(base64.b64decode(json.loads(answer)['pdf_bytes']))
        assert any(certificate.name.upper() in text for text in texts), texts
        assert {day.strftime('%B %d, %Y') for day in days} & set(texts), texts
        if name not in texts:
            without_name.append(texts)
    if without_name:
        raise NameNotDrawn(without_name)


async def test_the_link_of_a_certificate_gives_it(server):
    for link in await issued_links(server, 'Jane Doe'):
        async with server.get(link, headers=RED) as answer:
            assert answer.status == 200 and 'Jane Doe' in texts_of_pdf(await answer.read())


@pytest.mark.xfail(strict=True, raises=SameFile, reason='the file is named after the learner and the day only')
async def test_every_certificate_has_a_file_of_its_own(server):
    """A learner who finishes two trainings on one day gets two certificates."""
    links = await issued_links(server, 'Jane Doe')
    if len(set(links)) != len(links):
        raise SameFile(links)
