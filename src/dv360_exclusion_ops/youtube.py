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
"""YouTube Data API client for the closed-channel check. The key is not logged."""

import os

from google.cloud import secretmanager
from googleapiclient import discovery


def youtube_service():
  project = os.environ['GOOGLE_CLOUD_PROJECT']
  secret_id = os.environ.get('YOUTUBE_API_KEY_SECRET') or 'youtube-data-api-key'
  name = f'projects/{project}/secrets/{secret_id}/versions/latest'
  client = secretmanager.SecretManagerServiceClient()
  raw = client.access_secret_version(name=name).payload.data
  key = raw.decode('utf-8').strip() if isinstance(raw, bytes) else str(raw).strip()
  if not key:
    raise RuntimeError(f'YouTube secret {secret_id} is empty.')
  return discovery.build('youtube', 'v3', developerKey=key, cache_discovery=False)
