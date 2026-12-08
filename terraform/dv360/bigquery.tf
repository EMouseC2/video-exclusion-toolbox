resource "google_bigquery_dataset" "dv360" {
  dataset_id                 = var.bq_dataset
  location                   = var.region
  description                = "Video Exclusion Toolbox DV360 dataset. Placement-level reports only; no user-level data."
  delete_contents_on_destroy = true
  depends_on                 = [google_project_service.dv360]
}

resource "google_bigquery_table" "report_channel" {
  project             = var.project_id
  dataset_id          = google_bigquery_dataset.dv360.dataset_id
  table_id            = "dv360_report_channel"
  deletion_protection = true
  schema              = file("${path.module}/../../bq_schemas/dv360_report_channel.json")
  time_partitioning {
    type  = "DAY"
    field = "datetime_updated"
  }
}

resource "google_bigquery_table" "report_video" {
  project             = var.project_id
  dataset_id          = google_bigquery_dataset.dv360.dataset_id
  table_id            = "dv360_report_video"
  deletion_protection = true
  schema              = file("${path.module}/../../bq_schemas/dv360_report_video.json")
  time_partitioning {
    type  = "DAY"
    field = "datetime_updated"
  }
}

resource "google_bigquery_table" "exclusions" {
  project             = var.project_id
  dataset_id          = google_bigquery_dataset.dv360.dataset_id
  table_id            = "dv360_exclusions"
  deletion_protection = true
  schema              = file("${path.module}/../../bq_schemas/dv360_exclusions.json")
}

resource "google_bigquery_table" "youtube_channel" {
  project             = var.project_id
  dataset_id          = google_bigquery_dataset.dv360.dataset_id
  table_id            = "youtube_channel"
  deletion_protection = true
  schema              = file("${path.module}/../../bq_schemas/youtube_channel.json")
}

resource "google_bigquery_table" "channel_content_class" {
  project             = var.project_id
  dataset_id          = google_bigquery_dataset.dv360.dataset_id
  table_id            = "channel_content_class"
  deletion_protection = true
  description         = "Cached Gemini content class for keyword-matched channels. Not recomputed daily."
  schema              = file("${path.module}/../../bq_schemas/channel_content_class.json")
}

resource "google_bigquery_table" "channel_video_type" {
  project             = var.project_id
  dataset_id          = google_bigquery_dataset.dv360.dataset_id
  table_id            = "channel_video_type"
  deletion_protection = true
  description         = "Cached shorts ratio for candidate channels. Refreshed at most weekly."
  schema              = file("${path.module}/../../bq_schemas/channel_video_type.json")
}

resource "google_bigquery_table" "youtube_video" {
  project             = var.project_id
  dataset_id          = google_bigquery_dataset.dv360.dataset_id
  table_id            = "youtube_video"
  deletion_protection = true
  schema              = file("${path.module}/../../bq_schemas/youtube_video.json")
}

# Same column shape as the Ads dataset so a Looker YouTube datasource can be
# pointed at this dataset without a field remap.
resource "google_bigquery_table" "youtube_channel_alias" {
  project             = var.project_id
  dataset_id          = google_bigquery_dataset.dv360.dataset_id
  table_id            = "YouTubeChannel"
  deletion_protection = false
  depends_on          = [google_bigquery_table.youtube_channel]
  view {
    query          = "SELECT * FROM `${var.project_id}.${var.bq_dataset}.youtube_channel`"
    use_legacy_sql = false
  }
}

resource "google_bigquery_table" "youtube_video_alias" {
  project             = var.project_id
  dataset_id          = google_bigquery_dataset.dv360.dataset_id
  table_id            = "YouTubeVideo"
  deletion_protection = false
  depends_on          = [google_bigquery_table.youtube_video]
  view {
    query          = "SELECT * FROM `${var.project_id}.${var.bq_dataset}.youtube_video`"
    use_legacy_sql = false
  }
}
