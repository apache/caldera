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

from app.api.v2.managers.base_api_manager import BaseApiManager
from app.api.v2.responses import JsonHttpNotFound


class ContactApiManager(BaseApiManager):
    """Does the work behind the requests for contacts: which contacts agents have used, and the beacons that they made."""

    def __init__(self, data_svc, file_svc, contact_svc):
        super().__init__(data_svc=data_svc, file_svc=file_svc)
        self.contact_svc = contact_svc

    def get_contact_report(self, contact: str, access: dict):
        """Get the beacons that agents made over a contact, as far as the caller may access these agents.

        :param contact: name of the contact, in capitals or not
        :param access: access values of the caller under 'access'
        :return: list of dictionaries, one for each beacon
        :raises JsonHttpNotFound: no agent has used a contact with this name
        """
        contact = contact.upper()
        if contact in self.contact_svc.report:
            return self.contact_svc.get_report(contact, access)
        raise JsonHttpNotFound(f'Contact not found: {contact}')

    def get_available_contact_reports(self):
        return list(self.contact_svc.report.keys())
