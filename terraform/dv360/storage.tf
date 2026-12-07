resource "google_storage_bucket" "source" {
  name                        = "${var.project_id}-vet-dv360-source"
  location                    = var.region
  force_destroy               = true
  uniform_bucket_level_access = true
  depends_on                  = [google_project_service.dv360]
}

# The default Cloud Build service account reads the function zip. The runtime
# service account does not get project-wide storage admin.
resource "google_storage_bucket_iam_member" "cloudbuild_reads_source" {
  bucket = google_storage_bucket.source.name
  role   = "roles/storage.objectViewer"
  member = "serviceAccount:${data.google_project.current.number}@cloudbuild.gserviceaccount.com"
}

resource "google_secret_manager_secret" "dv360_sa_key" {
  secret_id = var.dv360_sa_key_secret_id
  replication {
    auto {}
  }
  depends_on = [google_project_service.dv360]
}

resource "google_secret_manager_secret" "youtube_api_key" {
  count     = var.youtube_api_key_secret_id == "" ? 0 : 1
  secret_id = var.youtube_api_key_secret_id
  replication {
    auto {}
  }
  depends_on = [google_project_service.dv360]
}

resource "google_secret_manager_secret_iam_member" "youtube_api_key" {
  count     = var.youtube_api_key_secret_id == "" ? 0 : 1
  project   = var.project_id
  secret_id = google_secret_manager_secret.youtube_api_key[0].secret_id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.dv360.email}"
}
