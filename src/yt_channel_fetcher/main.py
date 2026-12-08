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
"""Pulls YouTube channel metadata for placements discovered in Google Ads reports."""

import datetime
import io
import json
import os
from typing import Any, Callable, Optional, Sequence

import cloudevents.http
import functions_framework
import google.auth
from google.cloud import bigquery
from googleapiclient import discovery
from googleapiclient import errors as googleapiclient_errors
from vet_common.bq import upsert_ndjson_to_bq
from vet_common.events import parse_pubsub_cloudevent
from vet_common.ids import entity_id_from_message
from vet_common.ids import resolve_source_id_column
from vet_common.logging import PipelineTelemetryContext, get_service_logger
from vet_common.pubsub import publish_batch
from vet_common.youtube import YouTubeQuotaExceeded
from vet_common.youtube import is_youtube_quota_exceeded
from vet_common.youtube import exclude_unattributed_rows
from vet_common.youtube import youtube_flush_every_chunks
from vet_common.youtube import youtube_flush_every_rows
from vet_common.youtube import youtube_lookback_days
from vet_common.youtube import youtube_max_units
from vet_common.locale import country_source_from_metadata
from vet_common.youtube import youtube_min_daily_impressions

logger = get_service_logger()

# Configuration from environment variables
GOOGLE_CLOUD_PROJECT = os.environ.get('GOOGLE_CLOUD_PROJECT', '')
BIGQUERY_DATASET = os.environ.get('VID_EXCL_BIGQUERY_DATASET', '')
SOURCE_TABLE_NAME = os.environ.get(
    'VET_BIGQUERY_SOURCE_TABLE', 'google_ads_report_channel'
)
TARGET_TABLE_NAME = os.environ.get(
    'VET_BIGQUERY_TARGET_TABLE', 'youtube_channel'
)
# Set by the DV360 module. Unset on the Ads path, which does not chain the
# keyword matcher off this fetcher.
KEYWORD_MATCH_TOPIC = os.environ.get('VET_KEYWORD_MATCH_TOPIC', '').strip() or None

# Maximum number of channels per YouTube API request (YouTube API limit is 50)
CHUNK_SIZE = 50

# Schema definition for incoming Pub/Sub CloudEvent payload
MESSAGE_SCHEMA = {
    'type': 'object',
    'properties': {
        'date_partition': {'type': 'string'},
        'customer_id': {'type': 'string'},
        'run_id': {'type': 'string'},
        'refresh_status': {'type': 'boolean'},
        'refresh_country': {'type': 'boolean'},
        'lookback_days': {'type': ['integer', 'string']},
    },
    'required': ['date_partition'],
}

# Adding status and contentDetails does not change the channels.list cost.
CHANNEL_PARTS = 'id,snippet,statistics,topicDetails'
# brandingSettings is the same channels.list unit as snippet and status.
CHANNEL_PARTS_WITH_STATUS = (
    CHANNEL_PARTS + ',status,contentDetails,brandingSettings'
)


def _build_youtube_service() -> Any:
  """Builds a YouTube Data API v3 client for public metadata reads.

  Uses an API key when ``YOUTUBE_API_KEY`` or ``YOUTUBE_API_KEY_SECRET`` is
  set. Otherwise uses application-default credentials with the
  ``youtube.readonly`` scope. Service accounts are not accepted by the YouTube
  Data API, so the DV360 runtime should set the key secret.
  """
  from vet_common.youtube import YOUTUBE_READONLY_SCOPE  # pylint: disable=import-outside-toplevel
  from vet_common.youtube import youtube_api_key  # pylint: disable=import-outside-toplevel

  api_key = youtube_api_key()
  if api_key:
    return discovery.build(
        'youtube',
        'v3',
        developerKey=api_key,
        cache_discovery=False,
    )
  credentials, _ = google.auth.default(scopes=[YOUTUBE_READONLY_SCOPE])
  return discovery.build(
      'youtube',
      'v3',
      credentials=credentials,
      cache_discovery=False,
  )


