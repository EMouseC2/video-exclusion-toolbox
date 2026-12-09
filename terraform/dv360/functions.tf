locals {
  vet_common_sources = {
    for f in fileset("${path.module}/../../src/vet_common", "*.py") :
    "vet_common/${f}" => file("${path.module}/../../src/vet_common/${f}")
  }
  dv360_common_sources = {
    for f in fileset("${path.module}/../../src/dv360_common", "*.py") :
    "dv360_common/${f}" => file("${path.module}/../../src/dv360_common/${f}")
  }
  common_requirements = file("${path.module}/../../src/common_requirements.txt")
}

data "archive_file" "dispatcher" {
  type        = "zip"
  output_path = "${path.module}/.temp/dv360_advertiser_dispatcher.zip"
  source {
    content  = file("${path.module}/../../src/dv360_advertiser_dispatcher/main.py")
    filename = "main.py"
  }
  source {
    content  = local.common_requirements
    filename = "requirements.txt"
  }
  dynamic "source" {
    for_each = local.vet_common_sources
    content {
      filename = source.key
      content  = source.value
    }
  }
}

data "archive_file" "report_fetcher" {
  type        = "zip"
  output_path = "${path.module}/.temp/dv360_youtube_report_fetcher.zip"
  source {
    content  = file("${path.module}/../../src/dv360_youtube_report_fetcher/main.py")
    filename = "main.py"
  }
  source {
    content  = "${local.common_requirements}\n${file("${path.module}/../../src/dv360_youtube_report_fetcher/requirements.txt")}\n"
    filename = "requirements.txt"
  }
  dynamic "source" {
    for_each = local.vet_common_sources
    content {
      filename = source.key
      content  = source.value
    }
  }
  dynamic "source" {
    for_each = local.dv360_common_sources
    content {
      filename = source.key
      content  = source.value
    }
  }
}

data "archive_file" "exclusions_fetcher" {
  type        = "zip"
  output_path = "${path.module}/.temp/dv360_exclusions_fetcher.zip"
  source {
    content  = file("${path.module}/../../src/dv360_exclusions_fetcher/main.py")
    filename = "main.py"
  }
  source {
    content  = "${local.common_requirements}\n${file("${path.module}/../../src/dv360_exclusions_fetcher/requirements.txt")}\n"
    filename = "requirements.txt"
  }
  dynamic "source" {
    for_each = local.vet_common_sources
    content {
      filename = source.key
      content  = source.value
    }
  }
  dynamic "source" {
    for_each = local.dv360_common_sources
    content {
      filename = source.key
      content  = source.value
    }
  }
}

data "archive_file" "yt_channel_fetcher" {
  type        = "zip"
  output_path = "${path.module}/.temp/dv360_yt_channel_fetcher.zip"
  source {
    content  = file("${path.module}/../../src/yt_channel_fetcher/main.py")
    filename = "main.py"
  }
  source {
    content  = "${local.common_requirements}\n${file("${path.module}/../../src/yt_channel_fetcher/requirements.txt")}\ngoogle-cloud-secret-manager==2.24.0\n"
    filename = "requirements.txt"
  }
  dynamic "source" {
    for_each = local.vet_common_sources
    content {
      filename = source.key
      content  = source.value
    }
  }
}

data "archive_file" "yt_video_fetcher" {
  type        = "zip"
  output_path = "${path.module}/.temp/dv360_yt_video_fetcher.zip"
  source {
    content  = file("${path.module}/../../src/yt_video_fetcher/main.py")
    filename = "main.py"
  }
  source {
    content  = "${local.common_requirements}\n${file("${path.module}/../../src/yt_video_fetcher/requirements.txt")}\ngoogle-cloud-secret-manager==2.24.0\n"
    filename = "requirements.txt"
  }
  dynamic "source" {
    for_each = local.vet_common_sources
    content {
      filename = source.key
      content  = source.value
    }
  }
}

