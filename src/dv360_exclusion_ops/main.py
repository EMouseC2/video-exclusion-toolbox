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
"""HTTP entry for daily adds, the 09:00 Slack summary, and the monthly audit.

``dry_run`` defaults to true. Schedulers that should write send false.
Brand names come from DV360 advertiser displayName. Secrets are never logged.
"""

import datetime
import json
import os
from typing import Any, Optional

import flask
import functions_framework
from dv360_exclusion_ops.plan import active_common_list
from dv360_exclusion_ops.plan import blocked_ids
from dv360_exclusion_ops.plan import channels_to_add
from dv360_exclusion_ops.plan import impression_share
from dv360_exclusion_ops.plan import manual_removals
from dv360_exclusion_ops.plan import monthly_removals
from dv360_exclusion_ops.slack import daily_summary
from dv360_exclusion_ops.slack import monthly_summary
from dv360_exclusion_ops.slack import reason_counts
from dv360_excluder.plan import configured_advertiser_ids
from dv360_excluder.plan import create_edit_body
from dv360_excluder.plan import delete_edit_body
from vet_common.logging import get_service_logger

logger = get_service_logger()

SLACK_SECRET_ID = 'dv360-slack-webhook'
SLACK_CHANNEL_ID = os.environ.get('DV360_SLACK_CHANNEL_ID', 'C0CQZLMS3MX')


def advertiser_order() -> tuple[str, ...]:
  return configured_advertiser_ids(os.environ.get('DV360_WRITE_ADVERTISER_IDS', ''))


def run_daily(
    advertiser_id: str,
    *,
    candidates: list[dict],
    live_ids: set[str],
    suppressed: set[str],
    open_ids: set[str],
    previous_live: set[str],
    our_deletes: set[str],
    dry_run: bool,
    apply_fn=None,
    total_impressions: Optional[float] = None,
) -> dict:
  """Plans one advertiser's adds. ``apply_fn`` runs only when dry_run is false."""
  manual = manual_removals(previous_live, live_ids, our_deletes)
  blocked = set(suppressed) | set(manual)
  decision = channels_to_add(candidates, live_ids, blocked, open_ids)
  applied = []
  if not dry_run and decision['add']:
    if apply_fn is None:
      raise RuntimeError('apply_fn is required when dry_run is false.')
    applied = apply_fn(decision['add'])
  added_impressions = sum(float(row.get('impressions_7d') or 0) for row in decision['add'])
  if total_impressions is None:
    total_impressions = sum(float(row.get('impressions_7d') or 0) for row in candidates)
  return {
      'advertiser_id': advertiser_id,
      'dry_run': dry_run,
      'add': decision['add'],
      'applied': applied,
      'already_listed': decision['already_listed'],
      'suppressed': decision['suppressed'],
      'closed': decision['closed'],
      'manual_removals': manual,
      'added': len(applied) if not dry_run else len(decision['add']),
      'total': len(live_ids) + (0 if dry_run else len(applied)),
      'impression_share': impression_share(added_impressions, total_impressions),
      'no_delivery': total_impressions == 0,
  }


def run_shared(
    advertiser_ids: list[str],
    *,
    candidates: list[dict],
    live_by_advertiser: dict[str, set[str]],
    common_suppressed: set[str],
    manual_by_advertiser: dict[str, set[str]],
    open_ids: set[str],
    previous_by_advertiser: dict[str, set[str]],
    deletes_by_advertiser: dict[str, set[str]],
    impressions_by_advertiser: dict[str, float],
    dry_run: bool,
    apply_fn=None,
) -> dict:
  """Applies one candidate list to every advertiser. Missing ids are the only adds."""
  common_rows = active_common_list(candidates, open_ids, common_suppressed)
  results = []
  for advertiser_id in advertiser_ids:
    total = impressions_by_advertiser.get(advertiser_id, 0)
    result = run_daily(
        advertiser_id,
        candidates=candidates,
        live_ids=set(live_by_advertiser.get(advertiser_id, set())),
        suppressed=blocked_ids(
            common_suppressed, manual_by_advertiser.get(advertiser_id, set())
        ),
        open_ids=open_ids,
        previous_live=set(previous_by_advertiser.get(advertiser_id, set())),
        our_deletes=set(deletes_by_advertiser.get(advertiser_id, set())),
        dry_run=dry_run,
        apply_fn=(
            None if apply_fn is None else (lambda rows, adv=advertiser_id: apply_fn(adv, rows))
        ),
        total_impressions=total,
    )
    results.append(result)
  added_ids = set()
  for result in results:
    source = result['applied'] if not dry_run else result['add']
    added_ids.update(row['channel_id'] for row in source)
  return {
      'common': {'added': len(added_ids), 'total': len(common_rows)},
      'advertisers': results,
      'common_rows': common_rows,
  }


