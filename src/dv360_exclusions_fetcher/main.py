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

"""Read DV360 YouTube channel and video exclusions into BigQuery.

Uses Display & Video 360 API v4
``advertisers.targetingTypes.assignedTargetingOptions.list`` for
``TARGETING_TYPE_YOUTUBE_CHANNEL`` and ``TARGETING_TYPE_YOUTUBE_VIDEO``.
Only options with ``negative=true`` are stored. This service does not create,
update, or delete targeting options.
"""

import datetime
import io
import json
import os
from typing import Any, Optional

import functions_framework
from google.cloud import bigquery
from googleapiclient import discovery
from dv360_common.auth import DV360_SCOPES
from dv360_common.auth import load_service_account_credentials
from vet_common.bq import upsert_ndjson_to_bq
from vet_common.events import parse_pubsub_cloudevent
from vet_common.logging import PipelineTelemetryContext
from vet_common.logging import get_service_logger

logger = get_service_logger()

TABLE_NAME = 'dv360_exclusions'
CHANNEL_TARGETING = 'TARGETING_TYPE_YOUTUBE_CHANNEL'
VIDEO_TARGETING = 'TARGETING_TYPE_YOUTUBE_VIDEO'
PAGE_SIZE = 1000

MESSAGE_SCHEMA = {
    'type': 'object',
    'properties': {
        'advertiser_id': {'type': 'string'},
    },
    'required': ['advertiser_id'],
}


def exclusion_records_from_options(
    options: list[dict[str, Any]],
    advertiser_id: str,
    updated_at: str,
) -> list[dict[str, Any]]:
  """Converts assigned targeting options into exclusion rows.

  Positive (inclusion) options are dropped. Options without an entity id are
  dropped. ``exclusion_type`` is ``YOUTUBE_CHANNEL`` or ``YOUTUBE_VIDEO``.

  Args:
      options: ``assignedTargetingOptions`` objects from one or more pages.
      advertiser_id: Advertiser that owns the options.
      updated_at: ISO-8601 timestamp for ``datetime_updated``.

  Returns:
      Rows for ``dv360_exclusions``.
  """
  records = []
  for option in options:
    targeting_type = option.get('targetingType') or ''
    if targeting_type == CHANNEL_TARGETING:
      details = option.get('youtubeChannelDetails') or {}
      entity_id = str(details.get('channelId') or '').strip()
      exclusion_type = 'YOUTUBE_CHANNEL'
    elif targeting_type == VIDEO_TARGETING:
      details = option.get('youtubeVideoDetails') or {}
      entity_id = str(details.get('videoId') or '').strip()
      exclusion_type = 'YOUTUBE_VIDEO'
    else:
      continue
    if not details.get('negative') or not entity_id:
      continue
    records.append({
        'advertiser_id': str(advertiser_id),
        'exclusion_type': exclusion_type,
        'entity_id': entity_id,
        'negative': True,
        'assigned_targeting_option_id': str(
            option.get('assignedTargetingOptionId') or ''
        ),
        'inheritance': str(option.get('inheritance') or ''),
        'datetime_updated': updated_at,
    })
  return records


def list_assigned_options(
    service: Any,
    advertiser_id: str,
    targeting_type: str,
) -> list[dict[str, Any]]:
  """Lists assigned targeting options. This calls ``list`` only."""
  options: list[dict[str, Any]] = []
  page_token = None
  while True:
    kwargs: dict[str, Any] = {
        'advertiserId': str(advertiser_id),
        'targetingType': targeting_type,
        'pageSize': PAGE_SIZE,
    }
    if page_token:
      kwargs['pageToken'] = page_token
    response = (
        service.advertisers()
        .targetingTypes()
        .assignedTargetingOptions()
        .list(**kwargs)
        .execute()
    )
    options.extend(response.get('assignedTargetingOptions') or [])
    page_token = response.get('nextPageToken')
    if not page_token:
      return options


def delete_stale_exclusions(
    client: bigquery.Client,
    advertiser_id: str,
    keys: list[str],
) -> None:
  """Deletes exclusion rows for this advertiser that are not in ``keys``.

  ``keys`` are ``exclusion_type|entity_id``. An empty list removes every row
  for the advertiser, which is what a now-empty exclusion set should do.
  """
  project_id = os.environ['GOOGLE_CLOUD_PROJECT']
  dataset_id = os.environ['VID_EXCL_BIGQUERY_DATASET']
  query = f"""
    DELETE FROM `{project_id}.{dataset_id}.{TABLE_NAME}`
    WHERE advertiser_id = @advertiser_id
      AND CONCAT(exclusion_type, '|', entity_id) NOT IN UNNEST(@keys)
  """
  job_config = bigquery.QueryJobConfig(
      query_parameters=[
          bigquery.ScalarQueryParameter(
              'advertiser_id', 'STRING', str(advertiser_id)
          ),
          bigquery.ArrayQueryParameter('keys', 'STRING', keys),
      ]
  )
  client.query(query, job_config=job_config).result()


