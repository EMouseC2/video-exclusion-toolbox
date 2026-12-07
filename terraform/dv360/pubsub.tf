resource "google_pubsub_topic" "advertiser" {
  name                       = "vet-dv360-advertiser"
  message_retention_duration = "604800s"
  depends_on                 = [google_project_service.dv360]
}

resource "google_pubsub_topic" "youtube_channel" {
  name                       = "vet-dv360-youtube-channel"
  message_retention_duration = "604800s"
  depends_on                 = [google_project_service.dv360]
}

resource "google_pubsub_topic" "youtube_video" {
  name                       = "vet-dv360-youtube-video"
  message_retention_duration = "604800s"
  depends_on                 = [google_project_service.dv360]
}

resource "google_pubsub_topic" "keyword_match" {
  name                       = "vet-dv360-keyword-match"
  message_retention_duration = "604800s"
  depends_on                 = [google_project_service.dv360]
}