def run_monthly(
    live_rows: list[dict],
    *,
    cap: int,
    dry_run: bool,
    delete_fn=None,
) -> dict:
  """Removes Turkish-exemption channels unless the count is above ``cap``."""
  plan = monthly_removals(live_rows, cap=cap)
  deleted = []
  if plan['blocked'] or dry_run or not plan['removals']:
    return {**plan, 'deleted': deleted, 'dry_run': dry_run}
  if delete_fn is None:
    raise RuntimeError('delete_fn is required when dry_run is false.')
  deleted = delete_fn(plan['removals'])
  return {**plan, 'deleted': deleted, 'dry_run': dry_run}


def summary_row(result: dict, display_name: str, error: str = '') -> dict:
  return {
      'advertiser_id': result['advertiser_id'],
      'display_name': display_name,
      'added': 0 if result.get('dry_run') else result.get('added', 0),
      'total': result.get('total', 0),
      'impression_share': result.get('impression_share'),
      'no_delivery': result.get('no_delivery', False),
      'error': error,
  }


def monthly_row(advertiser_id: str, display_name: str, result: dict, error: str = '') -> dict:
  removals = result.get('deleted') or result.get('removals') or []
  names = [str(row.get('title') or row.get('channel_id')) for row in removals[:5]]
  return {
      'advertiser_id': advertiser_id,
      'display_name': display_name,
      'removed': 0 if result.get('dry_run') else len(result.get('deleted') or []),
      'blocked': result.get('blocked', False),
      'would_remove': result.get('would_remove', 0),
      'cap': result.get('cap'),
      'reasons': reason_counts(removals if not result.get('blocked') else []),
      'sample_names': names,
      'error': error,
  }


def summary_records(
    summary_date: str,
    mode: str,
    common: dict,
    rows: list[dict],
    message: str,
    run_id: str,
) -> list[dict]:
  """Rows for daily_summary. The Slack text is stored so another job can send it."""
  records = [{
      'summary_date': summary_date,
      'brand': 'Ortak liste',
      'advertiser_id': None,
      'added': int(common.get('added') or 0),
      'removed': int(common.get('removed') or 0),
      'total': int(common.get('total') or 0),
      'impression_share': None,
      'note': common.get('note') or common.get('error') or '',
      'slack_text': message,
      'mode': mode,
      'run_id': run_id,
  }]
  for row in rows:
    records.append({
        'summary_date': summary_date,
        'brand': row.get('display_name') or row.get('advertiser_id') or '',
        'advertiser_id': row.get('advertiser_id'),
        'added': int(row.get('added') or 0),
        'removed': int(row.get('removed') or 0),
        'total': int(row.get('total') or 0),
        'impression_share': row.get('impression_share'),
        'note': row.get('error') or ('yayın yok' if row.get('no_delivery') else ''),
        'slack_text': message,
        'mode': mode,
        'run_id': run_id,
    })
  return records


def deliver_summary(
    *,
    slack_enabled: bool,
    secret: str,
    message: str,
    records: list[dict],
    insert_fn,
    poster=None,
) -> str:
  """Stores the summary in BigQuery. Posts to Slack only when enabled and configured."""
  insert_fn(records)
  if not slack_enabled or not (secret or '').strip():
    if slack_enabled and not (secret or '').strip():
      logger.error(
          'Slack secret %s is missing or unreadable. Summary was stored in daily_summary.',
          SLACK_SECRET_ID,
      )
    return 'bigquery'
  post_slack(secret, message, poster)
  return 'slack'