resource "google_storage_bucket_object" "dispatcher" {
  name   = "dv360-advertiser-dispatcher-${data.archive_file.dispatcher.output_md5}.zip"
  bucket = google_storage_bucket.source.name
  source = data.archive_file.dispatcher.output_path
}

resource "google_storage_bucket_object" "report_fetcher" {
  name   = "dv360-youtube-report-fetcher-${data.archive_file.report_fetcher.output_md5}.zip"
  bucket = google_storage_bucket.source.name
  source = data.archive_file.report_fetcher.output_path
}

resource "google_storage_bucket_object" "exclusions_fetcher" {
  name   = "dv360-exclusions-fetcher-${data.archive_file.exclusions_fetcher.output_md5}.zip"
  bucket = google_storage_bucket.source.name
  source = data.archive_file.exclusions_fetcher.output_path
}

resource "google_storage_bucket_object" "yt_channel_fetcher" {
  name   = "dv360-yt-channel-fetcher-${data.archive_file.yt_channel_fetcher.output_md5}.zip"
  bucket = google_storage_bucket.source.name
  source = data.archive_file.yt_channel_fetcher.output_path
}

resource "google_storage_bucket_object" "yt_video_fetcher" {
  name   = "dv360-yt-video-fetcher-${data.archive_file.yt_video_fetcher.output_md5}.zip"
  bucket = google_storage_bucket.source.name
  source = data.archive_file.yt_video_fetcher.output_path
}

resource "google_cloudfunctions2_function" "dispatcher" {
  location    = var.region
  name        = "vet-dv360-advertiser-dispatcher"
  description = "Read dv360_advertisers from the config sheet (or env) and publish one message per advertiser."

  service_config {
    max_instance_count               = 2
    min_instance_count               = 0
    available_memory                 = "512Mi"
    timeout_seconds                  = 120
    available_cpu                    = "1"
    max_instance_request_concurrency = 1
    environment_variables = {
      GOOGLE_CLOUD_PROJECT       = var.project_id
      VET_DV360_ADVERTISER_TOPIC = google_pubsub_topic.advertiser.name
      DV360_LOOKBACK_DAYS        = tostring(var.dv360_lookback_days)
      DV360_CHANNEL_QUERY_ID     = var.dv360_channel_query_id
      DV360_VIDEO_QUERY_ID       = var.dv360_video_query_id
      DV360_ADVERTISER_IDS       = var.dv360_advertiser_ids
      DV360_CONFIG_SHEET_ID      = var.config_sheet_id
      DV360_ADVERTISERS_RANGE    = "dv360_advertisers"
    }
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
        object = google_storage_bucket_object.dispatcher.name
      }
    }
  }

  depends_on = [
    time_sleep.after_iam,
    google_storage_bucket_object.dispatcher,
  ]
}

resource "google_cloudfunctions2_function" "report_fetcher" {
  location    = var.region
  name        = "vet-dv360-youtube-report-fetcher"
  description = "Read-only Bid Manager YouTube channel and placement reports into BigQuery."

  service_config {
    max_instance_count               = 5
    min_instance_count               = 0
    available_memory                 = "1Gi"
    timeout_seconds                  = 540
    available_cpu                    = "1"
    max_instance_request_concurrency = 1
    environment_variables = merge(
      {
        GOOGLE_CLOUD_PROJECT                  = var.project_id
        VID_EXCL_BIGQUERY_DATASET             = google_bigquery_dataset.dv360.dataset_id
        DV360_SA_KEY_SECRET                   = google_secret_manager_secret.dv360_sa_key.secret_id
        DV360_CHANNEL_QUERY_ID                = var.dv360_channel_query_id
        DV360_VIDEO_QUERY_ID                  = var.dv360_video_query_id
        DV360_CREATE_QUERIES                  = var.dv360_create_queries ? "true" : "false"
        DV360_RUN_QUERY                       = var.dv360_run_query ? "true" : "false"
        DV360_LOOKBACK_DAYS                   = tostring(var.dv360_lookback_days)
        DV360_REPORT_TIMEZONE                 = var.dv360_report_timezone
        VID_EXCL_YOUTUBE_CHANNEL_PUBSUB_TOPIC = google_pubsub_topic.youtube_channel.name
      },
      var.youtube_video_enabled ? {
        VID_EXCL_YOUTUBE_VIDEO_PUBSUB_TOPIC = google_pubsub_topic.youtube_video.name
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
        object = google_storage_bucket_object.report_fetcher.name
      }
    }
  }

  event_trigger {
    trigger_region        = var.region
    event_type            = "google.cloud.pubsub.topic.v1.messagePublished"
    pubsub_topic          = google_pubsub_topic.advertiser.id
    retry_policy          = "RETRY_POLICY_RETRY"
    service_account_email = google_service_account.dv360.email
  }

  depends_on = [
    time_sleep.after_iam,
    google_storage_bucket_object.report_fetcher,
    google_bigquery_table.report_channel,
    google_bigquery_table.report_video,
  ]
}

