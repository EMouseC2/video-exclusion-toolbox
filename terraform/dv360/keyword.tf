# Candidate exclusion lists. The keyword matcher writes detection rows. The
# views turn an enabled "exclude" policy into VideosToExclude and
# ChannelsToExclude. Nothing here calls the DV360 write APIs.

locals {
  keyword_matcher_sources = {
    for f in fileset("${path.module}/../../src/keyword_matcher/utils", "*.py") :
    "keyword_matcher/utils/${f}" => file("${path.module}/../../src/keyword_matcher/utils/${f}")
  }

  exclusion_keyword_literals = join(", ", [
    for keyword in var.exclusion_keywords : "'${replace(keyword, "'", "''")}'"
  ])

  seed_exclusion_keywords_sql = <<-EOT
    BEGIN
      DELETE FROM `${var.project_id}.${var.bq_dataset}.exclusion_keywords`
      WHERE keyword NOT IN UNNEST([${local.exclusion_keyword_literals}]);
      INSERT INTO `${var.project_id}.${var.bq_dataset}.exclusion_keywords` (keyword)
      SELECT keyword
      FROM UNNEST([${local.exclusion_keyword_literals}]) AS keyword
      WHERE keyword NOT IN (
        SELECT keyword FROM `${var.project_id}.${var.bq_dataset}.exclusion_keywords`
      );
    END
  EOT

  seed_detection_policy_sql = <<-EOT
    MERGE INTO `${var.project_id}.${var.bq_dataset}.detection_policy` T
    USING (
      SELECT
        'first_party_keyword_exclude' AS policy_id,
        CAST(NULL AS STRING) AS entity_type,
        'first_party' AS source,
        'keyword_match' AS detector,
        'advertiser_blocklist.' AS taxonomy_prefix,
        CAST(NULL AS FLOAT64) AS min_score,
        '${var.detection_policy_action}' AS action,
        ${var.detection_policy_priority} AS priority,
        ${var.detection_policy_enabled ? "TRUE" : "FALSE"} AS enabled,
        'Default exclusion policy for first-party keyword matches' AS notes
    ) S
    ON T.policy_id = S.policy_id
    WHEN NOT MATCHED THEN
      INSERT (policy_id, entity_type, source, detector, taxonomy_prefix, min_score, action, priority, enabled, notes)
      VALUES (S.policy_id, S.entity_type, S.source, S.detector, S.taxonomy_prefix, S.min_score, S.action, S.priority, S.enabled, S.notes)
    WHEN MATCHED THEN
      UPDATE SET
        action = S.action,
        priority = S.priority,
        enabled = S.enabled
  EOT
}

resource "google_bigquery_table" "detection" {
  project             = var.project_id
  dataset_id          = google_bigquery_dataset.dv360.dataset_id
  table_id            = "detection"
  deletion_protection = true
  description         = "Keyword detections. Observations only; VideosToExclude and ChannelsToExclude apply detection_policy."
  schema              = file("${path.module}/../../bq_schemas/detection.json")
  clustering          = ["entity_type", "detector", "taxonomy", "entity_id"]
}

resource "google_bigquery_table" "detection_policy" {
  project             = var.project_id
  dataset_id          = google_bigquery_dataset.dv360.dataset_id
  table_id            = "detection_policy"
  deletion_protection = true
  description         = "Which detections become candidate exclusions. Seeded from Terraform; a Sheet is not required."
  schema              = file("${path.module}/../../bq_schemas/detection_policy.json")
}

resource "google_bigquery_job" "seed_detection_policy" {
  project  = var.project_id
  job_id   = "vet_dv360_seed_detection_policy_${substr(md5(local.seed_detection_policy_sql), 0, 8)}"
  location = google_bigquery_dataset.dv360.location

  query {
    query              = local.seed_detection_policy_sql
    use_legacy_sql     = false
    create_disposition = ""
    write_disposition  = ""
  }

  depends_on = [google_bigquery_table.detection_policy]
}