def sync_exclusions(
    client: bigquery.Client,
    advertiser_id: str,
    records: list[dict[str, Any]],
) -> int:
  """Replaces the advertiser's exclusion snapshot and returns the row count."""
  delete_stale_exclusions(
      client=client,
      advertiser_id=advertiser_id,
      keys=[
          f"{record['exclusion_type']}|{record['entity_id']}" for record in records
      ],
  )
  if not records:
    return 0
  buffer = io.BytesIO()
  for record in records:
    buffer.write(json.dumps(record, ensure_ascii=False).encode('utf-8'))
    buffer.write(b'\n')
  buffer.seek(0)
  return upsert_ndjson_to_bq(
      client=client,
      ndjson_buffer=buffer,
      project_id=os.environ['GOOGLE_CLOUD_PROJECT'],
      dataset_id=os.environ['VID_EXCL_BIGQUERY_DATASET'],
      table_name=TABLE_NAME,
      key_columns=['advertiser_id', 'exclusion_type', 'entity_id'],
      partition_date=None,
      log_prefix=f'[{advertiser_id}] ',
      logger=logger,
  )


def run(
    advertiser_id: str,
    telemetry: Optional[PipelineTelemetryContext] = None,
    display_video_service: Optional[Any] = None,
    bq_client: Optional[bigquery.Client] = None,
    credentials: Optional[Any] = None,
) -> int:
  """Lists negative YouTube channel and video options and syncs BigQuery.

  Args:
      advertiser_id: DV360 advertiser id.
      telemetry: Optional telemetry context.
      display_video_service: Optional DV360 client for tests.
      bq_client: Optional BigQuery client for tests.
      credentials: Optional credentials for tests.

  Returns:
      Number of exclusion rows written.
  """
  telemetry = telemetry or PipelineTelemetryContext(
      logger=logger,
      service_name=os.environ.get('K_SERVICE', 'vet-dv360-exclusions-fetcher'),
      customer_id=advertiser_id,
  )
  if credentials is None and display_video_service is None:
    credentials = load_service_account_credentials(DV360_SCOPES, logger=logger)
  if display_video_service is None:
    display_video_service = discovery.build(
        'displayvideo',
        'v4',
        credentials=credentials,
        cache_discovery=False,
    )
  if bq_client is None:
    bq_client = bigquery.Client(project=os.environ.get('GOOGLE_CLOUD_PROJECT'))

  updated_at = (
      datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat()
  )
  options: list[dict[str, Any]] = []
  for targeting_type in (CHANNEL_TARGETING, VIDEO_TARGETING):
    page = list_assigned_options(
        service=display_video_service,
        advertiser_id=advertiser_id,
        targeting_type=targeting_type,
    )
    logger.info(
        '[%s] Listed %d assigned %s options.',
        advertiser_id,
        len(page),
        targeting_type,
    )
    options.extend(page)

  records = exclusion_records_from_options(
      options=options,
      advertiser_id=advertiser_id,
      updated_at=updated_at,
  )
  telemetry.log_step(
      step='LIST_EXCLUSIONS',
      records_in=len(options),
      records_out=len(records),
  )
  written = sync_exclusions(
      client=bq_client,
      advertiser_id=advertiser_id,
      records=records,
  )
  telemetry.log_step(
      step='SYNC_BIGQUERY',
      records_in=len(records),
      records_out=written,
      metadata={'table': TABLE_NAME},
  )
  telemetry.log_step(
      step='COMPLETE',
      records_out=written,
      metadata={'status': 'Success'},
  )
  return written


@functions_framework.cloud_event
def main(cloud_event: Any) -> None:
  """Pub/Sub entry point. Read-only."""
  payload = parse_pubsub_cloudevent(
      cloud_event=cloud_event,
      schema=MESSAGE_SCHEMA,
      logger=logger,
  )
  if not payload:
    return
  advertiser_id = str(payload['advertiser_id'])
  event_id = (
      cloud_event.get('id')
      if hasattr(cloud_event, 'get')
      else getattr(cloud_event, 'id', None)
  )
  telemetry = PipelineTelemetryContext(
      logger=logger,
      service_name=os.environ.get('K_SERVICE', 'vet-dv360-exclusions-fetcher'),
      customer_id=advertiser_id,
      run_id=event_id,
  )
  telemetry.log_step(step='INITIALIZE', status='SUCCESS')
  try:
    run(advertiser_id=advertiser_id, telemetry=telemetry)
  except Exception as err:  # pylint: disable=broad-except
    logger.error(
        '[%s] DV360 exclusion fetch failed: %s',
        advertiser_id,
        err,
        exc_info=True,
    )
    telemetry.log_step(step='ERROR', status='FAILED', error=err)
