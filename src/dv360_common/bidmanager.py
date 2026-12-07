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
"""Bid Manager API v2 query bodies and report polling.

MEDIA_COST and TOTAL_CONVERSIONS are intentionally absent. Combining them with
this YouTube report returned HTTP 400. Revenue is METRIC_REVENUE_ADVERTISER,
which is already in advertiser currency (for example TRY), not micros.
"""

import datetime
import logging
import time
from typing import Any, Callable, Optional

from vet_common.dates import get_lookback_date_range

REPORT_METRICS = (
    'METRIC_IMPRESSIONS',
    'METRIC_CLICKS',
    'METRIC_REVENUE_ADVERTISER',
    'METRIC_TRUEVIEW_VIEWS',
)
CHANNEL_GROUP_BYS = (
    'FILTER_ADVERTISER_CURRENCY',
    'FILTER_PLACEMENT_ALL_YOUTUBE_CHANNELS',
    'FILTER_PLACEMENT_NAME_ALL_YOUTUBE_CHANNELS',
)
VIDEO_GROUP_BYS = (
    'FILTER_ADVERTISER_CURRENCY',
    'FILTER_TRUEVIEW_URL',
)
# Names that must never be sent. MEDIA_COST + TOTAL_CONVERSIONS is invalid.
FORBIDDEN_METRIC_TOKENS = ('MEDIA_COST', 'TOTAL_CONVERSIONS')

_DONE = 'DONE'
_IN_PROGRESS = {'QUEUED', 'RUNNING'}
_FAILED = {'FAILED'}


def _date_obj(value: str) -> dict[str, int]:
  year, month, day = value.split('-')
  return {'year': int(year), 'month': int(month), 'day': int(day)}


def build_data_range(
    lookback_days: int,
    today: Optional[datetime.date] = None,
) -> dict[str, Any]:
  """Builds a CUSTOM_DATES range covering the lookback window through today."""
  start, end = get_lookback_date_range(lookback_days, today=today)
  return {
      'range': 'CUSTOM_DATES',
      'customStartDate': _date_obj(start),
      'customEndDate': _date_obj(end),
  }


def _assert_metrics_allowed(metrics: tuple[str, ...]) -> None:
  for metric in metrics:
    for token in FORBIDDEN_METRIC_TOKENS:
      if token in metric:
        raise ValueError(f'Metric {metric} is not supported for DV360 YouTube reports.')


def build_query_body(
    kind: str,
    advertiser_id: str,
    lookback_days: int,
    title: str,
    today: Optional[datetime.date] = None,
    timezone_code: str = 'Etc/UTC',
) -> dict[str, Any]:
  """Builds a YOUTUBE query with a DAILY schedule.

  Args:
      kind: ``channel`` or ``video``.
      advertiser_id: Advertiser the query filters to.
      lookback_days: Window stored on the query metadata.
      title: Stable title used to find the query again.
      today: Reference date for the data range. Defaults to today.
      timezone_code: Schedule timezone. Defaults to UTC.

  Returns:
      A Bid Manager v2 query resource body.
  """
  if kind == 'channel':
    group_bys = CHANNEL_GROUP_BYS
  elif kind == 'video':
    group_bys = VIDEO_GROUP_BYS
  else:
    raise ValueError(f'Unknown report kind: {kind}')
  _assert_metrics_allowed(REPORT_METRICS)
  start_date = today or datetime.date.today()
  return {
      'metadata': {
          'title': title,
          'dataRange': build_data_range(lookback_days, today=today),
          'format': 'CSV',
      },
      'params': {
          'type': 'YOUTUBE',
          'groupBys': list(group_bys),
          'filters': [{
              'type': 'FILTER_ADVERTISER',
              'value': str(advertiser_id),
          }],
          'metrics': list(REPORT_METRICS),
      },
      'schedule': {
          'frequency': 'DAILY',
          'startDate': _date_obj(start_date.isoformat()),
          'nextRunTimezoneCode': timezone_code,
      },
  }


def query_title(kind: str, advertiser_id: str) -> str:
  """Stable title for a query this toolbox creates."""
  label = 'channels' if kind == 'channel' else 'placements'
  return f'VET DV360 YouTube {label} {advertiser_id}'


def build_run_body(
    lookback_days: int,
    today: Optional[datetime.date] = None,
) -> dict[str, Any]:
  """Body for queries.run."""
  return {'dataRange': build_data_range(lookback_days, today=today)}


def report_state(report: dict[str, Any]) -> str:
  """Returns the Bid Manager report state, or an empty string."""
  metadata = report.get('metadata') or {}
  status = metadata.get('status') or {}
  return str(status.get('state') or '')


def report_storage_path(report: dict[str, Any]) -> str:
  """Returns googleCloudStoragePath for a report, if present."""
  metadata = report.get('metadata') or {}
  status = metadata.get('status') or {}
  return str(
      status.get('googleCloudStoragePath')
      or metadata.get('googleCloudStoragePath')
      or ''
  )


