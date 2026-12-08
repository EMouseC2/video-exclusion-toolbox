locals {
  dispatcher_body = var.config_sheet_id == "" ? "{}" : jsonencode({
    sheet_id = var.config_sheet_id
  })
}

resource "google_cloud_scheduler_job" "dispatch_advertisers" {
  name             = "vet-dv360-dispatch-advertisers"
  description      = "Daily DV360 advertiser dispatch. Read-only downstream; no exclusion writes."
  schedule         = var.scheduler_cron
  time_zone        = var.scheduler_timezone
  paused           = var.scheduler_paused
  attempt_deadline = "320s"
  region           = var.region

  http_target {
    http_method = "POST"
    uri         = google_cloudfunctions2_function.dispatcher.service_config[0].uri
    body        = base64encode(local.dispatcher_body)
    headers = {
      "Content-Type" = "application/json"
    }
    oidc_token {
      audience              = "${google_cloudfunctions2_function.dispatcher.service_config[0].uri}/"
      service_account_email = google_service_account.dv360.email
    }
  }

  depends_on = [google_cloud_run_service_iam_member.invoker]
}

resource "google_cloud_scheduler_job" "keyword_match" {
  name             = "vet-dv360-keyword-match"
  description      = "Builds VideosToExclude and ChannelsToExclude from YouTube metadata. Does not write exclusions to DV360."
  schedule         = var.keyword_matcher_cron
  time_zone        = var.scheduler_timezone
  paused           = var.scheduler_paused
  attempt_deadline = "320s"
  region           = var.region

  http_target {
    http_method = "POST"
    uri         = google_cloudfunctions2_function.keyword_matcher.service_config[0].uri
    body        = base64encode("{\"ack_keyword_set_change\": false}")
    headers = {
      "Content-Type" = "application/json"
    }
    oidc_token {
      audience              = "${google_cloudfunctions2_function.keyword_matcher.service_config[0].uri}/"
      service_account_email = google_service_account.dv360.email
    }
  }

  depends_on = [google_cloud_run_service_iam_member.invoker]
}

resource "google_cloud_scheduler_job" "channel_classifier" {
  name             = "vet-dv360-channel-classifier"
  description      = "Classifies keyword-matched channels and samples shorts. Does not write exclusions."
  schedule         = var.channel_classifier_cron
  time_zone        = var.scheduler_timezone
  paused           = var.scheduler_paused
  attempt_deadline = "1800s"
  region           = var.region

  http_target {
    http_method = "POST"
    uri         = google_cloudfunctions2_function.channel_classifier.service_config[0].uri
    body        = base64encode("{\"reclassify\": false}")
    headers = {
      "Content-Type" = "application/json"
    }
    oidc_token {
      audience              = "${google_cloudfunctions2_function.channel_classifier.service_config[0].uri}/"
      service_account_email = google_service_account.dv360.email
    }
  }

  depends_on = [google_cloud_run_service_iam_member.invoker]
}