resource "google_bigquery_table" "exclusion_keywords" {
  count               = var.exclusion_keywords_sheet_id == "" ? 1 : 0
  project             = var.project_id
  dataset_id          = google_bigquery_dataset.dv360.dataset_id
  table_id            = "exclusion_keywords"
  deletion_protection = true
  description         = "Keywords from var.exclusion_keywords. Not a Sheet."
  schema              = file("${path.module}/../../bq_schemas/exclusion_keywords.json")
}

resource "google_bigquery_job" "seed_exclusion_keywords" {
  count    = var.exclusion_keywords_sheet_id == "" ? 1 : 0
  project  = var.project_id
  job_id   = "vet_dv360_seed_keywords_${substr(md5(local.seed_exclusion_keywords_sql), 0, 8)}"
  location = google_bigquery_dataset.dv360.location

  query {
    query              = local.seed_exclusion_keywords_sql
    use_legacy_sql     = false
    create_disposition = ""
    write_disposition  = ""
  }

  depends_on = [google_bigquery_table.exclusion_keywords]
}

resource "google_project_service" "drive_for_keyword_sheet" {
  count              = var.exclusion_keywords_sheet_id == "" ? 0 : 1
  project            = var.project_id
  service            = "drive.googleapis.com"
  disable_on_destroy = false
}

resource "google_bigquery_table" "exclusion_keywords_sheet" {
  count               = var.exclusion_keywords_sheet_id == "" ? 0 : 1
  project             = var.project_id
  dataset_id          = google_bigquery_dataset.dv360.dataset_id
  table_id            = "exclusion_keywords"
  deletion_protection = true
  description         = "Optional Sheet-backed keyword list. Leave exclusion_keywords_sheet_id empty to use the Terraform list."

  external_data_configuration {
    autodetect    = false
    source_format = "GOOGLE_SHEETS"
    source_uris = [
      "https://docs.google.com/spreadsheets/d/${var.exclusion_keywords_sheet_id}"
    ]
    schema = file("${path.module}/../../bq_schemas/exclusion_keywords.json")
    google_sheets_options {
      range             = var.exclusion_keywords_sheet_range
      skip_leading_rows = "1"
    }
  }

  depends_on = [google_project_service.drive_for_keyword_sheet]
}

resource "google_bigquery_table" "videos_to_exclude" {
  project             = var.project_id
  dataset_id          = google_bigquery_dataset.dv360.dataset_id
  table_id            = "VideosToExclude"
  deletion_protection = false
  description         = "Candidate video exclusions. Read-only: this view is not applied to DV360."
  depends_on = [
    google_bigquery_table.detection,
    google_bigquery_table.detection_policy,
    google_bigquery_table.youtube_video,
  ]
  view {
    use_legacy_sql = false
    query          = <<-EOT
      WITH policies AS (
        SELECT * FROM `${local.dv360_dataset}.detection_policy`
        WHERE enabled
      ),
      classified AS (
        SELECT
          d.entity_id AS entity_id,
          d.modality AS modality,
          d.label AS label,
          ARRAY_AGG(p.action ORDER BY p.priority DESC LIMIT 1)[OFFSET(0)] AS action
        FROM `${local.dv360_dataset}.detection` AS d
        JOIN policies AS p
          ON (p.entity_type IS NULL OR p.entity_type = d.entity_type)
          AND (p.source IS NULL OR p.source = d.source)
          AND (p.detector IS NULL OR p.detector = d.detector)
          AND (p.taxonomy_prefix IS NULL OR STARTS_WITH(d.taxonomy, p.taxonomy_prefix))
          AND (p.min_score IS NULL OR d.score >= p.min_score)
        WHERE d.entity_type = 'video'
          AND d.retracted_at IS NULL
        GROUP BY d.entity_id, d.modality, d.label
      ),
      matched AS (
        SELECT
          entity_id,
          STRING_AGG(DISTINCT IF(modality = 'title', label, NULL), ', ') AS title_match,
          STRING_AGG(DISTINCT IF(modality = 'description', label, NULL), ', ') AS description_match,
          STRING_AGG(DISTINCT IF(modality = 'tags', label, NULL), ', ') AS tags_match
        FROM classified
        WHERE action = 'exclude'
        GROUP BY entity_id
      ),
      videos AS (
        SELECT
          video_id,
          title,
          description,
          ARRAY_TO_STRING(tags, ', ') AS tags,
          availability_status
        FROM `${local.dv360_dataset}.youtube_video`
        QUALIFY ROW_NUMBER() OVER (
            PARTITION BY video_id ORDER BY datetime_updated DESC) = 1
      )
      SELECT
        m.entity_id AS video_id,
        CONCAT('https://www.youtube.com/watch?v=', m.entity_id) AS video_url,
        v.title AS title,
        v.description AS description,
        v.tags AS tags,
        CONCAT(
          'Found: ',
          ARRAY_TO_STRING([
            CONCAT('[', m.title_match, '] in title'),
            CONCAT('[', m.description_match, '] in description'),
            CONCAT('[', m.tags_match, '] in tags')],
          ', ')
        ) AS reason
      FROM matched AS m
      LEFT JOIN videos AS v ON v.video_id = m.entity_id
      WHERE m.entity_id IS NOT NULL
        AND TRIM(m.entity_id) != ''
        AND v.video_id IS NOT NULL
        AND (v.availability_status IS NULL OR v.availability_status != 'DELETED')
    EOT
  }
}

