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
"""CLI for advertiser-level negative YouTube channel targeting.

Default mode is dry-run. --apply is required before any create or delete.
The service account key is loaded from Secret Manager and is never printed.
"""

import argparse
import csv
import json
import os
import sys
from typing import Any, Optional, TextIO

from dv360_excluder.plan import DEFAULT_BATCH_SIZE
from dv360_excluder.plan import TARGETING_TYPE
from dv360_excluder.plan import AdvertiserNotAllowed
from dv360_excluder.plan import assert_advertiser_allowed
from dv360_excluder.plan import chunked
from dv360_excluder.plan import create_edit_body
from dv360_excluder.plan import created_ids_by_channel
from dv360_excluder.plan import delete_edit_body
from dv360_excluder.plan import ids_to_add
from dv360_excluder.plan import negative_channel_ids
from dv360_excluder.plan import parse_channel_csv
from dv360_excluder.plan import sample_body

LOG_FIELDS = (
    'advertiser_id',
    'channel_id',
    'assigned_targeting_option_id',
    'action',
    'batch_index',
)


def list_assigned_options(service: Any, advertiser_id: str) -> list[dict]:
  """Lists advertiser YouTube-channel assigned targeting options. v5."""
  options: list[dict] = []
  page_token = None
  while True:
    kwargs: dict[str, Any] = {
        'advertiserId': advertiser_id,
        'targetingType': TARGETING_TYPE,
        'pageSize': 1000,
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


def edit_assigned(service: Any, advertiser_id: str, body: dict) -> dict:
  return (
      service.advertisers()
      .editAssignedTargetingOptions(advertiserId=advertiser_id, body=body)
      .execute()
  )


def build_service(secret_id: str, project_id: str) -> Any:
  """Builds a Display & Video 360 v5 client. Does not log the key."""
  import googleapiclient.discovery  # pylint: disable=import-outside-toplevel
  from dv360_common.auth import DISPLAY_VIDEO_SCOPE  # pylint: disable=import-outside-toplevel
  from dv360_common.auth import load_service_account_credentials  # pylint: disable=import-outside-toplevel

  credentials = load_service_account_credentials(
      scopes=(DISPLAY_VIDEO_SCOPE,),
      secret_id=secret_id,
      project_id=project_id,
  )
  return googleapiclient.discovery.build(
      'displayvideo',
      'v5',
      credentials=credentials,
      cache_discovery=False,
  )


def _write_log_rows(path: str, rows: list[dict[str, str]]) -> None:
  with open(path, 'w', encoding='utf-8', newline='') as handle:
    writer = csv.DictWriter(handle, fieldnames=LOG_FIELDS)
    writer.writeheader()
    writer.writerows(rows)


def _read_log_rows(path: str) -> list[dict[str, str]]:
  with open(path, encoding='utf-8', newline='') as handle:
    reader = csv.DictReader(handle)
    if not reader.fieldnames or 'assigned_targeting_option_id' not in reader.fieldnames:
      raise ValueError('Rollback CSV must have assigned_targeting_option_id.')
    return list(reader)


def format_dry_run(
    advertiser_id: str,
    requested: list[str],
    invalid: list[str],
    existing_count: int,
    to_add: list[str],
    batch_size: int,
) -> str:
  batches = chunked(to_add, batch_size)
  report = {
      'mode': 'dry-run',
      'api': 'displayvideo v5',
      'method': 'advertisers.editAssignedTargetingOptions',
      'advertiser_id': advertiser_id,
      'requested': len(requested),
      'invalid': invalid,
      'already_negative': len(requested) - len(to_add),
      'existing_negative_channels': existing_count,
      'to_add': len(to_add),
      'batch_size': batch_size,
      'batches': [len(batch) for batch in batches],
      'sample_request': sample_body(to_add),
  }
  return json.dumps(report, indent=2, ensure_ascii=False)


def apply_channels(
    service: Any,
    advertiser_id: str,
    to_add: list[str],
    batch_size: int,
    log_path: str,
) -> list[dict[str, str]]:
  """Creates negatives in batches. Stops at the first error. Writes the log."""
  written: list[dict[str, str]] = []
  for index, batch in enumerate(chunked(to_add, batch_size), start=1):
    try:
      response = edit_assigned(
          service, advertiser_id, create_edit_body(batch)
      )
    except Exception as err:  # pylint: disable=broad-exception-caught
      _write_log_rows(log_path, written)
      raise RuntimeError(
          f'Create batch {index} failed after {len(written)} options were'
          f' logged to {log_path}: {err}'
      ) from err
    mapped = created_ids_by_channel(response)
    missing = [channel_id for channel_id in batch if channel_id not in mapped]
    for channel_id in batch:
      if channel_id not in mapped:
        continue
      written.append({
          'advertiser_id': advertiser_id,
          'channel_id': channel_id,
          'assigned_targeting_option_id': mapped[channel_id],
          'action': 'create',
          'batch_index': str(index),
      })
    _write_log_rows(log_path, written)
    if missing:
      raise RuntimeError(
          f'Create batch {index} did not return ids for {len(missing)}'
          f' channels. Logged {len(written)} options to {log_path}.'
          ' Stopping.'
      )
  return written


def rollback(
    service: Any,
    log_path: str,
    batch_size: int,
) -> int:
  """Deletes only the assigned option ids recorded in the create log."""
  rows = [
      row for row in _read_log_rows(log_path)
      if (row.get('action') or 'create') == 'create'
      and (row.get('assigned_targeting_option_id') or '').strip()
  ]
  if not rows:
    return 0
  advertisers = {str(row.get('advertiser_id') or '').strip() for row in rows}
  for advertiser_id in advertisers:
    assert_advertiser_allowed(advertiser_id)
  deleted = 0
  by_advertiser: dict[str, list[str]] = {}
  for row in rows:
    by_advertiser.setdefault(row['advertiser_id'], []).append(
        row['assigned_targeting_option_id']
    )
  for advertiser_id, option_ids in by_advertiser.items():
    unique_ids = list(dict.fromkeys(option_ids))
    for index, batch in enumerate(chunked(unique_ids, batch_size), start=1):
      try:
        edit_assigned(service, advertiser_id, delete_edit_body(batch))
      except Exception as err:  # pylint: disable=broad-exception-caught
        raise RuntimeError(
            f'Delete batch {index} failed after {deleted} options for'
            f' advertiser {advertiser_id}: {err}'
        ) from err
      deleted += len(batch)
  return deleted


def run(
    args: argparse.Namespace,
    service: Optional[Any] = None,
    stdout: Optional[TextIO] = None,
) -> int:
  out = stdout or sys.stdout
  advertiser_id = assert_advertiser_allowed(args.advertiser)
  if args.rollback and args.apply:
    raise SystemExit('--rollback and --apply cannot be used together.')
  if args.rollback:
    if service is None:
      service = build_service(args.secret_id, args.project)
    deleted = rollback(service, args.rollback, args.batch_size)
    print(json.dumps({
        'mode': 'rollback',
        'deleted': deleted,
        'log': args.rollback,
    }, indent=2), file=out)
    return 0

  csv_text = args.csv_file.read()
  requested, invalid = parse_channel_csv(csv_text)
  if service is None:
    service = build_service(args.secret_id, args.project)
  existing = negative_channel_ids(
      list_assigned_options(service, advertiser_id)
  )
  to_add = ids_to_add(requested, existing)
  if not args.apply:
    print(
        format_dry_run(
            advertiser_id,
            requested,
            invalid,
            len(existing),
            to_add,
            args.batch_size,
        ),
        file=out,
    )
    return 0
  if not args.log_csv:
    raise SystemExit('--apply requires --log-csv.')
  if invalid:
    raise SystemExit(
        f'Refusing to apply: {len(invalid)} invalid channel ids.'
    )
  written = apply_channels(
      service, advertiser_id, to_add, args.batch_size, args.log_csv
  )
  print(json.dumps({
      'mode': 'apply',
      'added': len(written),
      'skipped_existing': len(requested) - len(to_add),
      'log': args.log_csv,
  }, indent=2), file=out)
  return 0


def build_parser() -> argparse.ArgumentParser:
  parser = argparse.ArgumentParser(
      description=(
          'Add advertiser-level negative YouTube channels. '
          'Dry-run unless --apply is set.'
      )
  )
  parser.add_argument('--csv', dest='csv_file', type=argparse.FileType('r', encoding='utf-8'))
  parser.add_argument('--advertiser', default='6791933647')
  parser.add_argument('--batch-size', type=int, default=DEFAULT_BATCH_SIZE)
  parser.add_argument('--apply', action='store_true')
  parser.add_argument('--dry-run', action='store_true', help='Default. No create or delete.')
  parser.add_argument('--log-csv', default='')
  parser.add_argument('--rollback', default='')
  parser.add_argument(
      '--secret-id',
      default=os.environ.get('DV360_SA_KEY_SECRET', 'dv360-3gen-automations'),
  )
  parser.add_argument(
      '--project',
      default=os.environ.get('GOOGLE_CLOUD_PROJECT', ''),
  )
  return parser


def main(argv: Optional[list[str]] = None) -> int:
  parser = build_parser()
  args = parser.parse_args(argv)
  if not args.rollback and args.csv_file is None:
    parser.error('--csv is required unless --rollback is set.')
  try:
    return run(args)
  except AdvertiserNotAllowed as err:
    print(str(err), file=sys.stderr)
    return 2


if __name__ == '__main__':
  sys.exit(main())
