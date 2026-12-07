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