resource "google_bigquery_table" "channel_candidate_base" {
  project             = var.project_id
  dataset_id          = google_bigquery_dataset.dv360.dataset_id
  table_id            = "ChannelCandidateBase"
  deletion_protection = false
  description         = "One row per channel with keyword, kids, content class, and shorts flags. Not the sheet."
  depends_on = [
    google_bigquery_table.detection,
    google_bigquery_table.detection_policy,
    google_bigquery_table.youtube_channel,
    google_bigquery_table.channel_content_class,
    google_bigquery_table.channel_video_type,
    google_bigquery_table.report_channel_aggregated,
    google_bigquery_table.exclusions,
  ]
  view {
    use_legacy_sql = false
    query          = <<-EOT
      WITH policies AS (
        SELECT * FROM `${local.dv360_dataset}.detection_policy`
        WHERE enabled
      ),
      classified AS (
        SELECT
          d.entity_id AS entity_id,
          d.modality AS modality,
          d.label AS label,
          ARRAY_AGG(p.action ORDER BY p.priority DESC LIMIT 1)[OFFSET(0)] AS action
        FROM `${local.dv360_dataset}.detection` AS d
        JOIN policies AS p
          ON (p.entity_type IS NULL OR p.entity_type = d.entity_type)
          AND (p.source IS NULL OR p.source = d.source)
          AND (p.detector IS NULL OR p.detector = d.detector)
          AND (p.taxonomy_prefix IS NULL OR STARTS_WITH(d.taxonomy, p.taxonomy_prefix))
          AND (p.min_score IS NULL OR d.score >= p.min_score)
        WHERE d.entity_type = 'channel'
          AND d.retracted_at IS NULL
        GROUP BY d.entity_id, d.modality, d.label
      ),
      matched AS (
        SELECT
          entity_id,
          STRING_AGG(DISTINCT label, ', ' ORDER BY label) AS matched_keywords,
          STRING_AGG(DISTINCT modality, ', ' ORDER BY modality) AS match_location
        FROM classified
        WHERE action = 'exclude'
        GROUP BY entity_id
      ),
      channels AS (
        SELECT
          channel_id,
          title,
          description,
          country,
          default_language,
          country_source,
          IFNULL(made_for_kids, FALSE) AS made_for_kids
        FROM `${local.dv360_dataset}.youtube_channel`
        QUALIFY ROW_NUMBER() OVER (
          PARTITION BY channel_id ORDER BY datetime_updated DESC
        ) = 1
      ),
      impressions AS (
        SELECT channel_id, SUM(impressions) AS impressions_7d
        FROM `${local.dv360_dataset}.DV360ReportChannelAggregated`
        WHERE channel_id IS NOT NULL AND TRIM(channel_id) != ''
        GROUP BY channel_id
      ),
      totals AS (
        SELECT SUM(impressions_7d) AS total_impressions FROM impressions
      ),
      content AS (
        SELECT channel_id, content_class, is_turkish, south_asia
        FROM `${local.dv360_dataset}.channel_content_class`
        QUALIFY ROW_NUMBER() OVER (
          PARTITION BY channel_id ORDER BY classified_at DESC
        ) = 1
      ),
      video_type AS (
        SELECT channel_id, channel_video_type, shorts_ratio, fallback_share
        FROM `${local.dv360_dataset}.channel_video_type`
        QUALIFY ROW_NUMBER() OVER (
          PARTITION BY channel_id ORDER BY datetime_updated DESC
        ) = 1
      ),
      manual AS (
        ${local.manual_allowlist_sql}
      ),
      excluded AS (
        SELECT DISTINCT entity_id
        FROM `${local.dv360_dataset}.dv360_exclusions`
        WHERE exclusion_type = 'YOUTUBE_CHANNEL'
          AND IFNULL(negative, TRUE)
      ),
      base AS (
        SELECT
          c.channel_id,
          c.title,
          CONCAT('https://www.youtube.com/channel/', c.channel_id) AS url,
          m.matched_keywords,
          m.match_location,
          IFNULL(i.impressions_7d, 0) AS impressions_7d,
          SAFE_DIVIDE(
            IFNULL(i.impressions_7d, 0), NULLIF(t.total_impressions, 0)
          ) AS impression_share,
          v.channel_video_type,
          v.shorts_ratio,
          v.fallback_share,
          c.country,
          c.default_language,
          c.made_for_kids,
          k.content_class,
          (
            UPPER(TRIM(IFNULL(c.country, ''))) = 'TR'
            OR IFNULL(k.is_turkish, FALSE)
          ) AS is_turkish,
          CASE
            WHEN UPPER(TRIM(IFNULL(c.country, ''))) IN (
              'IN', 'PK', 'BD', 'NP', 'LK', 'BT', 'MV', 'AF'
            ) THEN 'snippet'
            WHEN SPLIT(LOWER(TRIM(IFNULL(c.default_language, ''))), '-')[OFFSET(0)] IN (
              'hi', 'bn', 'ur', 'ta', 'te', 'ml', 'kn', 'mr', 'gu', 'pa', 'ne', 'si', 'ps'
            )
            OR REGEXP_CONTAINS(
              CONCAT(IFNULL(c.title, ''), IFNULL(c.description, '')),
              '[\\x{0900}-\\x{097F}\\x{0980}-\\x{09FF}\\x{0A00}-\\x{0A7F}\\x{0A80}-\\x{0AFF}\\x{0B00}-\\x{0B7F}\\x{0B80}-\\x{0BFF}\\x{0C00}-\\x{0C7F}\\x{0C80}-\\x{0CFF}\\x{0D00}-\\x{0D7F}\\x{0D80}-\\x{0DFF}\\x{0780}-\\x{07BF}]'
            ) THEN 'language'
            WHEN IFNULL(k.south_asia, FALSE) THEN 'gemini'
            ELSE NULL
          END AS south_asia_source,
          e.entity_id IS NOT NULL AS already_excluded,
          m.entity_id IS NOT NULL AS keyword_match,
          (
            UPPER(TRIM(IFNULL(c.country, ''))) = 'TR'
            OR IFNULL(k.is_turkish, FALSE)
          )
          AND IFNULL(k.content_class, '') IN (
            'turkish_tv_series', 'tv', 'documentary', 'morning_show'
          ) AS content_allowlisted,
          EXISTS (
            SELECT 1
            FROM manual AS a
            WHERE a.token IS NOT NULL
              AND (
                a.token = c.channel_id
                OR LOWER(a.token) = LOWER(IFNULL(c.title, ''))
              )
          ) AS manually_allowlisted,
          IFNULL(v.channel_video_type, '') = 'Short' AS is_short
        FROM channels AS c
        LEFT JOIN matched AS m ON m.entity_id = c.channel_id
        LEFT JOIN impressions AS i ON i.channel_id = c.channel_id
        CROSS JOIN totals AS t
        LEFT JOIN content AS k ON k.channel_id = c.channel_id
        LEFT JOIN video_type AS v ON v.channel_id = c.channel_id
        LEFT JOIN excluded AS e ON e.entity_id = c.channel_id
        WHERE c.channel_id IS NOT NULL AND TRIM(c.channel_id) != ''
      )
      SELECT * FROM base
    EOT
  }
}

