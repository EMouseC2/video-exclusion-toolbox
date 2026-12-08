output "runtime_service_account" {
  description = "Share the config Sheet with this address. This is not the DV360 user; that email is client_email inside the secret JSON key."
  value       = google_service_account.dv360.email
}

output "dataset_id" {
  description = "BigQuery dataset that holds DV360 reports, exclusions, YouTube metadata, and the Looker views."
  value       = google_bigquery_dataset.dv360.dataset_id
}

output "sa_key_secret" {
  description = "Secret Manager secret id. Add the JSON key with gcloud secrets versions add. Do not put the key in Terraform."
  value       = google_secret_manager_secret.dv360_sa_key.secret_id
}

output "dispatcher_uri" {
  description = "HTTPS URI of the advertiser dispatcher."
  value       = google_cloudfunctions2_function.dispatcher.service_config[0].uri
}

output "advertiser_topic" {
  value = google_pubsub_topic.advertiser.name
}

output "looker_views" {
  description = "Views to bind in Looker Studio. See docs/dv360.md for the Ads column mapping. cost_micros is not present."
  value = {
    videos              = "DV360AndYouTube"
    channels            = "DV360AndChannels"
    youtube_channel     = "YouTubeChannel"
    youtube_video       = "YouTubeVideo"
    videos_to_exclude   = "VideosToExclude"
    channels_to_exclude = "ChannelsToExclude"
    channels_allowlisted = "ChannelsAllowlisted"
  }
}
