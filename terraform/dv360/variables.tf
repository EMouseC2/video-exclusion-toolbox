variable "project_id" {
  type        = string
  description = "GCP project that hosts the DV360 Video Exclusion Toolbox stack."
}

variable "region" {
  type        = string
  description = "Region for Cloud Functions, Scheduler, the source bucket, and the BigQuery dataset. BigQuery must support this region."
  default     = "europe-west2"
}

variable "bq_dataset" {
  type        = string
  description = "BigQuery dataset for DV360 report tables, YouTube metadata, and views."
  default     = "video_exclusion_toolbox_dv360"
}

variable "config_sheet_id" {
  type        = string
  description = "Google Sheet that contains the dv360_advertisers named range. Leave empty to dispatch DV360_ADVERTISER_IDS from the function environment instead."
  default     = ""
}

variable "dv360_sa_key_secret_id" {
  type        = string
  description = "Secret Manager secret id that holds the DV360 service account JSON key. Terraform creates the secret; add the key as a version out of band. The key is never stored in Terraform."
  default     = "dv360-sa-key"
}

variable "dv360_advertiser_ids" {
  type        = string
  description = "Comma-separated DV360 advertiser ids used when the config sheet is empty. Order is the Slack order. Display names are read from the API."
  default     = "6791933647,6791913770,6792170618,6791937547"
}

variable "dv360_write_advertiser_ids" {
  type        = string
  description = "Advertisers the exclusion writer may change, in Slack order. Any other id is rejected. Names come from advertisers.get."
  default     = "6791933647,6791913770,6792170618,6791937547"
}

variable "exclusion_writer_paused" {
  type        = bool
  description = "When true, the daily add, Slack summary, and monthly audit stay paused even if scheduler_paused is false."
  default     = true
}

variable "exclusion_sheet_id" {
  type        = string
  description = "Spreadsheet with shared Aday, Çocuk, and Muaf tabs, plus Özet rows per display name. Share it with the runtime service account."
  default     = "1ebiQsqQxuQrGYjK4rqvkGU6f63WNcIfR2NhHn12ZYxg"
}

variable "slack_enabled" {
  type        = bool
  description = "When true and the Slack secret has a version, summaries are posted. Otherwise the prepared text is stored in daily_summary for an external sender."
  default     = false
}

variable "dv360_slack_secret_id" {
  type        = string
  description = "Secret Manager id for the Slack webhook URL or bot token. Terraform creates the container only."
  default     = "dv360-slack-webhook"
}

variable "dv360_slack_channel_id" {
  type        = string
  description = "Slack channel used when the secret is a bot token."
  default     = "C0CQZLMS3MX"
}

variable "dv360_monthly_delete_cap" {
  type        = number
  description = "Monthly audit deletes nothing when more than this many distinct channels would leave the shared list."
  default     = 500
}

variable "dv360_lookback_days" {
  type        = number
  description = "Default lookback window in days for queries.run and for sheet rows that omit a lookback."
  default     = 7
}

variable "dv360_channel_query_id" {
  type        = string
  description = "Existing Bid Manager channel query id. Example for the verified FLO advertiser: 1830460863. Leave empty to require the sheet cell or DV360_CREATE_QUERIES."
  default     = ""
}

variable "dv360_video_query_id" {
  type        = string
  description = "Existing Bid Manager Placement (All) query id. Example: 1830461518."
  default     = ""
}

variable "dv360_create_queries" {
  type        = bool
  description = "When true and a query id is missing, create a YOUTUBE query with schedule DAILY. Existing query ids are reused and are not rescheduled."
  default     = false
}

variable "dv360_run_query" {
  type        = bool
  description = "When true, each fetch calls queries.run and polls for that report. When false, the latest DONE report is reused. Set true for the existing ONE_TIME queries so the daily job refreshes the CSV."
  default     = false
}

variable "dv360_report_timezone" {
  type        = string
  description = "Timezone stored on queries this module creates (schedule.nextRunTimezoneCode)."
  default     = "Etc/UTC"
}

variable "scheduler_cron" {
  type        = string
  description = "Cloud Scheduler cron for the advertiser dispatcher. Default is daily at 06:00."
  default     = "0 6 * * *"
}

variable "scheduler_timezone" {
  type        = string
  description = "Cloud Scheduler timezone for the advertiser dispatch and the keyword matcher."
  default     = "Europe/Istanbul"
}

variable "keyword_matcher_cron" {
  type        = string
  description = "Cloud Scheduler cron for the keyword matcher. Default is 06:30, half an hour after the advertiser dispatch, in scheduler_timezone."
  default     = "30 6 * * *"
}

variable "exclusion_keywords" {
  type        = list(string)
  description = "Exclusion keywords used when exclusion_keywords_sheet_id is empty. Seeded into exclusion_keywords and passed as VET_EXCLUSION_KEYWORDS. Replace this starter list."
  default = [
    "toy unboxing",
    "nursery rhyme",
    "kids song",
    "prank video",
    "asmr eating",
    "clickbait",
    "get rich quick",
    "crypto giveaway",
  ]
}

variable "exclusion_keywords_sheet_id" {
  type        = string
  description = "Optional Google Sheet id whose exclusion_keywords!A:A range replaces exclusion_keywords. Empty keeps the Terraform list and needs no Sheet."
  default     = ""
}

