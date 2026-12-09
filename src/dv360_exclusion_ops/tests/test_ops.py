"""Multi-advertiser dry-run, suppression, monthly cap, and Slack format."""

import json

import flask
import pytest
from dv360_exclusion_ops.main import deliver_summary
from dv360_exclusion_ops.main import load_slack_secret
from dv360_exclusion_ops.main import main
from dv360_exclusion_ops.main import post_slack
from dv360_exclusion_ops.main import run_daily
from dv360_exclusion_ops.main import run_monthly
from dv360_exclusion_ops.main import run_shared
from dv360_exclusion_ops.main import slack_text
from dv360_exclusion_ops.main import summary_records
from dv360_exclusion_ops.plan import closed_channel_ids
from dv360_exclusion_ops.plan import manual_removals
from dv360_exclusion_ops.plan import monthly_removals
from dv360_exclusion_ops.sheets import COMMON_TABS
from dv360_exclusion_ops.sheets import tab_name
from dv360_exclusion_ops.slack import daily_summary
from dv360_exclusion_ops.slack import monthly_summary
from dv360_excluder.plan import DEFAULT_ADVERTISER_IDS
from dv360_excluder.plan import AdvertiserNotAllowed
from dv360_excluder.plan import assert_advertiser_allowed


CHANNEL = 'UCabcdefghijklmnopqrstuv'
OTHER = 'UCbbbbbbbbbbbbbbbbbbbbbb'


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


def test_one_list_is_applied_to_every_advertiser_that_is_missing_it():
  calls = []
  result = run_shared(
      ['6791933647', '6791913770', '6792170618', '6791937547'],
      candidates=[_row(CHANNEL, 20), _row(OTHER, 5)],
      live_by_advertiser={
          '6791933647': {CHANNEL},
          '6791913770': set(),
          '6792170618': {CHANNEL, OTHER},
          '6791937547': set(),
      },
      common_suppressed=set(),
      manual_by_advertiser={'6791933647': {OTHER}},
      open_ids={CHANNEL, OTHER},
      previous_by_advertiser={},
      deletes_by_advertiser={},
      impressions_by_advertiser={
          '6791933647': 200,
          '6791913770': 0,
          '6792170618': 50,
          '6791937547': 0,
      },
      dry_run=True,
      apply_fn=lambda advertiser_id, rows: calls.append((advertiser_id, rows)),
  )
  assert calls == []
  by_id = {row['advertiser_id']: row for row in result['advertisers']}
  assert by_id['6791933647']['add'] == []
  assert by_id['6791933647']['already_listed'][0]['channel_id'] == CHANNEL
  assert by_id['6791933647']['suppressed'][0]['channel_id'] == OTHER
  assert [row['channel_id'] for row in by_id['6791913770']['add']] == [CHANNEL, OTHER]
  assert by_id['6791913770']['no_delivery'] is True
  assert by_id['6792170618']['add'] == []
  assert [row['channel_id'] for row in by_id['6791937547']['add']] == [CHANNEL, OTHER]
  assert result['common']['added'] == 2
  assert result['common']['total'] == 2
  held = run_shared(
      ['6791933647', '6791913770'],
      candidates=[_row(CHANNEL), _row(OTHER)],
      live_by_advertiser={'6791933647': set(), '6791913770': set()},
      common_suppressed={CHANNEL},
      manual_by_advertiser={},
      open_ids={CHANNEL, OTHER},
      previous_by_advertiser={},
      deletes_by_advertiser={},
      impressions_by_advertiser={'6791933647': 10, '6791913770': 10},
      dry_run=True,
  )
  assert held['common']['total'] == 1
  for row in held['advertisers']:
    assert [item['channel_id'] for item in row['add']] == [OTHER]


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


def test_monthly_cap_is_the_shared_list():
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
  rows[0]['no_delivery'] = True
  rows[0]['added'] = 2
  common = {'added': 4, 'total': 1000}
  text = daily_summary(rows, common)
  positions = [text.index(name) for name in names.values()]
  assert text.index('Ortak liste') < positions[0]
  assert positions == sorted(positions)
  assert 'Bugün 4 kanal eklendi. Ortak listede 1000 kanal var.' in text
  assert 'Marka A\nBugün 2 kanal eklendi. Listede 100 negatif kanal var. yayın yok' in text
  assert 'gösterim payı hesaplanamadı' in text
  assert 'Bugün 2 kanal eklendi. Listede 102 negatif kanal var. Eklenenlerin gösterim payı %1,2.' in text
  assert 'FLO' not in text
  monthly = monthly_summary([{
      'advertiser_id': '6791933647',
      'display_name': 'Marka A',
      'removed': 2,
      'total': 80,
      'blocked': False,
      'error': '',
  }, {
      'advertiser_id': '6791913770',
      'display_name': 'Marka B',
      'removed': 0,
      'total': 10,
      'blocked': True,
      'error': 'liste okunamadi',
  }], {
      'removed': 2,
      'blocked': False,
      'reasons': {'tv': 2},
      'sample_names': ['Dizi Bir', 'Dizi Iki'],
  })
  assert monthly.index('Ortak liste') < monthly.index('Marka A') < monthly.index('Marka B')
  assert '2 kanal ortak listeden çıkarıldı. Nedenler: tv (2). İlk kanallar: Dizi Bir, Dizi Iki.' in monthly
  assert '2 kanal listeden çıkarıldı. Listede 80 negatif kanal var.' in monthly
  assert 'Hata: liste okunamadi' in monthly
  blocked = monthly_summary([], {'blocked': True, 'would_remove': 600, 'cap': 500})
  assert 'Uyarı: 600 kanal muaf görünüyor, güvenlik sınırı 500. Silme yapılmadı.' in blocked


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


def test_sheet_is_one_shared_list_plus_brand_rows():
  assert COMMON_TABS == ('Aday', 'Çocuk', 'Muaf', 'Özet')
  assert tab_name('Marka:A/B', 'Aday') == 'Marka A B — Aday'


def test_missing_slack_secret_stores_the_prepared_text():
  rows = [{
      'advertiser_id': '6791933647',
      'display_name': 'Marka A',
      'added': 1,
      'total': 4,
      'no_delivery': True,
  }]
  message = 'hazir metin'
  records = summary_records('2026-12-09', 'daily', {'added': 1, 'total': 3}, rows, message, 'run')
  stored = []
  posted = []
  destination = deliver_summary(
      slack_enabled=True,
      secret='',
      message=message,
      records=records,
      insert_fn=stored.append,
      poster=posted.append,
  )
  assert destination == 'bigquery'
  assert posted == []
  assert stored[0][0]['brand'] == 'Ortak liste'
  assert stored[0][0]['slack_text'] == message
  assert stored[0][1]['brand'] == 'Marka A'
  assert stored[0][1]['note'] == 'yayın yok'
  assert stored[0][1]['advertiser_id'] == '6791933647'
  sent = deliver_summary(
      slack_enabled=True,
      secret='https://hooks.slack.com/services/example',
      message=message,
      records=records,
      insert_fn=lambda _rows: None,
      poster=posted.append,
  )
  assert sent == 'slack'
  assert posted[0]['kind'] == 'webhook'
  assert 'hooks.slack.com' not in message