def get_unprocessed_channel_ids(
    bq_client: bigquery.Client,
    project_id: str,
    dataset_id: str,
    source_table: str,
    target_table: str,
    date_partition: Optional[str] = None,
    customer_id: Optional[str] = None,
    id_column: Optional[str] = None,
    max_units: Optional[int] = None,
    lookback_days: Optional[int] = None,
    min_daily_impressions: Optional[int] = None,
) -> list[str]:
  """Queries BigQuery for channel IDs present in source placements missing in target metadata table.

  Supports flexible date_partition: if provided and not 'all', prunes the source
  table to the specific date partition. If omitted or 'all', scans across all
  historical source placements.

  The account filter column defaults to ``customer_id`` (Google Ads). Set
  ``VET_SOURCE_ID_COLUMN`` (or pass ``id_column``) to ``advertiser_id`` when
  ``source_table`` is a DV360 report table.

  Results are ordered by impressions descending and capped at
  ``max_units`` list calls (50 ids each). A retry then continues with the
  ids that are still absent from the target table.
  """
  resolved_id_column = resolve_source_id_column(id_column)
  if max_units is None:
    max_units = youtube_max_units()
  lookback_days = youtube_lookback_days(lookback_days)
  if min_daily_impressions is None:
    min_daily_impressions = youtube_min_daily_impressions('channel')
  where_clauses = [
      'channel_id IS NOT NULL',
      'TRIM(channel_id) != ""',
  ]
  query_params: list[Any] = []

  if date_partition and date_partition.lower() != 'all':
    where_clauses.append('DATE(datetime_updated) = DATE(@date_partition)')
    query_params.append(
        bigquery.ScalarQueryParameter(
            'date_partition', 'STRING', date_partition
        )
    )

  if customer_id and str(customer_id).lower() != 'all':
    where_clauses.append(
        f'{resolved_id_column} = @{resolved_id_column}'
    )
    query_params.append(
        bigquery.ScalarQueryParameter(
            resolved_id_column, 'STRING', str(customer_id)
        )
    )

  if exclude_unattributed_rows():
    where_clauses.append('IFNULL(unattributed, FALSE) = FALSE')

  where_sql = ' AND '.join(where_clauses)

  limit_sql = ''
  if max_units > 0:
    limit_sql = '\n    LIMIT @max_ids'
    query_params.append(
        bigquery.ScalarQueryParameter(
            'max_ids', 'INT64', max_units * CHUNK_SIZE
        )
    )

  threshold_sql = ''
  if min_daily_impressions > 0:
    # Latest snapshot impressions are the lookback-window total, not one day.
    threshold_sql = """
    WHERE SAFE_DIVIDE(impressions, @lookback_days) >= @min_daily_impressions"""
    query_params.append(
        bigquery.ScalarQueryParameter('lookback_days', 'INT64', lookback_days)
    )
    query_params.append(
        bigquery.ScalarQueryParameter(
            'min_daily_impressions', 'INT64', min_daily_impressions
        )
    )

  query = f"""
    SELECT channel_id
    FROM (
      SELECT channel_id, IFNULL(impressions, 0) AS impressions
      FROM `{project_id}.{dataset_id}.{source_table}`
      WHERE {where_sql}
        AND channel_id NOT IN (
          SELECT DISTINCT channel_id
          FROM `{project_id}.{dataset_id}.{target_table}`
          WHERE channel_id IS NOT NULL AND TRIM(channel_id) != ""
        )
      QUALIFY ROW_NUMBER() OVER (
        PARTITION BY channel_id ORDER BY datetime_updated DESC
      ) = 1
    )
    {threshold_sql}
    ORDER BY impressions DESC{limit_sql}
  """
  job_config = bigquery.QueryJobConfig(query_parameters=query_params)
  query_job = bq_client.query(query, job_config=job_config)
  results = query_job.result()
  return [str(row.channel_id) for row in results if row.channel_id]


def store_channel_status() -> bool:
  """True when this process should read and store status.madeForKids.

  The DV360 function sets ``VET_STORE_CHANNEL_STATUS``. The Ads path leaves it
  unset so its rows stay on the previous schema.
  """
  return os.environ.get('VET_STORE_CHANNEL_STATUS', '').strip().lower() in {
      '1',
      'true',
      'yes',
      'y',
  }


