locals {
  exclusion_writer_paused = var.scheduler_paused || var.exclusion_writer_paused
  exclusion_ops_py = [
    "__init__.py",
    "plan.py",
    "slack.py",
    "sheets.py",
    "runner.py",
    "youtube.py",
    "main.py",
  ]
}

data "archive_file" "exclusion_ops" {
  type        = "zip"
  output_path = "${path.module}/.temp/dv360_exclusion_ops.zip"
  source {
    content  = file("${path.module}/../../src/dv360_exclusion_ops/main.py")
    filename = "main.py"
  }
  source {
    content  = "${local.common_requirements}\n${file("${path.module}/../../src/dv360_exclusion_ops/requirements.txt")}\n"
    filename = "requirements.txt"
  }
  dynamic "source" {
    for_each = local.exclusion_ops_py
    content {
      filename = "dv360_exclusion_ops/${source.value}"
      content  = file("${path.module}/../../src/dv360_exclusion_ops/${source.value}")
    }
  }
  dynamic "source" {
    for_each = ["__init__.py", "plan.py", "__main__.py"]
    content {
      filename = "dv360_excluder/${source.value}"
      content  = file("${path.module}/../../src/dv360_excluder/${source.value}")
    }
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

resource "google_storage_bucket_object" "exclusion_ops" {
  name   = "dv360-exclusion-ops-${data.archive_file.exclusion_ops.output_md5}.zip"
  bucket = google_storage_bucket.source.name
  source = data.archive_file.exclusion_ops.output_path
}

resource "google_bigquery_table" "channel_suppression" {
  project             = var.project_id
  dataset_id          = google_bigquery_dataset.dv360.dataset_id
  table_id            = "dv360_channel_suppression"
  deletion_protection = true
  description         = "Never-readd holds. Null advertiser_id is the shared monthly exemption. A set advertiser_id is one brand's manual delete."
  schema              = file("${path.module}/../../bq_schemas/dv360_channel_suppression.json")
}

resource "google_bigquery_table" "exclusion_changes" {
  project             = var.project_id
  dataset_id          = google_bigquery_dataset.dv360.dataset_id
  table_id            = "dv360_exclusion_changes"
  deletion_protection = true
  description         = "Add and delete log for negative YouTube channels. One row per advertiser and channel."
  schema              = file("${path.module}/../../bq_schemas/dv360_exclusion_changes.json")
}

resource "google_bigquery_table" "negative_snapshot" {
  project             = var.project_id
  dataset_id          = google_bigquery_dataset.dv360.dataset_id
  table_id            = "dv360_negative_snapshot"
  deletion_protection = true
  description         = "Per-advertiser snapshot of the live negative YouTube channel list."
  schema              = file("${path.module}/../../bq_schemas/dv360_negative_snapshot.json")
}

resource "google_bigquery_table" "daily_summary" {
  project             = var.project_id
  dataset_id          = google_bigquery_dataset.dv360.dataset_id
  table_id            = "daily_summary"
  deletion_protection = true
  description         = "Prepared daily and monthly summaries. slack_text is what an external job can send when Slack is off."
  schema              = file("${path.module}/../../bq_schemas/dv360_daily_summary.json")
}

resource "google_secret_manager_secret" "slack_webhook" {
  secret_id = var.dv360_slack_secret_id
  replication {
    auto {}
  }
  depends_on = [google_project_service.dv360]
}

resource "google_secret_manager_secret_iam_member" "slack_webhook" {
  project   = var.project_id
  secret_id = google_secret_manager_secret.slack_webhook.secret_id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.dv360.email}"
}

resource "google_cloudfunctions2_function" "exclusion_ops" {
  location    = var.region
  name        = "vet-dv360-exclusion-ops"
  description = "Daily negative YouTube channel adds, Slack summary, and monthly exemption audit. Writes only when the body sets dry_run false."

  service_config {
    max_instance_count               = 1
    min_instance_count               = 0
    available_memory                 = "1Gi"
    timeout_seconds                  = 1800
    available_cpu                    = "1"
    max_instance_request_concurrency = 1
    environment_variables = {
      GOOGLE_CLOUD_PROJECT       = var.project_id
      VID_EXCL_BIGQUERY_DATASET  = google_bigquery_dataset.dv360.dataset_id
      DV360_SA_KEY_SECRET        = google_secret_manager_secret.dv360_sa_key.secret_id
      YOUTUBE_API_KEY_SECRET     = var.youtube_api_key_secret_id
      DV360_WRITE_ADVERTISER_IDS = var.dv360_write_advertiser_ids
      DV360_SLACK_SECRET         = google_secret_manager_secret.slack_webhook.secret_id
      DV360_SLACK_ENABLED        = var.slack_enabled ? "true" : "false"
      DV360_SLACK_CHANNEL_ID     = var.dv360_slack_channel_id
      DV360_MONTHLY_DELETE_CAP   = tostring(var.dv360_monthly_delete_cap)
      VET_EXCLUSION_SHEET_ID     = var.exclusion_sheet_id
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
        object = google_storage_bucket_object.exclusion_ops.name
      }
    }
  }

  depends_on = [
    time_sleep.after_iam,
    google_storage_bucket_object.exclusion_ops,
    google_bigquery_table.channel_suppression,
    google_bigquery_table.exclusion_changes,
    google_bigquery_table.negative_snapshot,
    google_bigquery_table.daily_summary,
    google_secret_manager_secret_iam_member.slack_webhook,
  ]
}

