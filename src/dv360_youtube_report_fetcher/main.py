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

"""Fetch DV360 YouTube channel and placement reports into BigQuery.

Reads the latest DONE Bid Manager report for configured query ids (or creates
a DAILY query when ``DV360_CREATE_QUERIES`` is set), downloads the CSV from
``googleCloudStoragePath``, and MERGEs rows into ``dv360_report_channel`` and
``dv360_report_video``. Phase 1 does not write exclusions.
"""

import datetime
import io
import json
import os
import re
import time
import traceback
import urllib.parse
from typing import Any, Callable, Optional

import functions_framework
from google.cloud import bigquery
from googleapiclient import discovery
from dv360_common.auth import DV360_SCOPES
from dv360_common.auth import load_service_account_credentials
from dv360_common.bidmanager import build_query_body
from dv360_common.bidmanager import build_run_body
from dv360_common.bidmanager import execute_with_backoff
from dv360_common.bidmanager import poll_for_done_report
from dv360_common.bidmanager import query_title
from dv360_common.bidmanager import report_id
from dv360_common.bidmanager import report_storage_path
from dv360_common.bidmanager import select_latest_done_report
from dv360_common.parsing import parse_report_csv
from vet_common.bq import get_existing_partition_ids
from vet_common.bq import upsert_ndjson_to_bq
from vet_common.events import parse_pubsub_cloudevent
from vet_common.logging import PipelineTelemetryContext
from vet_common.logging import get_service_logger
from vet_common.pubsub import publish_batch

logger = get_service_logger()

CHANNEL_TABLE = 'dv360_report_channel'
VIDEO_TABLE = 'dv360_report_video'

MESSAGE_SCHEMA = {
    'type': 'object',
    'properties': {
        'advertiser_id': {'type': 'string'},
        'lookback_days': {'type': 'number'},
        'channel_query_id': {'type': 'string'},
        'video_query_id': {'type': 'string'},
    },
    'required': ['advertiser_id'],
}


class TransientHttpError(Exception):
  """HTTP status that ``execute_with_backoff`` should retry."""

  def __init__(self, status_code: int):
    super().__init__(f'Transient HTTP {status_code}')
    self.resp = type('Resp', (), {'status': status_code})()


def _flag(name: str) -> bool:
  return os.environ.get(name, '').strip().lower() in {'1', 'true', 'yes', 'y'}


def _redact_url(url: str) -> str:
  parts = urllib.parse.urlsplit(url)
  return urllib.parse.urlunsplit((parts.scheme, parts.netloc, parts.path, '', ''))


def _redact_text(text: str) -> str:
  """Strips query strings from URLs so signed GCS links are not logged."""
  if not text:
    return text

  def _replace(match: re.Match[str]) -> str:
    raw = match.group(0)
    trimmed = raw.rstrip(').,;\'"')
    return _redact_url(trimmed) + raw[len(trimmed):]

  return re.sub(r'https?://[^\s<>]+', _replace, text)


class ReportDownloadError(Exception):
  """Download failure whose message never contains a signed URL."""


def _log_failure(message: str, err: BaseException) -> None:
  """Logs an exception with signed URLs removed from the message and traceback.

  ``logger.exception`` and ``exc_info=True`` print ``raise_for_status`` text,
  which includes the full ``googleCloudStoragePath`` query string. Format the
  traceback ourselves and redact it first.
  """
  buffer = io.StringIO()
  traceback.print_exception(type(err), err, err.__traceback__, file=buffer)
  logger.error('%s\n%s', _redact_text(message), _redact_text(buffer.getvalue()))


