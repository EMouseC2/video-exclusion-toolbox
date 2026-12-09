"""Multi-advertiser dry-run, suppression, monthly cap, and Slack format."""

import json

import flask
import pytest
from dv360_exclusion_ops.main import load_slack_secret
from dv360_exclusion_ops.main import main
from dv360_exclusion_ops.main import post_slack
from dv360_exclusion_ops.main import run_daily
from dv360_exclusion_ops.main import run_monthly
from dv360_exclusion_ops.main import slack_text
from dv360_exclusion_ops.plan import closed_channel_ids
from dv360_exclusion_ops.plan import manual_removals
from dv360_exclusion_ops.plan import monthly_removals
from dv360_exclusion_ops.sheets import tab_name
from dv360_exclusion_ops.slack import daily_summary
from dv360_exclusion_ops.slack import monthly_summary
from dv360_excluder.plan import DEFAULT_ADVERTISER_IDS
from dv360_excluder.plan import AdvertiserNotAllowed
from dv360_excluder.plan import assert_advertiser_allowed


CHANNEL = 'UCabcdefghijklmnopqrstuv'


def _row(channel_id, impressions=10, reason='keyword', title='Kanal'):
  return {
      'channel_id': channel_id,
      'impressions_7d': impressions,
      'exclude_reason': reason,
      'title': title,
  }


def test_allowlist_is_the_four_advertisers_in_slack_order():
  assert DEFAULT_ADVERTISER_IDS == (
      '6791933647',
      '6791913770',
      '6792170618',
      '6791937547',
  )
  for advertiser_id in DEFAULT_ADVERTISER_IDS:
    assert assert_advertiser_allowed(advertiser_id) == advertiser_id
  with pytest.raises(AdvertiserNotAllowed):
    assert_advertiser_allowed('111')


def test_dry_run_does_not_call_apply_and_keeps_advertisers_apart():
  calls = []

  def apply_fn(rows):
    calls.append(rows)
    return rows

  first = run_daily(
      '6791933647',
      candidates=[_row(CHANNEL, 20), _row('UCbbbbbbbbbbbbbbbbbbbbbb')],
      live_ids={'UCbbbbbbbbbbbbbbbbbbbbbb'},
      suppressed=set(),
      open_ids={CHANNEL, 'UCbbbbbbbbbbbbbbbbbbbbbb'},
      previous_live=set(),
      our_deletes=set(),
      dry_run=True,
      apply_fn=apply_fn,
      total_impressions=200,
  )
  second = run_daily(
      '6791913770',
      candidates=[_row(CHANNEL, 5)],
      live_ids=set(),
      suppressed={CHANNEL},
      open_ids={CHANNEL},
      previous_live=set(),
      our_deletes=set(),
      dry_run=True,
      apply_fn=apply_fn,
  )
  assert calls == []
  assert [row['channel_id'] for row in first['add']] == [CHANNEL]
  assert first['already_listed'][0]['channel_id'] == 'UCbbbbbbbbbbbbbbbbbbbbbb'
  assert first['impression_share'] == pytest.approx(0.1)
  assert second['add'] == []
  assert second['suppressed'][0]['channel_id'] == CHANNEL
  assert first['advertiser_id'] != second['advertiser_id']


def test_closed_channels_are_not_added_and_first_snapshot_is_not_manual():
  closed = closed_channel_ids([CHANNEL], [])
  assert closed == [CHANNEL]
  result = run_daily(
      '6792170618',
      candidates=[_row(CHANNEL)],
      live_ids=set(),
      suppressed=set(),
      open_ids=set(),
      previous_live=set(),
      our_deletes=set(),
      dry_run=True,
  )
  assert result['add'] == []
  assert result['closed'][0]['channel_id'] == CHANNEL
  assert manual_removals(set(), {'UC1111111111111111111111'}, set()) == []
  assert manual_removals(
      {'UC1111111111111111111111', CHANNEL},
      {'UC1111111111111111111111'},
      set(),
  ) == [CHANNEL]


def test_apply_runs_only_when_dry_run_is_false():
  seen = []
  result = run_daily(
      '6791937547',
      candidates=[_row(CHANNEL)],
      live_ids=set(),
      suppressed=set(),
      open_ids={CHANNEL},
      previous_live={'UCgonegonegonegonegonegone'},
      our_deletes=set(),
      dry_run=False,
      apply_fn=lambda rows: seen.append(rows) or [{'channel_id': CHANNEL}],
  )
  assert len(seen) == 1
  assert result['applied'][0]['channel_id'] == CHANNEL
  assert result['manual_removals'] == ['UCgonegonegonegonegonegone']


