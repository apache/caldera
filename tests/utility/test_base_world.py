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

import pytest
import yaml

from datetime import datetime, timezone
from marshmallow import ValidationError

from app.utility.base_world import SECONDS, AccessSchema, BaseWorld, PrivilegesSchema


class TestBaseWorld:

    default_config = dict(name='main', config={'app.contact.http': '0.0.0.0', 'plugins': ['sandcat', 'stockpile']})

    default_yaml = dict(test_dir=1, implant_name='unittesting', test_int=1234)

    @pytest.fixture
    def reset_config(self):
        BaseWorld.apply_config(**self.default_config)
        yield
        BaseWorld.clear_config()

    @pytest.fixture
    def yaml_file(self, tmpdir):
        f = tmpdir.mkdir('yml').join('test.yml')
        yaml_str = yaml.dump(self.default_yaml)
        f.write(yaml_str)
        assert f.read() == yaml_str
        yield f

    @pytest.mark.usefixtures('reset_config')
    def test_apply_and_retrieve_config(self):
        new_config = dict(name='newconfig', config={'app.unit.test': 'abcd12345', 'plugins': ['stockpile']})
        BaseWorld.apply_config(**new_config)

        assert BaseWorld.get_config(name='newconfig') == new_config['config']

    @pytest.mark.usefixtures('reset_config')
    def test_get_prop_from_config(self):
        assert BaseWorld.get_config(name='main', prop='app.contact.http') == '0.0.0.0'

    @pytest.mark.usefixtures('reset_config')
    def test_set_prop_from_config(self):
        BaseWorld.set_config(name='main', prop='newprop', value='unittest')
        assert BaseWorld.get_config(name='main', prop='newprop') == 'unittest'

    @pytest.mark.usefixtures('reset_config')
    @pytest.mark.parametrize('name', SECONDS)
    def test_a_setting_that_is_no_number_of_seconds_is_named_once(self, caplog, name):
        """For each value that it has had, and again if a right one came between."""
        lowest, shipped = SECONDS[name]
        for value, seconds, named in [
                ('often', shipped, True), ('often', shipped, False), ('', shipped, True), (float('nan'), shipped, True), (None, shipped, True),
                (lowest, lowest, False), (None, shipped, True), (lowest - 1, shipped, True), (True, shipped, True), (str(lowest + 5), lowest + 5, False)]:
            caplog.clear()
            BaseWorld.get_config()[name] = value
            assert [BaseWorld.get_seconds(name) for _ in range(3)] == [seconds] * 3
            assert [name in line and repr(value) in line and str(shipped) in line for line in caplog.messages] == [True] * named

    def test_encode_and_decode_string(self):
        plaintext = 'unit testing string'
        encoded_text = 'dW5pdCB0ZXN0aW5nIHN0cmluZw=='
        encoded_str = BaseWorld.encode_string(plaintext)

        assert encoded_str == encoded_text

        decoded_str = BaseWorld.decode_bytes(encoded_text)
        assert decoded_str == plaintext

    def test_jitter(self):
        fraction = "1/5"
        frac_arr = fraction.split('/')
        jitter = BaseWorld.jitter(fraction)
        assert jitter >= int(frac_arr[0])
        assert jitter <= int(frac_arr[1])

    def test_strip_yml_no_path(self):
        yaml = BaseWorld.strip_yml(None)
        assert yaml == []

    def test_strip_yml(self, yaml_file):
        yaml = BaseWorld.strip_yml(yaml_file)
        assert yaml == [self.default_yaml]

    def test_get_current_timestamp(self):
        date_format = '%Y-%m-%d %H'
        output = BaseWorld.get_current_timestamp(date_format)
        cur_time = datetime.now(timezone.utc).strftime(date_format)
        assert cur_time == output

    def test_is_not_base64(self):
        assert not BaseWorld.is_base64('not base64')

    def test_is_base64(self):
        b64str = 'aGVsbG8gd29ybGQgZnJvbSB1bml0IHRlc3QgbGFuZAo='
        assert BaseWorld.is_base64(b64str)

    def test_is_uuid4(self):
        assert BaseWorld.is_uuid4('a3f1c2d4-5b6e-4f7a-8c9d-0e1f2a3b4c5d')

    def test_is_not_uuid4(self):
        assert not BaseWorld.is_uuid4('not a uuid')

    def test_is_not_uuid4_with_trailing_characters(self):
        assert not BaseWorld.is_uuid4('a3f1c2d4-5b6e-4f7a-8c9d-0e1f2a3b4c5d-extra')

    @pytest.mark.parametrize('schema, field, enum', [(AccessSchema, 'access', BaseWorld.Access),
                                                     (PrivilegesSchema, 'privilege', BaseWorld.Privileges)])
    def test_enum_schemas_round_trip_by_name(self, schema, field, enum):
        for member in enum:
            assert schema().dump({field: member}) == {field: member.name}
            assert schema().load({field: member.name}) == {field: member}

    @pytest.mark.parametrize('schema, field', [(AccessSchema, 'access'), (PrivilegesSchema, 'privilege')])
    @pytest.mark.parametrize('value', ['BOGUS', 1])
    def test_enum_schemas_reject_unknown_values(self, schema, field, value):
        with pytest.raises(ValidationError) as exc_info:
            schema().load({field: value})
        assert field in exc_info.value.messages
