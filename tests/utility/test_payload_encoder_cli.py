import argparse
import subprocess
import sys
from pathlib import Path

import pytest

from app.utility.payload_encoder import parse_hex_key

ENCODER = Path(__file__).resolve().parents[2] / 'app' / 'utility' / 'payload_encoder.py'


def _run_encoder(args):
    return subprocess.run([sys.executable, str(ENCODER), *args], capture_output=True, text=True)


@pytest.mark.parametrize('raw,expected', [
    ('ff', b'\xff'),
    ('324532ca', b'\x32\x45\x32\xca'),
    ('324532CA', b'\x32\x45\x32\xca'),
    ('00', b'\x00'),
])
def test_parse_hex_key_valid(raw, expected):
    assert parse_hex_key(raw) == expected


@pytest.mark.parametrize('raw', ['', '   ', 'abc', 'zz', '0xff'])
def test_parse_hex_key_invalid(raw):
    with pytest.raises(argparse.ArgumentTypeError):
        parse_hex_key(raw)


def test_cli_uses_default_key(tmp_path):
    in_file = tmp_path / 'in.bin'
    out_file = tmp_path / 'out.bin'
    in_file.write_bytes(b'\x00\x00\x00\x00')

    result = _run_encoder([str(in_file), str(out_file)])

    assert result.returncode == 0, result.stderr
    assert out_file.read_bytes() == b'\x32\x45\x32\xca'


@pytest.mark.parametrize('hex_key,plain,expected', [
    ('ff', b'\x01\x02', b'\xfe\xfd'),
    ('00', b'\x01\x02', b'\x01\x02'),
    ('324532CA', b'\x00\x01\x02\x03', b'\x32\x44\x30\xc9'),
])
def test_cli_key_hex_encodes_payload(tmp_path, hex_key, plain, expected):
    in_file = tmp_path / 'in.bin'
    out_file = tmp_path / 'out.bin'
    in_file.write_bytes(plain)

    result = _run_encoder(['-key-hex', hex_key, str(in_file), str(out_file)])

    assert result.returncode == 0, result.stderr
    assert out_file.read_bytes() == expected


@pytest.mark.parametrize('bad_hex,expected_msg', [
    ('', '-key-hex must not be empty'),
    ('   ', '-key-hex must not be empty'),
    ('abc', '-key-hex must be a valid hex string'),
    ('zz', '-key-hex must be a valid hex string'),
    ('0xff', '-key-hex must be a valid hex string'),
])
def test_cli_key_hex_rejects_invalid_input(tmp_path, bad_hex, expected_msg):
    in_file = tmp_path / 'in.bin'
    out_file = tmp_path / 'out.bin'
    in_file.write_bytes(b'\x01\x02')

    result = _run_encoder(['-key-hex', bad_hex, str(in_file), str(out_file)])

    assert result.returncode != 0
    assert expected_msg in result.stderr
    assert not out_file.exists()


def test_cli_key_and_key_hex_are_mutually_exclusive(tmp_path):
    in_file = tmp_path / 'in.bin'
    out_file = tmp_path / 'out.bin'
    in_file.write_bytes(b'\x01\x02')

    result = _run_encoder(['-key', 'abc', '-key-hex', 'ff', str(in_file), str(out_file)])

    assert result.returncode != 0
    assert 'not allowed with argument' in result.stderr
    assert not out_file.exists()


def test_cli_key_hex_round_trips(tmp_path):
    plain = tmp_path / 'plain.bin'
    encoded = tmp_path / 'encoded.bin'
    decoded = tmp_path / 'decoded.bin'
    original = b'\x00\x01\x7f\x80\xffhello'
    plain.write_bytes(original)

    enc_res = _run_encoder(['-key-hex', 'deadbeef', str(plain), str(encoded)])
    dec_res = _run_encoder(['-key-hex', 'deadbeef', str(encoded), str(decoded)])

    assert enc_res.returncode == 0, enc_res.stderr
    assert dec_res.returncode == 0, dec_res.stderr
    assert decoded.read_bytes() == original