resource "google_cloudfunctions2_function" "exclusions_fetcher" {
  location    = var.region
  name        = "vet-dv360-exclusions-fetcher"
  description = "Read-only DV360 YouTube channel and video exclusion list into BigQuery."

  service_config {
    max_instance_count               = 5
    min_instance_count               = 0
    available_memory                 = "512Mi"
    timeout_seconds                  = 300
    available_cpu                    = "1"
    max_instance_request_concurrency = 1
    environment_variables = {
      GOOGLE_CLOUD_PROJECT      = var.project_id
      VID_EXCL_BIGQUERY_DATASET = google_bigquery_dataset.dv360.dataset_id
      DV360_SA_KEY_SECRET       = google_secret_manager_secret.dv360_sa_key.secret_id
    }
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
        object = google_storage_bucket_object.exclusions_fetcher.name
      }
    }
  }

  event_trigger {
    trigger_region        = var.region
    event_type            = "google.cloud.pubsub.topic.v1.messagePublished"
    pubsub_topic          = google_pubsub_topic.advertiser.id
    retry_policy          = "RETRY_POLICY_RETRY"
    service_account_email = google_service_account.dv360.email
  }

  depends_on = [
    time_sleep.after_iam,
    google_storage_bucket_object.exclusions_fetcher,
    google_bigquery_table.exclusions,
  ]
}

resource "google_cloudfunctions2_function" "yt_channel_fetcher" {
  location    = var.region
  name        = "vet-dv360-yt-channel-fetcher"
  description = "YouTube channel metadata for DV360 placements, including status.madeForKids. Gemini is a separate function."

  service_config {
    max_instance_count               = 5
    min_instance_count               = 0
    available_memory                 = "1Gi"
    timeout_seconds                  = 1800
    available_cpu                    = "1"
    max_instance_request_concurrency = 1
    environment_variables = merge(
      {
        GOOGLE_CLOUD_PROJECT              = var.project_id
        VID_EXCL_BIGQUERY_DATASET         = google_bigquery_dataset.dv360.dataset_id
        VET_BIGQUERY_SOURCE_TABLE         = google_bigquery_table.report_channel.table_id
        VET_BIGQUERY_TARGET_TABLE         = google_bigquery_table.youtube_channel.table_id
        VET_SOURCE_ID_COLUMN              = "advertiser_id"
        VET_KEYWORD_MATCH_TOPIC           = google_pubsub_topic.keyword_match.name
        VET_YOUTUBE_MAX_UNITS             = tostring(var.youtube_daily_quota_units)
        VET_LOOKBACK_DAYS                 = tostring(var.dv360_lookback_days)
        VET_YOUTUBE_MIN_DAILY_IMPRESSIONS = tostring(var.youtube_min_daily_impressions)
        VET_EXCLUDE_UNATTRIBUTED          = "true"
        VET_STORE_CHANNEL_STATUS          = "true"
      },
      var.youtube_api_key_secret_id == "" ? {} : {
        YOUTUBE_API_KEY_SECRET = var.youtube_api_key_secret_id
      }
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
        object = google_storage_bucket_object.yt_channel_fetcher.name
      }
    }
  }

  event_trigger {
    trigger_region        = var.region
    event_type            = "google.cloud.pubsub.topic.v1.messagePublished"
    pubsub_topic          = google_pubsub_topic.youtube_channel.id
    retry_policy          = "RETRY_POLICY_RETRY"
    service_account_email = google_service_account.dv360.email
  }

  depends_on = [
    time_sleep.after_iam,
    google_storage_bucket_object.yt_channel_fetcher,
  ]
}