def get_channels_missing_made_for_kids(
    bq_client: bigquery.Client,
    project_id: str,
    dataset_id: str,
    source_table: str,
    target_table: str,
    date_partition: Optional[str] = None,
    max_units: Optional[int] = None,
) -> list[str]:
  """Channel ids already stored whose latest row has no made_for_kids value.

  ``date_partition`` of ``all`` or empty scans the target table. A real date
  limits the scan to channels that also appear in the source report that day.
  The impression threshold is not applied: this is a status backfill, still
  capped by ``max_units`` list calls (50 ids each).
  """
  if max_units is None:
    max_units = youtube_max_units()
  query_params: list[Any] = []
  date_filter = ''
  if date_partition and date_partition.lower() != 'all':
    date_filter = f"""
      AND channel_id IN (
        SELECT channel_id
        FROM `{project_id}.{dataset_id}.{source_table}`
        WHERE channel_id IS NOT NULL
          AND TRIM(channel_id) != ''
          AND DATE(datetime_updated) = DATE(@date_partition)
      )"""
    query_params.append(
        bigquery.ScalarQueryParameter(
            'date_partition', 'STRING', date_partition
        )
    )
  limit_sql = ''
  if max_units > 0:
    limit_sql = '\n    LIMIT @max_ids'
    query_params.append(
        bigquery.ScalarQueryParameter(
            'max_ids', 'INT64', max_units * CHUNK_SIZE
        )
    )
  query = f"""
    SELECT channel_id
    FROM (
      SELECT channel_id, made_for_kids
      FROM `{project_id}.{dataset_id}.{target_table}`
      WHERE channel_id IS NOT NULL AND TRIM(channel_id) != ''
      QUALIFY ROW_NUMBER() OVER (
        PARTITION BY channel_id ORDER BY datetime_updated DESC
      ) = 1
    )
    WHERE made_for_kids IS NULL{date_filter}
    ORDER BY channel_id{limit_sql}
  """
  job_config = bigquery.QueryJobConfig(query_parameters=query_params)
  rows = bq_client.query(query, job_config=job_config).result()
  return [str(row.channel_id) for row in rows if row.channel_id]


def get_channels_missing_country(
    bq_client: bigquery.Client,
    project_id: str,
    dataset_id: str,
    target_table: str,
    max_units: Optional[int] = None,
) -> list[str]:
  """Channels whose country was never stored with a source.

  One channels.list call covers 50 ids. The impression threshold is not
  applied. Rows that already have country_source are skipped.
  """
  if max_units is None:
    max_units = youtube_max_units()
  query_params: list[Any] = []
  limit_sql = ''
  if max_units > 0:
    limit_sql = '\n    LIMIT @max_ids'
    query_params.append(
        bigquery.ScalarQueryParameter(
            'max_ids', 'INT64', max_units * CHUNK_SIZE
        )
    )
  query = f"""
    SELECT channel_id
    FROM (
      SELECT channel_id, country_source
      FROM `{project_id}.{dataset_id}.{target_table}`
      WHERE channel_id IS NOT NULL AND TRIM(channel_id) != ''
      QUALIFY ROW_NUMBER() OVER (
        PARTITION BY channel_id ORDER BY datetime_updated DESC
      ) = 1
    )
    WHERE country_source IS NULL OR TRIM(country_source) = ''
    ORDER BY channel_id{limit_sql}
  """
  job_config = bigquery.QueryJobConfig(query_parameters=query_params)
  rows = bq_client.query(query, job_config=job_config).result()
  return [str(row.channel_id) for row in rows if row.channel_id]


def chunk_list(items: Sequence[Any], chunk_size: int) -> list[list[Any]]:
  """Splits a sequence into sublists of size up to chunk_size."""
  return [
      list(items[i : i + chunk_size]) for i in range(0, len(items), chunk_size)
  ]


