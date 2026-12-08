data "archive_file" "channel_classifier" {
  type        = "zip"
  output_path = "${path.module}/.temp/dv360_channel_classifier.zip"
  source {
    content  = file("${path.module}/../../src/dv360_channel_classifier/main.py")
    filename = "main.py"
  }
  source {
    content  = "${local.common_requirements}\n${file("${path.module}/../../src/dv360_channel_classifier/requirements.txt")}\n"
    filename = "requirements.txt"
  }
  source {
    content  = file("${path.module}/../../src/dv360_channel_classifier/__init__.py")
    filename = "dv360_channel_classifier/__init__.py"
  }
  source {
    content  = file("${path.module}/../../src/dv360_channel_classifier/rules.py")
    filename = "dv360_channel_classifier/rules.py"
  }
  source {
    content  = file("${path.module}/../../src/dv360_channel_classifier/queries.py")
    filename = "dv360_channel_classifier/queries.py"
  }
  dynamic "source" {
    for_each = local.vet_common_sources
    content {
      filename = source.key
      content  = source.value
    }
  }
}

resource "google_storage_bucket_object" "channel_classifier" {
  name   = "dv360-channel-classifier-${data.archive_file.channel_classifier.output_md5}.zip"
  bucket = google_storage_bucket.source.name
  source = data.archive_file.channel_classifier.output_path
}

resource "google_cloudfunctions2_function" "channel_classifier" {
  location    = var.region
  name        = "vet-dv360-channel-classifier"
  description = "Gemini content class and shorts ratio for channel candidates. Does not write exclusions."

  service_config {
    max_instance_count               = 1
    min_instance_count               = 0
    available_memory                 = "1Gi"
    timeout_seconds                  = 1800
    available_cpu                    = "1"
    max_instance_request_concurrency = 1
    environment_variables = merge(
      {
        GOOGLE_CLOUD_PROJECT         = var.project_id
        VID_EXCL_BIGQUERY_DATASET    = google_bigquery_dataset.dv360.dataset_id
        VET_GEMINI_MODEL             = var.gemini_model
        VET_GEMINI_LOCATION          = var.gemini_location
        VET_CLASSIFIER_MAX_CHANNELS  = tostring(var.channel_classifier_max_per_run)
        VET_YOUTUBE_MAX_UNITS        = tostring(var.youtube_daily_quota_units)
        VET_SHORTS_MAX_SECONDS       = tostring(var.shorts_max_seconds)
        VET_SHORTS_RATIO_SHORT       = tostring(var.shorts_ratio_short)
        VET_SHORTS_RATIO_VIDEO       = tostring(var.shorts_ratio_video)
        VET_SHORTS_SAMPLE_SIZE       = tostring(var.shorts_sample_size)
        VET_SHORTS_REFRESH_DAYS      = tostring(var.shorts_refresh_days)
        VET_SHORTS_URL_CONCURRENCY   = tostring(var.shorts_url_concurrency)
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
        object = google_storage_bucket_object.channel_classifier.name
      }
    }
  }

  depends_on = [
    time_sleep.after_iam,
    google_storage_bucket_object.channel_classifier,
    google_bigquery_table.channel_content_class,
    google_bigquery_table.channel_video_type,
    google_project_iam_member.dv360_aiplatform_user,
  ]
}
