# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Auth tests. The private key must never appear in logs."""

import json
import logging
from unittest import mock

import pytest
from dv360_common.auth import DV360_SCOPES
from dv360_common.auth import load_service_account_credentials

_PRIVATE_KEY = '-----BEGIN PRIVATE KEY-----\nNOT-A-REAL-KEY-MATERIAL\n-----END PRIVATE KEY-----\n'


def _secret_client(payload: dict):
  client = mock.Mock()
  client.access_secret_version.return_value.payload.data = json.dumps(
      payload
  ).encode('utf-8')
  return client


def test_load_credentials_does_not_log_the_private_key(caplog):
  client = _secret_client({
      'type': 'service_account',
      'client_email': 'vet-dv360@example.iam.gserviceaccount.com',
      'private_key': _PRIVATE_KEY,
      'token_uri': 'https://oauth2.googleapis.com/token',
  })
  seen = {}

  def _capture(info, scopes=None):
    # Copy before the loader clears the dict that held the secret.
    seen['private_key'] = info.get('private_key')
    seen['scopes'] = list(scopes or [])
    return mock.Mock()

  with mock.patch(
      'dv360_common.auth.service_account.Credentials.from_service_account_info',
      side_effect=_capture,
  ) as factory:
    with caplog.at_level(logging.DEBUG):
      load_service_account_credentials(
          scopes=DV360_SCOPES,
          secret_id='dv360-sa-key',
          project_id='example-project',
          secret_client=client,
          logger=logging.getLogger('dv360-auth-test'),
      )
  factory.assert_called_once()
  assert seen['private_key'] == _PRIVATE_KEY
  assert seen['scopes'] == list(DV360_SCOPES)
  client.access_secret_version.assert_called_once_with(
      name='projects/example-project/secrets/dv360-sa-key/versions/latest'
  )
  assert 'NOT-A-REAL-KEY-MATERIAL' not in caplog.text
  assert 'BEGIN PRIVATE KEY' not in caplog.text
  assert 'Loaded DV360 service account credentials' in caplog.text


def test_load_credentials_rejects_non_json_without_echoing_the_body():
  client = mock.Mock()
  client.access_secret_version.return_value.payload.data = (
      b'not-json ' + _PRIVATE_KEY.encode('utf-8')
  )
  with pytest.raises(ValueError, match='not valid JSON') as raised:
    load_service_account_credentials(
        scopes=DV360_SCOPES,
        secret_id='dv360-sa-key',
        project_id='example-project',
        secret_client=client,
    )
  assert 'NOT-A-REAL-KEY-MATERIAL' not in str(raised.value)
