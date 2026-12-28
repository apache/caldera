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

"""
This module contains helper functions for encoding and decoding payload files.

If AV is running on the server host, then it may sometimes flag, quarantine, or delete
Caldera payloads. To help prevent this, encoded payloads can be used to prevent AV
from breaking the server. The convention expected by the server is that
encoded payloads will be XOR'ed with the DEFAULT_KEY contained in the payload_encoder.py
module.

Additionally, payload_encoder.py can be used from the command-line to add a new encoded payload.

```
python /path/to/payload_encoder.py [-key KEY] input_file output_file
```

`-key` is text and is used as its UTF-8 bytes, the same way as the `xor_key` header. Leave it out
for payloads the server should serve; the server decodes `.xored` files with `DEFAULT_KEY`, so a
payload encoded with a custom key is only useful standalone.

NOTE: In order for the server to detect the availability of an encoded payload, the payload file's
name must end in the `.xored` extension.
"""
import array
import argparse

DEFAULT_KEY = [0x32, 0x45, 0x32, 0xca]


def xor_bytes(in_bytes, key=None):
    if not key:
        key = DEFAULT_KEY
    arr = array.array('B', in_bytes)
    for i, val in enumerate(arr):
        cur_key = key[i % len(key)]
        arr[i] = val ^ cur_key
    return bytes(arr)


def xor_file(input_file, output_file=None, key=None):
    with open(input_file, 'rb') as encoded_stream:
        buf = encoded_stream.read()
    buf = xor_bytes(buf, key=key)
    if output_file:
        with open(output_file, 'wb') as decoded_stream:
            decoded_stream.write(bytes(buf))
    return buf


def parse_key(value):
    """Read the `-key` option of the command line: return value as UTF-8 bytes. An empty one raises argparse.ArgumentTypeError."""
    # A str indexes to str, which cannot be XOR'ed with an int. The server path in
    # file_svc encodes its key the same way before calling xor_bytes.
    key = value.encode()
    if not key:
        # xor_bytes treats an empty key as "no key", so accepting one here would
        # silently encode with DEFAULT_KEY instead of what was asked for.
        raise argparse.ArgumentTypeError('-key must not be empty')
    return key


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('-key', default=DEFAULT_KEY, type=parse_key,
                        help='key text, used as its UTF-8 bytes like the xor_key header. Omit it for '
                             'payloads the server should serve: the server decodes .xored files with '
                             'DEFAULT_KEY.')
    parser.add_argument('input')
    parser.add_argument('output')

    args = parser.parse_args()
    xor_file(args.input, output_file=args.output, key=args.key)