resource "google_cloudfunctions2_function" "yt_video_fetcher" {
  count       = var.youtube_video_enabled ? 1 : 0
  location    = var.region
  name        = "vet-dv360-yt-video-fetcher"
  description = "YouTube video metadata for DV360 placements. No thumbnail or vision pipeline."

  service_config {
    max_instance_count               = 5
    min_instance_count               = 0
    available_memory                 = "1Gi"
    timeout_seconds                  = 1800
    available_cpu                    = "1"
    max_instance_request_concurrency = 1
    environment_variables = merge(
      {
        GOOGLE_CLOUD_PROJECT                    = var.project_id
        VID_EXCL_BIGQUERY_DATASET               = google_bigquery_dataset.dv360.dataset_id
        VET_BIGQUERY_SOURCE_TABLE               = google_bigquery_table.report_video.table_id
        VET_BIGQUERY_TARGET_TABLE               = google_bigquery_table.youtube_video.table_id
        VET_SOURCE_ID_COLUMN                    = "advertiser_id"
        VET_KEYWORD_MATCH_TOPIC                 = google_pubsub_topic.keyword_match.name
        VET_YOUTUBE_MAX_UNITS                   = tostring(var.youtube_daily_quota_units)
        VET_LOOKBACK_DAYS                       = tostring(var.dv360_lookback_days)
        VET_YOUTUBE_VIDEO_MIN_DAILY_IMPRESSIONS = tostring(var.youtube_video_min_daily_impressions)
        VET_EXCLUDE_UNATTRIBUTED                = "true"
      },
      var.youtube_api_key_secret_id == "" ? {} : {
        YOUTUBE_API_KEY_SECRET = var.youtube_api_key_secret_id
      }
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
        object = google_storage_bucket_object.yt_video_fetcher.name
      }
    }
  }

  event_trigger {
    trigger_region        = var.region
    event_type            = "google.cloud.pubsub.topic.v1.messagePublished"
    pubsub_topic          = google_pubsub_topic.youtube_video.id
    retry_policy          = "RETRY_POLICY_RETRY"
    service_account_email = google_service_account.dv360.email
  }

  depends_on = [
    time_sleep.after_iam,
    google_storage_bucket_object.yt_video_fetcher,
  ]
}

resource "google_cloud_run_service_iam_member" "invoker" {
  for_each = merge(
    {
      dispatcher = google_cloudfunctions2_function.dispatcher.name
      report     = google_cloudfunctions2_function.report_fetcher.name
      exclusions = google_cloudfunctions2_function.exclusions_fetcher.name
      channel    = google_cloudfunctions2_function.yt_channel_fetcher.name
      keyword    = google_cloudfunctions2_function.keyword_matcher.name
      classifier    = google_cloudfunctions2_function.channel_classifier.name
      exclusion_ops = google_cloudfunctions2_function.exclusion_ops.name
    },
    var.youtube_video_enabled ? {
      video = google_cloudfunctions2_function.yt_video_fetcher[0].name
    } : {}
  )
  project  = var.project_id
  location = var.region
  service  = each.value
  role     = "roles/run.invoker"
  member   = "serviceAccount:${google_service_account.dv360.email}"
}