def report_id(report: dict[str, Any]) -> str:
  """Returns the report id."""
  key = report.get('key') or {}
  return str(key.get('reportId') or '')


def _report_sort_key(report: dict[str, Any]) -> tuple[str, int]:
  metadata = report.get('metadata') or {}
  status = metadata.get('status') or {}
  finish = str(status.get('finishTime') or '')
  raw_id = report_id(report)
  numeric = int(raw_id) if raw_id.isdigit() else 0
  return finish, numeric


def select_latest_done_report(
    reports: list[dict[str, Any]],
    target_report_id: Optional[str] = None,
) -> Optional[dict[str, Any]]:
  """Picks the newest DONE report that has a Cloud Storage path.

  Args:
      reports: Reports from queries.reports.list.
      target_report_id: When set, only that report is eligible. Used after
        queries.run so an older DONE file is not reused.

  Returns:
      The chosen report, or None.
  """
  done = []
  for report in reports:
    if report_state(report) != _DONE or not report_storage_path(report):
      continue
    if target_report_id and report_id(report) != str(target_report_id):
      continue
    done.append(report)
  if not done:
    return None
  return max(done, key=_report_sort_key)


def _targeted(reports: list[dict[str, Any]], target_report_id: Optional[str]):
  if not target_report_id:
    return reports
  return [
      report for report in reports if report_id(report) == str(target_report_id)
  ]


def poll_for_done_report(
    list_reports: Callable[[], list[dict[str, Any]]],
    target_report_id: Optional[str] = None,
    max_attempts: int = 6,
    base_delay_seconds: float = 2.0,
    max_delay_seconds: float = 60.0,
    sleep_fn: Callable[[float], None] = time.sleep,
    logger: Optional[logging.Logger] = None,
) -> dict[str, Any]:
  """Polls until a DONE report is available, with exponential backoff.

  Args:
      list_reports: Zero-arg callable that returns the current report list.
      target_report_id: Optional report id that must reach DONE.
      max_attempts: How many times to list reports.
      base_delay_seconds: First sleep. Later sleeps double until the cap.
      max_delay_seconds: Cap on a single sleep.
      sleep_fn: Sleep implementation. Tests pass a fake.
      logger: Optional logger.

  Returns:
      The DONE report dict.

  Raises:
      RuntimeError: If the targeted report (or every listed report) failed.
      TimeoutError: If no DONE report appeared before the attempt budget.
  """
  log = logger or logging.getLogger(__name__)
  delay = base_delay_seconds
  for attempt in range(1, max_attempts + 1):
    reports = list_reports()
    chosen = select_latest_done_report(
        reports, target_report_id=target_report_id
    )
    if chosen is not None:
      log.info(
          'Bid Manager report %s is DONE on attempt %d.',
          report_id(chosen),
          attempt,
      )
      return chosen

    scoped = _targeted(reports, target_report_id)
    if scoped and all(report_state(report) in _FAILED for report in scoped):
      raise RuntimeError(
          f'Bid Manager report failed (report_id={target_report_id or "latest"}).'
      )
    if attempt == max_attempts:
      break
    states = sorted({report_state(report) or 'UNKNOWN' for report in scoped})
    log.info(
        'Bid Manager report not DONE (attempt %d/%d, states=%s). Sleeping %.1fs.',
        attempt,
        max_attempts,
        states or ['none'],
        delay,
    )
    sleep_fn(delay)
    delay = min(delay * 2, max_delay_seconds)
  raise TimeoutError(
      'Timed out waiting for a DONE Bid Manager report'
      + (f' {target_report_id}' if target_report_id else '')
      + '.'
  )


def is_transient_status(status_code: Optional[int]) -> bool:
  """True for HTTP statuses worth retrying with backoff."""
  return status_code in {429, 500, 502, 503, 504}


def execute_with_backoff(
    call: Callable[[], Any],
    max_attempts: int = 5,
    base_delay_seconds: float = 2.0,
    sleep_fn: Callable[[float], None] = time.sleep,
    logger: Optional[logging.Logger] = None,
) -> Any:
  """Runs ``call`` and retries transient HTTP errors with exponential backoff."""
  log = logger or logging.getLogger(__name__)
  delay = base_delay_seconds
  last_error: Optional[BaseException] = None
  for attempt in range(1, max_attempts + 1):
    try:
      return call()
    except Exception as exc:  # pylint: disable=broad-except
      status = getattr(getattr(exc, 'resp', None), 'status', None)
      retry = is_transient_status(status) or any(
          token in str(exc).lower()
          for token in ('timeout', 'temporarily unavailable', 'connection reset')
      )
      last_error = exc
      if not retry or attempt == max_attempts:
        raise
      log.warning(
          'Transient Bid Manager error on attempt %d/%d; retrying in %.1fs.',
          attempt,
          max_attempts,
          delay,
      )
      sleep_fn(delay)
      delay = min(delay * 2, 60.0)
  if last_error:
    raise last_error
  raise RuntimeError('execute_with_backoff finished without a result.')
