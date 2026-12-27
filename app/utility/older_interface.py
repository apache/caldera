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

"""What is left of the older interface, for plugins that were written before version 5.4.0. All of it goes in the next release."""

ADDRESS, DOWNLOAD = '/api/rest', '/file/download_exfil'
LISTS = ('abilities', 'adversaries', 'agents', 'objectives', 'obfuscators', 'operations', 'planners', 'plugins', 'schedules', 'sources')
# What a request to ADDRESS still reads: its `index` -> what to use instead
READS = {
    **{kind: 'GET /api/v2/%s' % kind for kind in LISTS},
    'result': 'GET /api/v2/operations/{id}/links/{link_id}/result, or GET /api/v2/agents/{paw}/links/{link_id}/result. The output is in `result`',
    'exfil_files': 'GET /api/v2/exfil_files',
}