variable "exclusion_keywords_sheet_range" {
  type        = string
  description = "Sheet range used only when exclusion_keywords_sheet_id is set. The first row is a header."
  default     = "exclusion_keywords!A:A"
}

variable "detection_policy_action" {
  type        = string
  description = "Action the seeded detection_policy row applies to keyword matches. VideosToExclude and ChannelsToExclude keep rows whose winning action is exclude."
  default     = "exclude"

  validation {
    condition     = contains(["exclude", "shadow", "review", "ignore"], var.detection_policy_action)
    error_message = "detection_policy_action must be exclude, shadow, review, or ignore."
  }
}

variable "detection_policy_priority" {
  type        = number
  description = "Priority of the seeded keyword policy. The highest enabled priority wins."
  default     = 100
}

variable "detection_policy_enabled" {
  type        = bool
  description = "Whether the seeded keyword policy starts enabled."
  default     = true
}

variable "keyword_min_retention_ratio" {
  type        = number
  description = "Keyword matcher circuit breaker. Minimum fraction of the previous run's detections the shared keywords must still yield."
  default     = 0.9
}

variable "keyword_min_keyword_retention_ratio" {
  type        = number
  description = "Keyword matcher circuit breaker. Minimum fraction of the previous keyword set that must still be present."
  default     = 0.9
}

variable "scheduler_paused" {
  type        = bool
  description = "When true, the read-only advertiser, keyword-match, and channel-classifier jobs are applied paused. The exclusion writer stays paused unless exclusion_writer_paused is also false."
  default     = false
}

variable "channel_allowlist" {
  type        = list(string)
  description = "Channel ids or exact titles that are never exclusion candidates, unless made_for_kids is true. Example: [\"UCxxxx\", \"Yargı\"]."
  default     = []
}

variable "gemini_model" {
  type        = string
  description = "Vertex AI Gemini model for channel content class. gemini-3.5-flash is available in europe-west2. One call per uncached keyword-matched channel."
  default     = "gemini-3.5-flash"
}

variable "gemini_location" {
  type        = string
  description = "Vertex AI region for the classifier. Use global if the model is not offered in europe-west2."
  default     = "europe-west2"
}

variable "channel_classifier_cron" {
  type        = string
  description = "Scheduler cron for the channel classifier. Default is 07:00, after the 06:30 keyword match, in scheduler_timezone."
  default     = "0 7 * * *"
}

variable "channel_classifier_max_per_run" {
  type        = number
  description = "Maximum Gemini classifications in one run. Cached channels are not called again."
  default     = 500
}

variable "shorts_max_seconds" {
  type        = number
  description = "A video longer than this is Video with no /shorts URL check. At or below, the unofficial /shorts URL is checked."
  default     = 180
}

variable "shorts_ratio_short" {
  type        = number
  description = "shorts_ratio at or above this sets channel_video_type to Short. Those channels leave the candidate list unless made_for_kids."
  default     = 0.7
}

variable "shorts_ratio_video" {
  type        = number
  description = "shorts_ratio at or below this sets channel_video_type to Video. Between the two thresholds the type is Hibrit."
  default     = 0.3
}

variable "shorts_sample_size" {
  type        = number
  description = "Latest uploads read from the channel uploads playlist."
  default     = 50
}

variable "shorts_refresh_days" {
  type        = number
  description = "Do not resample a channel whose channel_video_type row is newer than this many days."
  default     = 7
}

variable "shorts_url_concurrency" {
  type        = number
  description = "Parallel unofficial /shorts URL checks. Not YouTube Data API units."
  default     = 4
}

variable "keyword_entity_types" {
  type        = list(string)
  description = "Entity types the keyword matcher processes. Disabled types are skipped and do not fail the HTTP call. Channel-only: [\"channel\"]."
  default     = ["channel", "video"]

  validation {
    condition = (
      length(var.keyword_entity_types) > 0
      && alltrue([
        for item in var.keyword_entity_types : contains(["channel", "video"], item)
      ])
    )
    error_message = "keyword_entity_types must list channel and/or video."
  }
}

variable "youtube_video_enabled" {
  type        = bool
  description = "When false, the video metadata fetcher is not deployed and video ids are not published. Pair with keyword_entity_types = [\"channel\"]."
  default     = true
}

variable "youtube_daily_quota_units" {
  type        = number
  description = "YouTube Data API list calls allowed in ONE fetcher run. The channel fetcher and the video fetcher each receive this cap; it is not a shared pool. Each call costs 1 unit and covers up to 50 ids. Example: 4000 each is 8000 combined, under the 10000 unit/day project quota. Default 8000 is per fetcher."
  default     = 8000
}

variable "youtube_min_daily_impressions" {
  type        = number
  description = "Channels are sent to the YouTube API only when lookback-window impressions / lookback days is at least this value. 10000 over 7 days means 70000 impressions."
  default     = 10000
}

variable "youtube_video_min_daily_impressions" {
  type        = number
  description = "Same daily-impression threshold applied per video. Independent of youtube_min_daily_impressions."
  default     = 10000
}

variable "youtube_api_key_secret_id" {
  type        = string
  description = "Optional Secret Manager secret id for a YouTube Data API key. Empty uses runtime ADC with the youtube.readonly scope. The YouTube Data API rejects service-account tokens, so set this for the DV360 runtime SA."
  default     = ""
}
