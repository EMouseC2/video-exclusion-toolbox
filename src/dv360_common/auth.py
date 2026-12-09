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
"""Load the DV360 service account key from Secret Manager without logging it."""

import json
import logging
import os
from typing import Any, Optional, Sequence

from google.oauth2 import service_account

BID_MANAGER_SCOPE = 'https://www.googleapis.com/auth/doubleclickbidmanager'
DISPLAY_VIDEO_SCOPE = 'https://www.googleapis.com/auth/display-video'
DV360_SCOPES = (BID_MANAGER_SCOPE, DISPLAY_VIDEO_SCOPE)

_REQUIRED_KEY_FIELDS = ('client_email', 'private_key', 'token_uri')


def secret_version_name(secret_id: str, project_id: str) -> str:
  """Builds a Secret Manager version resource name.

  ``secret_id`` may be a short secret id (``dv360-sa-key``) or a full resource
  name, with or without a version.

  Args:
      secret_id: Secret id or resource name from ``DV360_SA_KEY_SECRET``.
      project_id: GCP project that holds the secret when ``secret_id`` is short.

  Returns:
      A ``projects/.../secrets/.../versions/...`` resource name.
  """
  cleaned = (secret_id or '').strip()
  if not cleaned:
    raise ValueError('DV360_SA_KEY_SECRET is not set.')
  if cleaned.startswith('projects/'):
    if '/versions/' in cleaned:
      return cleaned
    return cleaned.rstrip('/') + '/versions/latest'
  if not project_id:
    raise ValueError(
        'GOOGLE_CLOUD_PROJECT is required to resolve DV360_SA_KEY_SECRET.'
    )
  return f'projects/{project_id}/secrets/{cleaned}/versions/latest'


def load_service_account_credentials(
    scopes: Sequence[str],
    secret_id: Optional[str] = None,
    project_id: Optional[str] = None,
    secret_client: Optional[Any] = None,
    logger: Optional[logging.Logger] = None,
) -> service_account.Credentials:
  """Loads a service account key from Secret Manager and builds credentials.

  The JSON key and its private key are never written to logs. Callers should
  pass the Bid Manager and Display & Video 360 scopes.

  Args:
      scopes: OAuth scopes to place on the credentials.
      secret_id: Secret id or resource name. Defaults to ``DV360_SA_KEY_SECRET``.
      project_id: Project for a short secret id. Defaults to
        ``GOOGLE_CLOUD_PROJECT``.
      secret_client: Optional Secret Manager client. A client is constructed
        when omitted.
      logger: Optional logger. Only a confirmation that a key was loaded is
        emitted.

  Returns:
      Credentials minted from the secret payload.
  """
  log = logger or logging.getLogger(__name__)
  resolved_secret = secret_id if secret_id is not None else os.environ.get(
      'DV360_SA_KEY_SECRET', ''
  )
  resolved_project = project_id if project_id is not None else os.environ.get(
      'GOOGLE_CLOUD_PROJECT', ''
  )
  name = secret_version_name(resolved_secret, resolved_project)

  client = secret_client
  if client is None:
    # Imported lazily so unit tests can inject a client without the library.
    from google.cloud import secretmanager  # pylint: disable=import-outside-toplevel

    client = secretmanager.SecretManagerServiceClient()

  response = client.access_secret_version(name=name)
  raw = response.payload.data
  try:
    info = json.loads(raw.decode('utf-8'))
  except (UnicodeDecodeError, json.JSONDecodeError):
    raise ValueError(
        'DV360 service account secret is not valid JSON.'
    ) from None
  if not isinstance(info, dict) or any(
      not info.get(field) for field in _REQUIRED_KEY_FIELDS
  ):
    raise ValueError(
        'DV360 service account secret is missing required key fields.'
    )

  # Copy only the fields the auth library needs, then drop the parsed secret.
  key_info = {
      'type': info.get('type') or 'service_account',
      'project_id': info.get('project_id'),
      'private_key_id': info.get('private_key_id'),
      'private_key': info.get('private_key'),
      'client_email': info.get('client_email'),
      'client_id': info.get('client_id'),
      'auth_uri': info.get('auth_uri'),
      'token_uri': info.get('token_uri'),
      'auth_provider_x509_cert_url': info.get('auth_provider_x509_cert_url'),
      'client_x509_cert_url': info.get('client_x509_cert_url'),
  }
  info.clear()
  credentials = service_account.Credentials.from_service_account_info(
      key_info, scopes=list(scopes)
  )
  key_info.clear()
  log.info('Loaded DV360 service account credentials from Secret Manager.')
  return credentials