def download_report_csv(
    url: str,
    credentials: Any = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> str:
  """Downloads a Bid Manager CSV with a plain GET.

  ``googleCloudStoragePath`` is a signed URL. Sending it through
  ``AuthorizedSession`` adds an Authorization header and Cloud Storage returns
  403. The same URL succeeds with no identity header. ``credentials`` is
  accepted so callers stay compatible and is not sent.

  Args:
      url: Signed Cloud Storage URL from the DONE report.
      credentials: Unused. Kept so existing call sites do not change.
      sleep_fn: Sleep used between retries of transient HTTP statuses.

  Returns:
      The CSV text.
  """
  del credentials
  import requests  # pylint: disable=import-outside-toplevel

  redacted = _redact_url(url)
  logger.info('Downloading Bid Manager CSV from %s', redacted)

  def _get() -> str:
    try:
      response = requests.get(url, timeout=180, stream=True)
    except requests.RequestException as exc:
      raise ReportDownloadError(
          f'Bid Manager CSV download failed for {redacted}: {_redact_text(str(exc))}'
      ) from None
    try:
      if response.status_code in {429, 500, 502, 503, 504}:
        raise TransientHttpError(response.status_code)
      if response.status_code >= 400:
        # Do not call raise_for_status(): its message embeds the signed URL.
        raise ReportDownloadError(
            'Bid Manager CSV download failed with HTTP'
            f' {response.status_code} from {redacted}'
        )
      chunks: list[bytes] = []
      for chunk in response.iter_content(chunk_size=1024 * 1024):
        if chunk:
          chunks.append(chunk)
    finally:
      response.close()
    return b''.join(chunks).decode('utf-8-sig')

  return execute_with_backoff(_get, sleep_fn=sleep_fn, logger=logger)


def _execute(request: Any) -> Any:
  return execute_with_backoff(request.execute, logger=logger)


def list_reports(service: Any, query_id: str) -> list[dict[str, Any]]:
  """Lists every report for a query, following nextPageToken."""
  reports: list[dict[str, Any]] = []
  page_token = None
  while True:
    kwargs: dict[str, Any] = {'queryId': str(query_id)}
    if page_token:
      kwargs['pageToken'] = page_token
    response = _execute(service.queries().reports().list(**kwargs))
    reports.extend(response.get('reports') or [])
    page_token = response.get('nextPageToken')
    if not page_token:
      return reports


def find_query_id_by_title(service: Any, title: str) -> str:
  """Returns the id of an existing query with this exact title, or ''."""
  page_token = None
  while True:
    kwargs: dict[str, Any] = {'orderBy': 'queryId desc'}
    if page_token:
      kwargs['pageToken'] = page_token
    response = _execute(service.queries().list(**kwargs))
    for query in response.get('queries') or []:
      metadata = query.get('metadata') or {}
      if metadata.get('title') == title and query.get('queryId'):
        return str(query['queryId'])
    page_token = response.get('nextPageToken')
    if not page_token:
      return ''


def ensure_query_id(
    service: Any,
    kind: str,
    advertiser_id: str,
    lookback_days: int,
    configured_id: str,
    create_queries: bool,
    today: datetime.date,
) -> str:
  """Uses the configured query id, or creates a DAILY query when allowed."""
  if configured_id:
    return str(configured_id)
  if not create_queries:
    raise ValueError(
        f'No {kind} query id configured. Set the query id or'
        ' DV360_CREATE_QUERIES=true to create a DAILY query.'
    )
  title = query_title(kind, advertiser_id)
  existing = find_query_id_by_title(service, title)
  if existing:
    logger.info('Reusing DV360 %s query %s titled %s.', kind, existing, title)
    return existing
  timezone_code = os.environ.get('DV360_REPORT_TIMEZONE', 'Etc/UTC')
  body = build_query_body(
      kind=kind,
      advertiser_id=advertiser_id,
      lookback_days=lookback_days,
      title=title,
      today=today,
      timezone_code=timezone_code,
  )
  created = _execute(service.queries().create(body=body))
  created_id = str(created.get('queryId') or '')
  if not created_id:
    raise RuntimeError(f'Bid Manager did not return a {kind} query id.')
  logger.info(
      'Created DV360 %s query %s for advertiser %s with schedule DAILY.',
      kind,
      created_id,
      advertiser_id,
  )
  return created_id


def resolve_done_report(
    service: Any,
    query_id: str,
    lookback_days: int,
    force_run: bool,
    today: datetime.date,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
  """Returns a DONE report, running the query when there is nothing to reuse."""
  if not force_run:
    existing = select_latest_done_report(list_reports(service, query_id))
    if existing is not None:
      logger.info(
          'Using latest DONE report %s for query %s.',
          report_id(existing),
          query_id,
      )
      return existing

  started = _execute(
      service.queries().run(
          queryId=str(query_id),
          body=build_run_body(lookback_days, today=today),
      )
  )
  started_id = report_id(started)
  logger.info(
      'Started Bid Manager query %s report %s.', query_id, started_id or '(new)'
  )
  return poll_for_done_report(
      lambda: list_reports(service, query_id),
      target_report_id=started_id or None,
      sleep_fn=sleep_fn,
      logger=logger,
  )


def _records_to_buffer(records: list[dict[str, Any]]) -> io.BytesIO:
  buffer = io.BytesIO()
  for record in records:
    buffer.write(json.dumps(record, ensure_ascii=False).encode('utf-8'))
    buffer.write(b'\n')
  buffer.seek(0)
  return buffer


def _merge_records(
    bq_client: bigquery.Client,
    records: list[dict[str, Any]],
    table_name: str,
    key_columns: list[str],
    partition_date: datetime.date,
    log_prefix: str,
) -> None:
  project_id = os.environ['GOOGLE_CLOUD_PROJECT']
  dataset_id = os.environ['VID_EXCL_BIGQUERY_DATASET']
  upsert_ndjson_to_bq(
      client=bq_client,
      ndjson_buffer=_records_to_buffer(records),
      project_id=project_id,
      dataset_id=dataset_id,
      table_name=table_name,
      key_columns=key_columns,
      partition_date=partition_date,
      log_prefix=log_prefix,
      logger=logger,
  )


def _existing_ids(
    bq_client: bigquery.Client,
    table_name: str,
    id_column: str,
    partition_date: datetime.date,
) -> set[str]:
  project_id = os.environ['GOOGLE_CLOUD_PROJECT']
  dataset_id = os.environ['VID_EXCL_BIGQUERY_DATASET']
  return get_existing_partition_ids(
      client=bq_client,
      project_id=project_id,
      dataset_id=dataset_id,
      table_name=table_name,
      id_column=id_column,
      partition_date=partition_date,
      logger=logger,
  )


def _publish_downstream(
    advertiser_id: str,
    partition_date: datetime.date,
    topic_env: str,
    lookback_days: int,
) -> None:
  """Notifies the YouTube metadata fetcher for this advertiser and day."""
  topic_id = os.environ.get(topic_env, '').strip()
  if not topic_id:
    return
  publish_batch(
      project_id=os.environ['GOOGLE_CLOUD_PROJECT'],
      topic_id=topic_id,
      messages=[{
          'advertiser_id': advertiser_id,
          'customer_id': advertiser_id,
          'date_partition': partition_date.isoformat(),
          'lookback_days': int(lookback_days),
      }],
      logger=logger,
  )


def fetch_kind(
    service: Any,
    credentials: Any,
    kind: str,
    advertiser_id: str,
    lookback_days: int,
    configured_query_id: str,
    create_queries: bool,
    force_run: bool,
    today: datetime.date,
    updated_at: str,
    sleep_fn: Callable[[float], None] = time.sleep,
    download_fn: Optional[Callable[[str, Any], str]] = None,
) -> tuple[str, list[dict[str, Any]]]:
  """Resolves a query, downloads its latest CSV, and parses rows."""
  query_id = ensure_query_id(
      service=service,
      kind=kind,
      advertiser_id=advertiser_id,
      lookback_days=lookback_days,
      configured_id=configured_query_id,
      create_queries=create_queries,
      today=today,
  )
  report = resolve_done_report(
      service=service,
      query_id=query_id,
      lookback_days=lookback_days,
      force_run=force_run,
      today=today,
      sleep_fn=sleep_fn,
  )
  storage_path = report_storage_path(report)
  if not storage_path:
    raise RuntimeError(f'DONE {kind} report {report_id(report)} has no CSV path.')
  downloader = download_fn or (
      lambda url, creds: download_report_csv(url, creds, sleep_fn=sleep_fn)
  )
  csv_text = downloader(storage_path, credentials)
  records = parse_report_csv(
      csv_text=csv_text,
      kind=kind,
      advertiser_id=advertiser_id,
      updated_at=updated_at,
  )
  return query_id, records


def run(
    advertiser_id: str,
    lookback_days: int,
    channel_query_id: str = '',
    video_query_id: str = '',
    telemetry: Optional[PipelineTelemetryContext] = None,
    bid_manager_service: Optional[Any] = None,
    credentials: Optional[Any] = None,
    bq_client: Optional[bigquery.Client] = None,
    today: Optional[datetime.date] = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    download_fn: Optional[Callable[[str, Any], str]] = None,
) -> dict[str, int]:
  """Fetches channel and video reports and MERGEs them into BigQuery.

  Args:
      advertiser_id: DV360 advertiser id.
      lookback_days: Window passed to queries.run and to newly created queries.
      channel_query_id: Existing channel query. Env is the fallback.
      video_query_id: Existing placement query. Env is the fallback.
      telemetry: Optional telemetry context.
      bid_manager_service: Optional Bid Manager client for tests.
      credentials: Optional credentials for tests.
      bq_client: Optional BigQuery client for tests.
      today: Partition date. Defaults to today.
      sleep_fn: Sleep used by polling. Tests pass a fake.
      download_fn: Optional CSV downloader for tests.

  Returns:
      Counts of channel and video rows merged.
  """
  telemetry = telemetry or PipelineTelemetryContext(
      logger=logger,
      service_name=os.environ.get('K_SERVICE', 'vet-dv360-youtube-report-fetcher'),
      customer_id=advertiser_id,
  )
  today = today or datetime.date.today()
  updated_at = (
      datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat()
  )
  channel_query_id = (
      channel_query_id or os.environ.get('DV360_CHANNEL_QUERY_ID', '')
  ).strip()
  video_query_id = (
      video_query_id or os.environ.get('DV360_VIDEO_QUERY_ID', '')
  ).strip()
  create_queries = _flag('DV360_CREATE_QUERIES')
  force_run = _flag('DV360_RUN_QUERY')

  if credentials is None:
    credentials = load_service_account_credentials(DV360_SCOPES, logger=logger)
  if bid_manager_service is None:
    bid_manager_service = discovery.build(
        'doubleclickbidmanager',
        'v2',
        credentials=credentials,
        cache_discovery=False,
    )
  if bq_client is None:
    bq_client = bigquery.Client(project=os.environ.get('GOOGLE_CLOUD_PROJECT'))

  counts = {'channel_rows': 0, 'video_rows': 0}
  failed: list[str] = []
  for kind, configured_id, table_name, key_columns, id_field, topic_env in (
      (
          'channel',
          channel_query_id,
          CHANNEL_TABLE,
          ['advertiser_id', 'currency', 'channel_url'],
          'channel_id',
          'VID_EXCL_YOUTUBE_CHANNEL_PUBSUB_TOPIC',
      ),
      (
          'video',
          video_query_id,
          VIDEO_TABLE,
          ['advertiser_id', 'currency', 'placement_url'],
          'video_id',
          'VID_EXCL_YOUTUBE_VIDEO_PUBSUB_TOPIC',
      ),
  ):
    try:
      _, records = fetch_kind(
          service=bid_manager_service,
          credentials=credentials,
          kind=kind,
          advertiser_id=advertiser_id,
          lookback_days=lookback_days,
          configured_query_id=configured_id,
          create_queries=create_queries,
          force_run=force_run,
          today=today,
          updated_at=updated_at,
          sleep_fn=sleep_fn,
          download_fn=download_fn,
      )
    except Exception as err:  # pylint: disable=broad-except
      # A channel failure must not skip the placement query, or the reverse.
      safe = ReportDownloadError(_redact_text(str(err)))
      _log_failure(
          f'[{advertiser_id}] {kind} report failed: {safe}',
          err,
      )
      telemetry.log_step(
          step=f'{kind.upper()}_FAILED',
          status='FAILED',
          error=safe,
          metadata={'query_id': configured_id},
      )
      failed.append(kind)
      continue
    telemetry.log_step(
        step=f'PARSE_{kind.upper()}_CSV',
        records_out=len(records),
        metadata={'query_configured': bool(configured_id)},
    )
    if not records:
      logger.info('[%s] No %s rows in the Bid Manager CSV.', advertiser_id, kind)
      continue
    entity_ids = {
        str(record[id_field])
        for record in records
        if record.get(id_field) and not record.get('unattributed')
    }
    already_loaded = _existing_ids(
        bq_client=bq_client,
        table_name=table_name,
        id_column=id_field,
        partition_date=today,
    )
    new_ids = entity_ids - already_loaded
    _merge_records(
        bq_client=bq_client,
        records=records,
        table_name=table_name,
        key_columns=key_columns,
        partition_date=today,
        log_prefix=f'[{advertiser_id}] ',
    )
    if new_ids:
      _publish_downstream(
          advertiser_id=advertiser_id,
          partition_date=today,
          topic_env=topic_env,
          lookback_days=lookback_days,
      )
    counts[f'{kind}_rows'] = len(records)
    telemetry.log_step(
        step=f'MERGE_{kind.upper()}',
        records_in=len(records),
        records_out=len(records),
        metadata={
            'table': table_name,
            'entity_ids': len(entity_ids),
            'new_ids': len(new_ids),
        },
    )

  telemetry.log_step(
      step='COMPLETE',
      status='FAILED' if failed else 'SUCCESS',
      records_out=counts['channel_rows'] + counts['video_rows'],
      metadata={**counts, 'failed_kinds': failed},
  )
  if failed:
    raise ReportDownloadError(
        'DV360 YouTube report fetch failed for: '
        + ', '.join(failed)
        + '. The other report was still attempted.'
    )
  return counts


@functions_framework.cloud_event
def main(cloud_event: Any) -> None:
  """Pub/Sub entry point. One message is one advertiser."""
  payload = parse_pubsub_cloudevent(
      cloud_event=cloud_event,
      schema=MESSAGE_SCHEMA,
      logger=logger,
  )
  if not payload:
    return
  advertiser_id = str(payload['advertiser_id'])
  lookback_days = int(
      payload.get('lookback_days') or os.environ.get('DV360_LOOKBACK_DAYS') or 30
  )
  event_id = (
      cloud_event.get('id')
      if hasattr(cloud_event, 'get')
      else getattr(cloud_event, 'id', None)
  )
  telemetry = PipelineTelemetryContext(
      logger=logger,
      service_name=os.environ.get('K_SERVICE', 'vet-dv360-youtube-report-fetcher'),
      customer_id=advertiser_id,
      run_id=event_id,
  )
  telemetry.log_step(
      step='INITIALIZE',
      status='SUCCESS',
      metadata={'lookback_days': lookback_days},
  )
  try:
    run(
        advertiser_id=advertiser_id,
        lookback_days=lookback_days,
        channel_query_id=str(payload.get('channel_query_id') or ''),
        video_query_id=str(payload.get('video_query_id') or ''),
        telemetry=telemetry,
    )
  except Exception as err:  # pylint: disable=broad-except
    safe = ReportDownloadError(_redact_text(str(err)))
    _log_failure(
        f'[{advertiser_id}] DV360 YouTube report fetch failed: {safe}',
        err,
    )
    telemetry.log_step(step='ERROR', status='FAILED', error=safe)