resource "google_cloud_scheduler_job" "exclusion_daily_add" {
  name             = "vet-dv360-exclusion-daily-add"
  description      = "07:45 Europe/Istanbul. Adds new negative YouTube channels. Paused unless exclusion_writer_paused is false."
  schedule         = "45 7 * * *"
  time_zone        = var.scheduler_timezone
  paused           = local.exclusion_writer_paused
  attempt_deadline = "1800s"
  region           = var.region

  http_target {
    http_method = "POST"
    uri         = google_cloudfunctions2_function.exclusion_ops.service_config[0].uri
    body        = base64encode("{\"mode\":\"daily_add\",\"dry_run\":false}")
    headers = {
      "Content-Type" = "application/json"
    }
    oidc_token {
      audience              = "${google_cloudfunctions2_function.exclusion_ops.service_config[0].uri}/"
      service_account_email = google_service_account.dv360.email
    }
  }

  depends_on = [google_cloud_run_service_iam_member.invoker]
}

resource "google_cloud_scheduler_job" "exclusion_daily_summary" {
  name             = "vet-dv360-exclusion-daily-summary"
  description      = "09:00 Europe/Istanbul. One Slack message, one block per advertiser. Paused unless exclusion_writer_paused is false."
  schedule         = "0 9 * * *"
  time_zone        = var.scheduler_timezone
  paused           = local.exclusion_writer_paused
  attempt_deadline = "320s"
  region           = var.region

  http_target {
    http_method = "POST"
    uri         = google_cloudfunctions2_function.exclusion_ops.service_config[0].uri
    body        = base64encode("{\"mode\":\"daily_summary\"}")
    headers = {
      "Content-Type" = "application/json"
    }
    oidc_token {
      audience              = "${google_cloudfunctions2_function.exclusion_ops.service_config[0].uri}/"
      service_account_email = google_service_account.dv360.email
    }
  }

  depends_on = [google_cloud_run_service_iam_member.invoker]
}

resource "google_cloud_scheduler_job" "exclusion_monthly_audit" {
  name             = "vet-dv360-exclusion-monthly-audit"
  description      = "08:30 on the 1st, Europe/Istanbul. Removes Turkish exemptions up to the cap. Paused unless exclusion_writer_paused is false."
  schedule         = "30 8 1 * *"
  time_zone        = var.scheduler_timezone
  paused           = local.exclusion_writer_paused
  attempt_deadline = "1800s"
  region           = var.region

  http_target {
    http_method = "POST"
    uri         = google_cloudfunctions2_function.exclusion_ops.service_config[0].uri
    body        = base64encode("{\"mode\":\"monthly_audit\",\"dry_run\":false}")
    headers = {
      "Content-Type" = "application/json"
    }
    oidc_token {
      audience              = "${google_cloudfunctions2_function.exclusion_ops.service_config[0].uri}/"
      service_account_email = google_service_account.dv360.email
    }
  }

  depends_on = [google_cloud_run_service_iam_member.invoker]
}
