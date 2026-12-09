# APIs required by the DV360 read path. disable_on_destroy stays false so
# destroying this module does not turn off YouTube or Secret Manager for a
# project that also runs the Google Ads stack.
locals {
  dv360_services = toset([
    "doubleclickbidmanager.googleapis.com",
    "displayvideo.googleapis.com",
    "youtube.googleapis.com",
    "secretmanager.googleapis.com",
    "bigquery.googleapis.com",
    "pubsub.googleapis.com",
    "cloudfunctions.googleapis.com",
    "cloudbuild.googleapis.com",
    "run.googleapis.com",
    "artifactregistry.googleapis.com",
    "eventarc.googleapis.com",
    "cloudscheduler.googleapis.com",
    "storage.googleapis.com",
    "sheets.googleapis.com",
    "iam.googleapis.com",
    "aiplatform.googleapis.com",
  ])
}

resource "google_project_service" "dv360" {
  for_each           = local.dv360_services
  project            = var.project_id
  service            = each.value
  disable_on_destroy = false
}