def fetch_channel_metadata_from_youtube(
    youtube_service: Any,
    channel_ids: Sequence[str],
    now_iso: str,
    flush_callback: Optional[Callable[[list[dict[str, Any]]], None]] = None,
    flush_every_chunks: Optional[int] = None,
    flush_every_rows: Optional[int] = None,
    max_units: Optional[int] = None,
) -> list[dict[str, Any]]:
  """Fetches snippet, statistics, and topicDetails for channels in chunks of 50.

  Combines Core metadata (title, stats, topics) and Auxiliary metadata
  (description, customUrl handle, thumbnail URL) into a single API call per
  chunk.

  When ``flush_callback`` is set, rows are handed off every
  ``flush_every_chunks`` calls or ``flush_every_rows`` rows and dropped from
  memory. A ``quotaExceeded`` 403 flushes what is already fetched and raises
  ``YouTubeQuotaExceeded`` instead of discarding that progress.
  """
  if flush_every_chunks is None:
    flush_every_chunks = youtube_flush_every_chunks()
  if flush_every_rows is None:
    flush_every_rows = youtube_flush_every_rows()
  records: list[dict[str, Any]] = []
  saved = 0
  chunks_since_flush = 0
  chunks = chunk_list(list(channel_ids), CHUNK_SIZE)
  if max_units is not None and max_units > 0:
    chunks = chunks[:max_units]
  total_chunks = len(chunks)

  def _flush() -> int:
    nonlocal saved, chunks_since_flush
    if flush_callback and records:
      flush_callback(list(records))
      saved += len(records)
      records.clear()
    chunks_since_flush = 0
    return saved

  for idx, chunk in enumerate(chunks, start=1):
    logger.info(
        'Fetching YouTube metadata chunk %d of %d (%d channels)...',
        idx,
        total_chunks,
        len(chunk),
    )
    parts = (
        CHANNEL_PARTS_WITH_STATUS
        if store_channel_status()
        else CHANNEL_PARTS
    )
    try:
      request = youtube_service.channels().list(
          part=parts,
          id=','.join(chunk),
          maxResults=CHUNK_SIZE,
      )
      response = request.execute(num_retries=3)
    except googleapiclient_errors.HttpError as err:
      if is_youtube_quota_exceeded(err):
        _flush()
        logger.warning(
            'YouTube quotaExceeded on channel chunk %d; saved %d rows and'
            ' stopping without a retry.',
            idx,
            saved,
        )
        raise YouTubeQuotaExceeded(saved) from None
      logger.error('YouTube API HTTP error on chunk %d: %s', idx, err)
      raise

    items = response.get('items', [])
    found_channel_ids = set()

    for item in items:
      channel_id = item.get('id')
      if not channel_id:
        continue
      found_channel_ids.add(channel_id)

      snippet = item.get('snippet') or {}
      statistics = item.get('statistics') or {}
      topic_details = item.get('topicDetails') or {}

      thumbnails = snippet.get('thumbnails') or {}
      thumb_obj = (
          thumbnails.get('high')
          or thumbnails.get('medium')
          or thumbnails.get('default')
          or {}
      )
      thumbnail_url = thumb_obj.get('url')

      topic_categories = topic_details.get('topicCategories') or []
      clean_topics = [
          t.split('https://en.wikipedia.org/wiki/')[-1].strip('/')
          for t in topic_categories
          if 'https://en.wikipedia.org/wiki/' in t
          and t.split('https://en.wikipedia.org/wiki/')[-1].strip('/')
      ]

      brand = (item.get('brandingSettings') or {}).get('channel') or {}
      country = str(snippet.get('country') or brand.get('country') or '')
      language = str(
          snippet.get('defaultLanguage') or brand.get('defaultLanguage') or ''
      )
      title = str(snippet.get('title') or '')
      description = str(snippet.get('description') or '')
      record = {
          'channel_id': str(channel_id),
          'view_count': int(statistics.get('viewCount') or 0),
          'video_count': int(statistics.get('videoCount') or 0),
          'subscriber_count': int(statistics.get('subscriberCount') or 0),
          'title': title,
          'country': country,
          'topic_categories': topic_categories,
          'clean_topics': clean_topics,
          'datetime_updated': now_iso,
          'description': description,
          'custom_url': str(snippet.get('customUrl') or ''),
          'thumbnail_url': str(thumbnail_url or ''),
      }
      if store_channel_status():
        # Missing status stays NULL so the backfill can retry. A present
        # status object with no madeForKids flag is false, not unknown.
        status = item.get('status')
        if status is None:
          record['made_for_kids'] = None
        else:
          record['made_for_kids'] = bool(status.get('madeForKids', False))
        playlists = (item.get('contentDetails') or {}).get(
            'relatedPlaylists'
        ) or {}
        record['uploads_playlist_id'] = str(playlists.get('uploads') or '')
        record['default_language'] = language
        record['country_source'] = country_source_from_metadata(
            country, language, f'{title}\n{description}'
        )
      records.append(record)

    # Record tombstones for channels deleted, banned, or not found on YouTube
    missing_ids = set(chunk) - found_channel_ids
    if missing_ids:
      logger.warning(
          'YouTube API returned no results for %d channel(s) (tombstone records'
          ' created): %s',
          len(missing_ids),
          list(missing_ids)[:10],
      )
      for missing_id in missing_ids:
        tombstone = {
            'channel_id': str(missing_id),
            'view_count': 0,
            'video_count': 0,
            'subscriber_count': 0,
            'title': '',
            'country': '',
            'topic_categories': [],
            'clean_topics': [],
            'datetime_updated': now_iso,
            'description': '',
            'custom_url': '',
            'thumbnail_url': '',
        }
        if store_channel_status():
          # False, not NULL, so a deleted channel is not retried forever.
          tombstone['made_for_kids'] = False
          tombstone['uploads_playlist_id'] = ''
          tombstone['default_language'] = ''
          tombstone['country_source'] = 'snippet'
        records.append(tombstone)

    chunks_since_flush += 1
    if flush_callback and (
        chunks_since_flush >= flush_every_chunks
        or len(records) >= flush_every_rows
    ):
      _flush()

  _flush()
  return records