resource "google_bigquery_table" "channels_to_exclude" {
  project             = var.project_id
  dataset_id          = google_bigquery_dataset.dv360.dataset_id
  table_id            = "ChannelsToExclude"
  deletion_protection = false
  description         = "Sheet candidates. exclude_reason is mustehcen, cocuk, kumar, ulke, or keyword."
  depends_on          = [google_bigquery_table.channel_candidate_base]
  view {
    use_legacy_sql = false
    query          = <<-EOT
      SELECT
        channel_id,
        title,
        url,
        matched_keywords,
        match_location,
        impressions_7d,
        impression_share,
        channel_video_type,
        shorts_ratio,
        fallback_share,
        made_for_kids,
        content_class,
        is_turkish,
        south_asia_source AS country_source,
        CASE
          WHEN content_class = 'mustehcen' THEN 'mustehcen'
          WHEN made_for_kids OR content_class = 'kids' THEN 'cocuk'
          WHEN content_class = 'kumar' THEN 'kumar'
          WHEN south_asia_source IS NOT NULL THEN 'ulke'
          ELSE 'keyword'
        END AS exclude_reason,
        already_excluded
      FROM `${local.dv360_dataset}.ChannelCandidateBase`
      WHERE content_class = 'mustehcen'
        OR made_for_kids
        OR content_class = 'kids'
        OR content_class = 'kumar'
        OR south_asia_source IS NOT NULL
        OR (
          keyword_match
          AND NOT content_allowlisted
          AND NOT manually_allowlisted
          AND NOT is_short
        )
    EOT
  }
}

