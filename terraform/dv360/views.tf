locals {
  dv360_dataset = "${var.project_id}.${var.bq_dataset}"

  # A stored footer has no real placement. Currency, URL, and id are all empty
  # or an exact total label (Total, Toplam, Genel toplam). Channel names are
  # not tested: "Totally Handy", "filtresizgunlugum", and names ending in ":"
  # are real channels and stay, including when impressions is set. Do not
  # prefix-match those names. youtube.com stays; it is the unattributed bucket,
  # not the grand total. Do not delete the base tables.
  report_total_labels = "'total', 'totals', 'grand total', 'toplam', 'genel toplam'"

  video_report_not_footer = <<-EOT
    NOT (
      (
        currency IS NULL
        OR TRIM(IFNULL(currency, '')) = ''
        OR LOWER(TRIM(currency)) IN (${local.report_total_labels})
      )
      AND (
        placement_url IS NULL
        OR TRIM(IFNULL(placement_url, '')) = ''
        OR LOWER(TRIM(placement_url)) IN (${local.report_total_labels})
      )
      AND (
        video_id IS NULL
        OR TRIM(IFNULL(video_id, '')) = ''
        OR LOWER(TRIM(video_id)) IN (${local.report_total_labels})
      )
    )
  EOT

  channel_report_not_footer = <<-EOT
    NOT (
      (
        currency IS NULL
        OR TRIM(IFNULL(currency, '')) = ''
        OR LOWER(TRIM(currency)) IN (${local.report_total_labels})
      )
      AND (
        channel_url IS NULL
        OR TRIM(IFNULL(channel_url, '')) = ''
        OR LOWER(TRIM(channel_url)) IN (${local.report_total_labels})
      )
      AND (
        channel_id IS NULL
        OR TRIM(IFNULL(channel_id, '')) = ''
        OR LOWER(TRIM(channel_id)) IN (${local.report_total_labels})
      )
    )
  EOT

  # Ids or titles. A title match is case-insensitive. Empty means no manual holds.
  channel_allowlist_tokens = [
    for item in var.channel_allowlist : trimspace(item)
    if trimspace(item) != ""
  ]
  manual_allowlist_sql = (
    length(local.channel_allowlist_tokens) == 0
    ? "SELECT token FROM UNNEST(CAST([] AS ARRAY<STRING>)) AS token"
    : format(
      "SELECT token FROM UNNEST([%s]) AS token",
      join(", ", [
        for item in local.channel_allowlist_tokens : "'${replace(item, "'", "''")}'"
      ])
    )
  )
}

resource "google_bigquery_table" "report_video_aggregated" {
  project             = var.project_id
  dataset_id          = google_bigquery_dataset.dv360.dataset_id
  table_id            = "DV360ReportVideoAggregated"
  deletion_protection = false
  depends_on          = [google_bigquery_table.report_video]
  view {
    use_legacy_sql = false
    query          = <<-EOT
      WITH latest AS (
        SELECT
          advertiser_id,
          currency,
          video_id,
          placement_url,
          impressions,
          clicks,
          revenue,
          views,
          unattributed,
          datetime_updated
        FROM `${local.dv360_dataset}.dv360_report_video`
        WHERE ${local.video_report_not_footer}
        QUALIFY ROW_NUMBER() OVER (
          PARTITION BY advertiser_id, currency, placement_url
          ORDER BY datetime_updated DESC
        ) = 1
      ),
      timeline AS (
        SELECT
          advertiser_id,
          currency,
          placement_url,
          MIN(datetime_updated) AS first_seen,
          MAX(datetime_updated) AS last_seen
        FROM `${local.dv360_dataset}.dv360_report_video`
        WHERE ${local.video_report_not_footer}
        GROUP BY 1, 2, 3
      )
      SELECT
        l.advertiser_id,
        l.advertiser_id AS customer_id,
        l.currency,
        l.video_id,
        l.placement_url,
        l.impressions,
        l.clicks,
        l.revenue,
        l.views,
        l.views AS video_views,
        l.unattributed,
        t.first_seen,
        t.last_seen
      FROM latest AS l
      JOIN timeline AS t
        ON l.advertiser_id = t.advertiser_id
        AND l.currency = t.currency
        AND l.placement_url = t.placement_url
    EOT
  }
}

resource "google_bigquery_table" "report_channel_aggregated" {
  project             = var.project_id
  dataset_id          = google_bigquery_dataset.dv360.dataset_id
  table_id            = "DV360ReportChannelAggregated"
  deletion_protection = false
  depends_on          = [google_bigquery_table.report_channel]
  view {
    use_legacy_sql = false
    query          = <<-EOT
      WITH latest AS (
        SELECT
          advertiser_id,
          currency,
          channel_id,
          channel_url,
          channel_name,
          impressions,
          clicks,
          revenue,
          views,
          unattributed,
          datetime_updated
        FROM `${local.dv360_dataset}.dv360_report_channel`
        WHERE ${local.channel_report_not_footer}
        QUALIFY ROW_NUMBER() OVER (
          PARTITION BY advertiser_id, currency, channel_url
          ORDER BY datetime_updated DESC
        ) = 1
      ),
      timeline AS (
        SELECT
          advertiser_id,
          currency,
          channel_url,
          MIN(datetime_updated) AS first_seen,
          MAX(datetime_updated) AS last_seen
        FROM `${local.dv360_dataset}.dv360_report_channel`
        WHERE ${local.channel_report_not_footer}
        GROUP BY 1, 2, 3
      )
      SELECT
        l.advertiser_id,
        l.advertiser_id AS customer_id,
        l.currency,
        l.channel_id,
        l.channel_url,
        l.channel_name,
        l.impressions,
        l.clicks,
        l.revenue,
        l.views,
        l.views AS video_views,
        l.unattributed,
        t.first_seen,
        t.last_seen
      FROM latest AS l
      JOIN timeline AS t
        ON l.advertiser_id = t.advertiser_id
        AND l.currency = t.currency
        AND l.channel_url = t.channel_url
    EOT
  }
}

