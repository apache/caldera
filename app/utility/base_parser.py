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

import json
import re

PARSER_SIGNALS_FAILURE = 418  # Universal Teapot error code


class BaseParser:
    """Base of the parsers of plugins, which find facts and relationships in the output of a command. It has helpers that find common things in text.

    `mappers` says which facts to make, `used_facts` are the facts in the command, `source_facts` those of the fact source of the operation.
    """

    def __init__(self, parser_info):
        self.mappers = parser_info['mappers']
        self.used_facts = parser_info['used_facts']
        self.source_facts = parser_info['source_facts']

    @staticmethod
    def set_value(search, match, used_facts):
        """
        Determine the value of a source/target for a Relationship
        :param search: a fact property to look for; either a source or target fact
        :param match: a parsing match
        :param used_facts: a list of facts that were used in a command
        :return: either None, the value of a matched used_fact, or the parsing match
        """
        if not search:
            return None
        for uf in used_facts:
            if search == uf.trait:
                return uf.value
        return match

    @staticmethod
    def email(blob):
        """
        Parse out email addresses
        :param blob:
        :return:
        """
        return re.findall(r'[\w\.-]+@[\w\.-]+', blob)

    @staticmethod
    def filename(blob):
        """
        Parse out filenames
        :param blob:
        :return:
        """
        return re.findall(r'\b\w+\.\w+', blob)

    @staticmethod
    def line(blob):
        """
        Split a blob into lines, dropping blank lines for both Unix and Windows endings
        :param blob:
        :return:
        """
        stripped = (raw.rstrip('\r') for raw in blob.split('\n'))
        return [text for text in stripped if text]

    @staticmethod
    def ip(blob):
        return re.findall(r'\b\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}\b', blob)

    @staticmethod
    def broadcastip(blob):
        return re.findall(r'(?<=broadcast ).*', blob)

    @staticmethod
    def load_json(blob):
        try:
            return json.loads(blob)
        except Exception:
            return None