resource "google_bigquery_table" "channels_allowlisted" {
  project             = var.project_id
  dataset_id          = google_bigquery_dataset.dv360.dataset_id
  table_id            = "ChannelsAllowlisted"
  deletion_protection = false
  description         = "Keyword matches held off the sheet. made_for_kids rows are not here."
  depends_on          = [google_bigquery_table.channel_candidate_base]
  view {
    use_legacy_sql = false
    query          = <<-EOT
      SELECT
        channel_id,
        title,
        url,
        matched_keywords,
        match_location,
        content_class,
        channel_video_type,
        shorts_ratio,
        fallback_share,
        impressions_7d,
        CASE
          WHEN content_allowlisted THEN content_class
          WHEN manually_allowlisted THEN 'manual_allowlist'
          ELSE 'shorts'
        END AS hold_reason
      FROM `${local.dv360_dataset}.ChannelCandidateBase`
      WHERE keyword_match
        AND content_class IS DISTINCT FROM 'mustehcen'
        AND NOT made_for_kids
        AND content_class IS DISTINCT FROM 'kids'
        AND content_class IS DISTINCT FROM 'kumar'
        AND south_asia_source IS NULL
        AND (content_allowlisted OR manually_allowlisted OR is_short)
    EOT
  }
}

data "archive_file" "keyword_matcher" {
  type        = "zip"
  output_path = "${path.module}/.temp/dv360_keyword_matcher.zip"
  source {
    content  = file("${path.module}/../../src/keyword_matcher/main.py")
    filename = "main.py"
  }
  source {
    content  = "${local.common_requirements}\n${file("${path.module}/../../src/keyword_matcher/requirements.txt")}\n"
    filename = "requirements.txt"
  }
  source {
    content  = file("${path.module}/../../src/keyword_matcher/__init__.py")
    filename = "keyword_matcher/__init__.py"
  }
  dynamic "source" {
    for_each = local.keyword_matcher_sources
    content {
      filename = source.key
      content  = source.value
    }
  }
  dynamic "source" {
    for_each = local.vet_common_sources
    content {
      filename = source.key
      content  = source.value
    }
  }
}

resource "google_storage_bucket_object" "keyword_matcher" {
  name   = "dv360-keyword-matcher-${data.archive_file.keyword_matcher.output_md5}.zip"
  bucket = google_storage_bucket.source.name
  source = data.archive_file.keyword_matcher.output_path
}