resource "google_bigquery_table" "dv360_and_youtube" {
  project             = var.project_id
  dataset_id          = google_bigquery_dataset.dv360.dataset_id
  table_id            = "DV360AndYouTube"
  deletion_protection = false
  depends_on = [
    google_bigquery_table.report_video_aggregated,
    google_bigquery_table.youtube_video,
    google_bigquery_table.exclusions,
  ]
  view {
    use_legacy_sql = false
    query          = <<-EOT
      SELECT
        Ads.first_seen,
        Ads.last_seen,
        Ads.customer_id,
        Ads.advertiser_id,
        Ads.currency,
        Ads.video_id,
        CASE
          WHEN Ads.placement_url IS NULL OR Ads.placement_url = '' THEN NULL
          WHEN STARTS_WITH(Ads.placement_url, 'http') THEN Ads.placement_url
          ELSE CONCAT('https://', Ads.placement_url)
        END AS video_url,
        IF(
          Video.channelId IS NULL OR Video.channelId = '',
          NULL,
          CONCAT('https://www.youtube.com/channel/', Video.channelId)
        ) AS channel_url,
        Video.title AS title,
        Video.description AS description,
        Ads.impressions,
        Ads.revenue,
        Ads.video_views,
        Ads.clicks,
        Video.publishedAt,
        Video.channelId,
        Video.categoryId,
        Video.tags,
        Video.defaultLanguage,
        Video.duration,
        Video.definition,
        Video.licensedContent,
        Video.ytContentRating,
        Video.viewCount,
        Video.likeCount,
        Video.commentCount,
        Ads.unattributed,
        excl.entity_id IS NOT NULL AS already_excluded
      FROM `${local.dv360_dataset}.DV360ReportVideoAggregated` AS Ads
      LEFT JOIN `${local.dv360_dataset}.youtube_video` AS Video
        ON Ads.video_id = Video.video_id
        AND Ads.video_id IS NOT NULL
        AND Ads.video_id != ''
      LEFT JOIN (
        SELECT DISTINCT advertiser_id, entity_id
        FROM `${local.dv360_dataset}.dv360_exclusions`
        WHERE exclusion_type = 'YOUTUBE_VIDEO'
          AND IFNULL(negative, TRUE)
      ) AS excl
        ON excl.advertiser_id = Ads.advertiser_id
        AND excl.entity_id = Ads.video_id
        AND Ads.video_id IS NOT NULL
        AND Ads.video_id != ''
    EOT
  }
}

resource "google_bigquery_table" "dv360_and_channels" {
  project             = var.project_id
  dataset_id          = google_bigquery_dataset.dv360.dataset_id
  table_id            = "DV360AndChannels"
  deletion_protection = false
  depends_on = [
    google_bigquery_table.report_channel_aggregated,
    google_bigquery_table.youtube_channel,
    google_bigquery_table.exclusions,
  ]
  view {
    use_legacy_sql = false
    query          = <<-EOT
      SELECT
        Ads.first_seen,
        Ads.last_seen,
        Ads.customer_id,
        Ads.advertiser_id,
        Ads.currency,
        Ads.channel_id,
        CASE
          WHEN Ads.channel_url IS NULL OR Ads.channel_url = '' THEN NULL
          WHEN STARTS_WITH(Ads.channel_url, 'http') THEN Ads.channel_url
          ELSE CONCAT('https://', Ads.channel_url)
        END AS channel_url,
        COALESCE(NULLIF(Channel.title, ''), Ads.channel_name) AS title,
        COALESCE(NULLIF(Channel.title, ''), Ads.channel_name) AS channel_name,
        Channel.description AS description,
        Ads.impressions,
        Ads.clicks,
        Ads.video_views,
        Ads.revenue,
        Channel.country,
        Channel.clean_topics AS channel_topics,
        Channel.video_count AS channel_video_count,
        Channel.subscriber_count AS channel_subscribers,
        Ads.unattributed,
        excl.entity_id IS NOT NULL AS already_excluded
      FROM `${local.dv360_dataset}.DV360ReportChannelAggregated` AS Ads
      LEFT JOIN `${local.dv360_dataset}.youtube_channel` AS Channel
        ON Ads.channel_id = Channel.channel_id
        AND Ads.channel_id IS NOT NULL
        AND Ads.channel_id != ''
      LEFT JOIN (
        SELECT DISTINCT advertiser_id, entity_id
        FROM `${local.dv360_dataset}.dv360_exclusions`
        WHERE exclusion_type = 'YOUTUBE_CHANNEL'
          AND IFNULL(negative, TRUE)
      ) AS excl
        ON excl.advertiser_id = Ads.advertiser_id
        AND excl.entity_id = Ads.channel_id
        AND Ads.channel_id IS NOT NULL
        AND Ads.channel_id != ''
    EOT
  }
}
