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

import subprocess
import sys

from pathlib import Path

from app.utility.payload_encoder import xor_bytes


ENCODER = Path(__file__).parents[2] / 'app' / 'utility' / 'payload_encoder.py'


def _run_encoder(args):
    return subprocess.run([sys.executable, str(ENCODER)] + args, capture_output=True, text=True)


def test_xor_bytes_accepts_a_byte_string_key():
    assert xor_bytes(b'\x00\x01', key=b'\x0f\x0f') == b'\x0f\x0e'


def test_command_line_uses_the_default_key(tmp_path):
    payload = tmp_path / 'payload'
    payload.write_bytes(b'\x01\x02')
    encoded = tmp_path / 'payload.xored'

    result = _run_encoder([str(payload), str(encoded)])

    assert result.returncode == 0, result.stderr
    # DEFAULT_KEY is [0x32, 0x45, ...], so 0x01 ^ 0x32 and 0x02 ^ 0x45.
    assert encoded.read_bytes() == b'\x33\x47'


def test_command_line_key_argument_is_usable(tmp_path):
    payload = tmp_path / 'payload'
    payload.write_bytes(b'\x01\x02')
    encoded = tmp_path / 'payload.xored'

    result = _run_encoder(['-key', 'ff', str(payload), str(encoded)])

    assert result.returncode == 0, result.stderr
    # 'ff' is text, so the key bytes are b'ff' (0x66, 0x66), not 0xff.
    assert encoded.read_bytes() == b'\x67\x64'


def test_command_line_rejects_an_empty_key(tmp_path):
    payload = tmp_path / 'payload'
    payload.write_bytes(b'\x01\x02')
    encoded = tmp_path / 'payload.xored'

    result = _run_encoder(['-key', '', str(payload), str(encoded)])

    assert result.returncode == 2
    assert '-key must not be empty' in result.stderr
    assert not encoded.exists()