def run(
    date_partition: Optional[str] = None,
    customer_id: Optional[str] = None,
    run_id: Optional[str] = None,
    telemetry: Optional[PipelineTelemetryContext] = None,
    lookback_days: Optional[int] = None,
    refresh_status: bool = False,
    refresh_country: bool = False,
) -> int:
  """Main execution logic to discover, fetch YouTube channel metadata, and upsert to BigQuery."""
  telemetry = telemetry or PipelineTelemetryContext(
      logger=logger,
      service_name=os.environ.get('K_SERVICE', 'vet-yt-channel-fetcher'),
      customer_id=customer_id or 'all',
      run_id=run_id,
  )

  logger.info(
      'Starting YouTube channel fetcher for partition: %s (customer: %s)',
      date_partition or 'all',
      customer_id or 'all',
  )

  bq_client = bigquery.Client(project=GOOGLE_CLOUD_PROJECT)

  # Step 1: Identify channels needing metadata extraction.
  # refresh_status re-reads channels that already exist but have no
  # made_for_kids value. It does not apply the impression threshold.
  if refresh_country:
    unprocessed_channel_ids = get_channels_missing_country(
        bq_client=bq_client,
        project_id=GOOGLE_CLOUD_PROJECT,
        dataset_id=BIGQUERY_DATASET,
        target_table=TARGET_TABLE_NAME,
    )
  elif refresh_status:
    unprocessed_channel_ids = get_channels_missing_made_for_kids(
        bq_client=bq_client,
        project_id=GOOGLE_CLOUD_PROJECT,
        dataset_id=BIGQUERY_DATASET,
        source_table=SOURCE_TABLE_NAME,
        target_table=TARGET_TABLE_NAME,
        date_partition=date_partition,
    )
  else:
    unprocessed_channel_ids = get_unprocessed_channel_ids(
        bq_client=bq_client,
        project_id=GOOGLE_CLOUD_PROJECT,
        dataset_id=BIGQUERY_DATASET,
        source_table=SOURCE_TABLE_NAME,
        target_table=TARGET_TABLE_NAME,
        date_partition=date_partition,
        customer_id=customer_id,
        id_column=resolve_source_id_column(),
        lookback_days=lookback_days,
    )

  telemetry.log_step(
      step='DISCOVER_UNPROCESSED_CHANNELS',
      records_out=len(unprocessed_channel_ids),
      metadata={
          'date_partition': date_partition or 'all',
          'customer_id': customer_id or 'all',
      },
  )

  if not unprocessed_channel_ids:
    logger.info(
        'No new unprocessed channels found for partition %s.',
        date_partition or 'all',
    )
    telemetry.log_step(
        step='SKIPPED',
        records_out=0,
        metadata={'reason': 'No new channel IDs found in source table'},
    )
    return 0

  logger.info(
      'Discovered %d new channel(s) to fetch from YouTube API.',
      len(unprocessed_channel_ids),
  )

  # Step 2: Fetch metadata from YouTube API
  now_iso = (
      datetime.datetime.now(datetime.timezone.utc)
      .replace(microsecond=0)
      .isoformat()
  )
  youtube_service = _build_youtube_service()

  saved_rows = {'n': 0}
  quota_hit = False

  def _flush(batch: list[dict[str, Any]]) -> None:
    _upsert_channel_records(
        bq_client=bq_client,
        records=batch,
        customer_id=customer_id,
    )
    saved_rows['n'] += len(batch)
    telemetry.log_step(
        step='UPSERT_BIGQUERY',
        records_in=len(batch),
        records_out=saved_rows['n'],
    )

  try:
    leftover = fetch_channel_metadata_from_youtube(
        youtube_service=youtube_service,
        channel_ids=unprocessed_channel_ids,
        now_iso=now_iso,
        flush_callback=_flush,
        max_units=youtube_max_units(),
    )
    if leftover:
      _flush(leftover)
  except YouTubeQuotaExceeded as err:
    quota_hit = True
    logger.warning(
        'YouTube quotaExceeded for channels; %d rows are saved. Returning'
        ' success so this invocation is not retried.',
        err.written,
    )
    telemetry.log_step(
        step='QUOTA_EXCEEDED',
        status='SUCCESS',
        records_out=err.written,
    )

  written = saved_rows['n']
  telemetry.log_step(
      step='FETCH_YOUTUBE_METADATA',
      records_in=len(unprocessed_channel_ids),
      records_out=written,
      metadata={'quota_exceeded': quota_hit},
  )

  if KEYWORD_MATCH_TOPIC and written and not refresh_status and not refresh_country:
    publish_batch(
        project_id=GOOGLE_CLOUD_PROJECT,
        topic_id=KEYWORD_MATCH_TOPIC,
        messages=[{'ack_keyword_set_change': False}],
        logger=logger,
    )
    telemetry.log_step(
        step='PUBLISH_KEYWORD_MATCH',
        records_in=written,
        records_out=1,
        metadata={'topic': KEYWORD_MATCH_TOPIC},
    )

  logger.info(
      'Successfully fetched and saved %d YouTube channel records.', written
  )
  telemetry.log_step(
      step='COMPLETE',
      records_in=len(unprocessed_channel_ids),
      records_out=written,
      metadata={'quota_exceeded': quota_hit},
  )
  return written