def slack_text(secret: str) -> str:
  """Classifies a secret without returning it. Empty means not configured."""
  value = (secret or '').strip()
  if not value:
    return ''
  if value.startswith('https://hooks.slack.com/'):
    return 'webhook'
  if value.startswith('xoxb-'):
    return 'bot'
  return 'invalid'


def load_slack_secret(secret_client: Any, project_id: str, secret_id: str = SLACK_SECRET_ID) -> str:
  name = f'projects/{project_id}/secrets/{secret_id}/versions/latest'
  try:
    response = secret_client.access_secret_version(name=name)
  except Exception as err:  # pylint: disable=broad-exception-caught
    logger.error(
        'Slack secret %s is missing or unreadable. Summary was not sent.',
        secret_id,
    )
    raise RuntimeError(
        f'Slack secret {secret_id} is missing or unreadable.'
    ) from err
  raw = response.payload.data
  text = raw.decode('utf-8').strip() if isinstance(raw, bytes) else str(raw).strip()
  if not text:
    logger.error(
        'Slack secret %s is empty. Summary was not sent.', secret_id
    )
    raise RuntimeError(f'Slack secret {secret_id} is empty.')
  kind = slack_text(text)
  if kind == 'invalid':
    logger.error(
        'Slack secret %s is not a webhook URL or bot token. Summary was not sent.',
        secret_id,
    )
    raise RuntimeError(
        f'Slack secret {secret_id} is not a webhook URL or bot token.'
    )
  return text


def post_slack(secret: str, message: str, poster) -> None:
  kind = slack_text(secret)
  if kind == 'webhook':
    poster({'kind': 'webhook', 'text': message})
    return
  if kind == 'bot':
    poster({
        'kind': 'bot',
        'channel': SLACK_CHANNEL_ID,
        'text': message,
    })
    return
  logger.error(
      'Slack secret %s is missing or unreadable. Summary was not sent.',
      SLACK_SECRET_ID,
  )
  raise RuntimeError(f'Slack secret {SLACK_SECRET_ID} is missing or unreadable.')


def change_row(
    advertiser_id: str,
    channel_id: str,
    option_id: str,
    action: str,
    reason: str,
    run_id: str,
) -> dict:
  return {
      'advertiser_id': advertiser_id,
      'channel_id': channel_id,
      'assigned_targeting_option_id': option_id,
      'action': action,
      'reason': reason,
      'event_time': datetime.datetime.now(datetime.timezone.utc).isoformat(),
      'run_id': run_id,
  }


@functions_framework.http
def main(request: flask.Request) -> flask.Response:
  """Scheduler entry. Body mode is daily_add, daily_summary, or monthly_audit."""
  payload = request.get_json(silent=True) or {}
  if not isinstance(payload, dict):
    payload = {}
  mode = str(payload.get('mode') or 'daily_add')
  dry_run = bool(payload.get('dry_run', True))
  body = {
      'status': 'Success',
      'mode': mode,
      'dry_run': dry_run,
      'advertisers': list(advertiser_order()),
      'message': (
          'Dry-run only. Pass dry_run false from the scheduler to write.'
          if dry_run else 'Write mode requested.'
      ),
  }
  if mode not in {'daily_add', 'daily_summary', 'monthly_audit'}:
    body['status'] = 'Failed'
    body['message'] = f'Unknown mode: {mode}'
    return flask.Response(json.dumps(body), status=400, mimetype='application/json')
  if mode == 'daily_add' and dry_run:
    return flask.Response(
        json.dumps(body, ensure_ascii=False), status=200, mimetype='application/json'
    )
  from dv360_exclusion_ops.runner import execute  # pylint: disable=import-outside-toplevel

  try:
    result = execute(payload)
  except Exception as err:  # pylint: disable=broad-exception-caught
    logger.error('%s failed: %s', mode, err)
    body['status'] = 'Failed'
    body['message'] = str(err)
    return flask.Response(
        json.dumps(body, ensure_ascii=False), status=500, mimetype='application/json'
    )
  return flask.Response(
      json.dumps(result, ensure_ascii=False), status=200, mimetype='application/json'
  )


def dv360_edit_body_for_add(channel_ids: list[str]) -> dict:
  return create_edit_body(channel_ids)


def dv360_edit_body_for_delete(option_ids: list[str]) -> dict:
  return delete_edit_body(option_ids)
