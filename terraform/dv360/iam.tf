resource "google_service_account" "dv360" {
  account_id   = "vet-dv360-runner"
  display_name = "Video Exclusion Toolbox DV360 runtime"
  depends_on   = [google_project_service.dv360]
}

# Data-plane roles requested for this path. bigquery.dataEditor is dataset
# scoped below. There is no project-wide bigquery.dataOwner binding.
resource "google_project_iam_member" "dv360_job_user" {
  project = var.project_id
  role    = "roles/bigquery.jobUser"
  member  = "serviceAccount:${google_service_account.dv360.email}"
}

resource "google_project_iam_member" "dv360_log_writer" {
  project = var.project_id
  role    = "roles/logging.logWriter"
  member  = "serviceAccount:${google_service_account.dv360.email}"
}

resource "google_project_iam_member" "dv360_aiplatform_user" {
  project = var.project_id
  role    = "roles/aiplatform.user"
  member  = "serviceAccount:${google_service_account.dv360.email}"
}

resource "google_project_iam_member" "dv360_event_receiver" {
  project = var.project_id
  role    = "roles/eventarc.eventReceiver"
  member  = "serviceAccount:${google_service_account.dv360.email}"
}

resource "google_secret_manager_secret_iam_member" "dv360_key_accessor" {
  project   = var.project_id
  secret_id = google_secret_manager_secret.dv360_sa_key.secret_id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.dv360.email}"
}

resource "google_bigquery_dataset_iam_member" "dv360_data_editor" {
  project    = var.project_id
  dataset_id = google_bigquery_dataset.dv360.dataset_id
  role       = "roles/bigquery.dataEditor"
  member     = "serviceAccount:${google_service_account.dv360.email}"
}

resource "google_pubsub_topic_iam_member" "dv360_publisher" {
  for_each = {
    advertiser = google_pubsub_topic.advertiser.name
    channel    = google_pubsub_topic.youtube_channel.name
    video      = google_pubsub_topic.youtube_video.name
    keyword    = google_pubsub_topic.keyword_match.name
  }
  project = var.project_id
  topic   = each.value
  role    = "roles/pubsub.publisher"
  member  = "serviceAccount:${google_service_account.dv360.email}"
}

# Eventarc and Cloud Functions mint tokens for the runtime service account
# when a Pub/Sub trigger invokes a function.
resource "google_service_account_iam_member" "eventarc_token_creator" {
  service_account_id = google_service_account.dv360.name
  role               = "roles/iam.serviceAccountTokenCreator"
  member             = "serviceAccount:service-${data.google_project.current.number}@gcp-sa-eventarc.iam.gserviceaccount.com"
}

# Pub/Sub push subscriptions mint an OIDC token as the runtime service account.
resource "google_service_account_iam_member" "pubsub_token_creator" {
  service_account_id = google_service_account.dv360.name
  role               = "roles/iam.serviceAccountTokenCreator"
  member             = "serviceAccount:service-${data.google_project.current.number}@gcp-sa-pubsub.iam.gserviceaccount.com"
}

resource "google_service_account_iam_member" "gcf_act_as" {
  service_account_id = google_service_account.dv360.name
  role               = "roles/iam.serviceAccountUser"
  member             = "serviceAccount:service-${data.google_project.current.number}@gcf-admin-robot.iam.gserviceaccount.com"
}

resource "time_sleep" "after_iam" {
  depends_on = [
    google_project_iam_member.dv360_job_user,
    google_project_iam_member.dv360_log_writer,
    google_project_iam_member.dv360_event_receiver,
    google_project_iam_member.dv360_aiplatform_user,
    google_secret_manager_secret_iam_member.dv360_key_accessor,
    google_bigquery_dataset_iam_member.dv360_data_editor,
    google_pubsub_topic_iam_member.dv360_publisher,
    google_service_account_iam_member.eventarc_token_creator,
    google_service_account_iam_member.pubsub_token_creator,
    google_service_account_iam_member.gcf_act_as,
    google_secret_manager_secret_iam_member.youtube_api_key,
    google_secret_manager_secret_iam_member.slack_webhook,
  ]
  create_duration = "60s"
}