def _upsert_channel_records(
    bq_client: bigquery.Client,
    records: list[dict[str, Any]],
    customer_id: Optional[str],
) -> None:
  """Writes one batch of channel rows and releases the buffer."""
  buffer = io.BytesIO()
  for record in records:
    buffer.write(json.dumps(record, ensure_ascii=False).encode('utf-8'))
    buffer.write(b'\n')
  buffer.seek(0)
  upsert_ndjson_to_bq(
      client=bq_client,
      ndjson_buffer=buffer,
      project_id=GOOGLE_CLOUD_PROJECT,
      dataset_id=BIGQUERY_DATASET,
      table_name=TARGET_TABLE_NAME,
      key_columns=['channel_id'],
      partition_date=None,
      log_prefix=f'[{customer_id or "all"}] ',
      logger=logger,
  )
  buffer.close()


@functions_framework.cloud_event
def main(cloud_event: cloudevents.http.CloudEvent) -> tuple[str, int]:
  """Eventarc Cloud Function entry point triggered by Pub/Sub."""
  event_id = cloud_event.get('id', '')
  telemetry = PipelineTelemetryContext(
      logger=logger,
      service_name=os.environ.get('K_SERVICE', 'vet-yt-channel-fetcher'),
      run_id=event_id,
  )

  try:
    data = parse_pubsub_cloudevent(cloud_event, schema=MESSAGE_SCHEMA)
  except Exception as e:  # pylint: disable=broad-exception-caught
    logger.exception('Failed to parse CloudEvent payload: %s', e)
    telemetry.log_step(
        step='ERROR',
        status='FAILED',
        error=e,
        metadata={'event_id': event_id},
    )
    return f'Bad Request: {e}', 400

  if not data:
    logger.warning('CloudEvent contained invalid or empty payload; skipping.')
    telemetry.log_step(
        step='ERROR',
        status='FAILED',
        metadata={
            'event_id': event_id,
            'error': 'Payload schema validation failed',
        },
    )
    return 'Invalid message schema', 400

  date_partition = data['date_partition']
  customer_id = entity_id_from_message(data, resolve_source_id_column())
  run_id = data.get('run_id') or event_id
  lookback_raw = data.get('lookback_days')
  refresh_status = bool(data.get('refresh_status', False))
  refresh_country = bool(data.get('refresh_country', False))
  telemetry.set_customer_id(customer_id)

  try:
    run(
        date_partition=date_partition,
        customer_id=customer_id,
        run_id=run_id,
        telemetry=telemetry,
        lookback_days=int(lookback_raw) if lookback_raw else None,
        refresh_status=refresh_status,
        refresh_country=refresh_country,
    )
    return 'OK', 200
  except YouTubeQuotaExceeded as err:
    logger.warning(
        'YouTube quotaExceeded; saved channel rows will not be refetched: %s',
        err,
    )
    telemetry.log_step(
        step='QUOTA_EXCEEDED',
        status='SUCCESS',
        records_out=err.written,
    )
    return 'OK', 200
  except Exception as e:  # pylint: disable=broad-exception-caught
    logger.exception(
        'Unexpected error executing YouTube channel fetcher pipeline: %s', e
    )
    telemetry.log_step(
        step='ERROR',
        status='FAILED',
        error=e,
        metadata={
            'date_partition': date_partition,
            'customer_id': customer_id,
        },
    )
    return f'Internal Server Error: {e}', 500
