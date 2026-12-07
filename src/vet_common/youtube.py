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
"""YouTube Data API client construction for the metadata fetchers.

Public channel and video reads use the ``youtube.readonly`` scope on
application-default credentials. The YouTube Data API does not accept
service-account tokens, so a deployment whose runtime identity is a service
account should set ``YOUTUBE_API_KEY`` or ``YOUTUBE_API_KEY_SECRET`` and the
client is built with that key instead. The key is never logged.
"""

import os
from typing import Any, Optional

# Scope for public YouTube Data API reads. Do not widen this to youtube or
# youtube.force-ssl; the fetchers only list public metadata.
YOUTUBE_READONLY_SCOPE = 'https://www.googleapis.com/auth/youtube.readonly'


def youtube_api_key(
    raw_key: Optional[str] = None,
    secret_id: Optional[str] = None,
    project_id: Optional[str] = None,
    secret_client: Any = None,
) -> str:
  """Returns a YouTube Data API key, or an empty string when ADC should be used.

  ``YOUTUBE_API_KEY`` wins. Otherwise ``YOUTUBE_API_KEY_SECRET`` is read from
  Secret Manager. Neither value is written to logs.

  Args:
      raw_key: Explicit key. Defaults to ``YOUTUBE_API_KEY``.
      secret_id: Secret id or resource name. Defaults to
        ``YOUTUBE_API_KEY_SECRET``.
      project_id: Project for a short secret id. Defaults to
        ``GOOGLE_CLOUD_PROJECT``.
      secret_client: Optional Secret Manager client for tests.

  Returns:
      The API key, or '' when the fetchers should use ADC.
  """
  if raw_key is None:
    raw_key = os.environ.get('YOUTUBE_API_KEY', '')
  key = (raw_key or '').strip()
  if key:
    return key
  if secret_id is None:
    secret_id = os.environ.get('YOUTUBE_API_KEY_SECRET', '')
  secret_id = (secret_id or '').strip()
  if not secret_id:
    return ''
  if project_id is None:
    project_id = os.environ.get('GOOGLE_CLOUD_PROJECT', '')
  name = _secret_version_name(secret_id, project_id)
  client = secret_client
  if client is None:
    from google.cloud import secretmanager  # pylint: disable=import-outside-toplevel

    client = secretmanager.SecretManagerServiceClient()
  response = client.access_secret_version(name=name)
  loaded = response.payload.data.decode('utf-8').strip()
  return loaded


def _secret_version_name(secret_id: str, project_id: str) -> str:
  """Builds a Secret Manager version resource from a short id or full name."""
  if secret_id.startswith('projects/'):
    if '/versions/' in secret_id:
      return secret_id
    return secret_id.rstrip('/') + '/versions/latest'
  if not project_id:
    raise ValueError(
        'GOOGLE_CLOUD_PROJECT is required to resolve YOUTUBE_API_KEY_SECRET.'
    )
  return f'projects/{project_id}/secrets/{secret_id}/versions/latest'