def test_monthly_cap_blocks_deletes_for_each_advertiser():
  rows = [{
      'channel_id': f'UCxxxxxxxxxxxxxxxxxxx{index:03d}'[:24],
      'included': False,
      'hold_reason': 'tv',
      'title': f'Kanal {index}',
  } for index in range(501)]
  blocked = monthly_removals(rows, cap=500)
  assert blocked['blocked'] is True
  assert blocked['removals'] == []
  assert blocked['would_remove'] == 501
  executed = run_monthly(rows, cap=500, dry_run=False, delete_fn=lambda _rows: [1])
  assert executed['deleted'] == []
  shorts = [{
      'channel_id': CHANNEL,
      'included': False,
      'hold_reason': 'short',
      'assigned_targeting_option_id': 'opt-1',
  }]
  kept = run_monthly(shorts, cap=500, dry_run=False, delete_fn=lambda _rows: _rows)
  assert kept['deleted'] == []


def test_slack_one_message_follows_caller_order_and_names():
  names = {
      '6791933647': 'Marka A',
      '6791913770': 'Marka B',
      '6792170618': 'Marka C',
      '6791937547': 'Marka D',
  }
  rows = [{
      'advertiser_id': advertiser_id,
      'display_name': display_name,
      'added': index,
      'total': 100 + index,
      'impression_share': 0.012 if index else None,
      'error': '',
  } for index, (advertiser_id, display_name) in enumerate(names.items())]
  rows[1]['impression_share'] = None
  text = daily_summary(rows)
  positions = [text.index(name) for name in names.values()]
  assert positions == sorted(positions)
  assert 'Marka A\nBugün yeni kanal eklenmedi. Listede 100 kanal var.' in text
  assert 'gösterim payı hesaplanamadı' in text
  assert 'Bugün 2 kanal eklendi. Listede 102 kanal var. Eklenenlerin gösterim payı %1,2.' in text
  assert 'FLO' not in text
  monthly = monthly_summary([{
      'advertiser_id': '6791933647',
      'display_name': 'Marka A',
      'removed': 2,
      'blocked': False,
      'reasons': {'tv': 2},
      'sample_names': ['Dizi Bir', 'Dizi Iki'],
      'error': '',
  }, {
      'advertiser_id': '6791913770',
      'display_name': 'Marka B',
      'blocked': True,
      'would_remove': 600,
      'cap': 500,
      'error': 'liste okunamadi',
  }])
  assert monthly.index('Marka A') < monthly.index('Marka B')
  assert '2 kanal listeden çıkarıldı. Nedenler: tv (2). İlk kanallar: Dizi Bir, Dizi Iki.' in monthly
  assert 'Uyarı: 600 kanal muaf görünüyor, güvenlik sınırı 500. Silme yapılmadı.' in monthly
  assert 'Hata: liste okunamadi' in monthly


def test_slack_secret_missing_does_not_echo_a_value():
  class Broken:
    def access_secret_version(self, name):
      del name
      raise RuntimeError('secret payload must not be copied')

  with pytest.raises(RuntimeError, match='dv360-slack-webhook is missing') as caught:
    load_slack_secret(Broken(), 'gmscopycat')
  assert 'secret payload' not in str(caught.value)
  assert slack_text('') == ''
  with pytest.raises(RuntimeError, match='dv360-slack-webhook is missing'):
    post_slack('', 'mesaj', lambda _payload: None)


def test_http_dry_run_does_not_execute(monkeypatch):
  def fail(_payload):
    raise AssertionError('execute must not run')

  monkeypatch.setattr('dv360_exclusion_ops.runner.execute', fail, raising=False)
  response = main(flask.Request.from_values(json={'mode': 'daily_add'}, method='POST'))
  body = json.loads(response.get_data(as_text=True))
  assert response.status_code == 200
  assert body['dry_run'] is True
  assert body['advertisers'] == list(DEFAULT_ADVERTISER_IDS)


def test_sheet_tabs_use_the_display_name():
  assert tab_name('Marka:A/B', 'Aday') == 'Marka A B — Aday'
  assert tab_name('Marka A', 'Muaf') != tab_name('Marka B', 'Muaf')