resource "google_cloudfunctions2_function" "keyword_matcher" {
  location    = var.region
  name        = "vet-dv360-keyword-matcher"
  description = "Match exclusion keywords against DV360 YouTube metadata. Does not write exclusions."

  service_config {
    max_instance_count               = 1
    min_instance_count               = 0
    available_memory                 = "512Mi"
    timeout_seconds                  = 300
    available_cpu                    = "1"
    max_instance_request_concurrency = 1
    environment_variables = merge(
      {
        GOOGLE_CLOUD_PROJECT            = var.project_id
        VET_BIGQUERY_DATASET            = google_bigquery_dataset.dv360.dataset_id
        VET_VIDEO_CORPUS_TABLE          = google_bigquery_table.youtube_video.table_id
        VET_CHANNEL_CORPUS_TABLE        = google_bigquery_table.youtube_channel.table_id
        VET_KEYWORD_TABLE               = "exclusion_keywords"
        VET_DETECTION_TABLE             = google_bigquery_table.detection.table_id
        VET_MIN_RETENTION_RATIO         = tostring(var.keyword_min_retention_ratio)
        VET_MIN_KEYWORD_RETENTION_RATIO = tostring(var.keyword_min_keyword_retention_ratio)
        VET_KEYWORD_ENTITY_TYPES        = join(",", var.keyword_entity_types)
      },
      var.exclusion_keywords_sheet_id == "" ? {
        VET_EXCLUSION_KEYWORDS = jsonencode(var.exclusion_keywords)
      } : {}
    )
    ingress_settings               = "ALLOW_INTERNAL_ONLY"
    service_account_email          = google_service_account.dv360.email
    all_traffic_on_latest_revision = true
  }

  build_config {
    runtime     = "python312"
    entry_point = "main"
    source {
      storage_source {
        bucket = google_storage_bucket.source.name
        object = google_storage_bucket_object.keyword_matcher.name
      }
    }
  }

  depends_on = [
    time_sleep.after_iam,
    google_storage_bucket_object.keyword_matcher,
    google_bigquery_table.detection,
    google_bigquery_table.detection_policy,
    google_bigquery_table.exclusion_keywords,
    google_bigquery_table.exclusion_keywords_sheet,
    google_bigquery_table.youtube_video,
    google_bigquery_table.youtube_channel,
  ]
}

resource "google_pubsub_topic" "keyword_match_dead_letter" {
  name                       = "vet-dv360-keyword-match-dead-letter"
  message_retention_duration = "604800s"
  depends_on                 = [google_project_service.dv360]
}

# Pub/Sub moves a message here itself, so its service agent needs to publish
# to the dead-letter topic and subscribe to the source subscription.
resource "google_pubsub_topic_iam_member" "keyword_dead_letter_publisher" {
  project = var.project_id
  topic   = google_pubsub_topic.keyword_match_dead_letter.name
  role    = "roles/pubsub.publisher"
  member  = "serviceAccount:service-${data.google_project.current.number}@gcp-sa-pubsub.iam.gserviceaccount.com"
}

resource "google_pubsub_subscription" "keyword_match" {
  name                 = "vet-dv360-keyword-match-push"
  topic                = google_pubsub_topic.keyword_match.id
  ack_deadline_seconds = 300

  dead_letter_policy {
    dead_letter_topic     = google_pubsub_topic.keyword_match_dead_letter.id
    max_delivery_attempts = 5
  }

  push_config {
    push_endpoint = google_cloudfunctions2_function.keyword_matcher.service_config[0].uri
    oidc_token {
      service_account_email = google_service_account.dv360.email
      audience              = "${google_cloudfunctions2_function.keyword_matcher.service_config[0].uri}/"
    }
  }

  retry_policy {
    minimum_backoff = "30s"
    maximum_backoff = "600s"
  }

  depends_on = [
    google_cloud_run_service_iam_member.invoker,
    google_service_account_iam_member.pubsub_token_creator,
    google_pubsub_topic_iam_member.keyword_dead_letter_publisher,
  ]
}

resource "google_pubsub_subscription_iam_member" "keyword_dead_letter_subscriber" {
  project      = var.project_id
  subscription = google_pubsub_subscription.keyword_match.name
  role         = "roles/pubsub.subscriber"
  member       = "serviceAccount:service-${data.google_project.current.number}@gcp-sa-pubsub.iam.gserviceaccount.com"
}
