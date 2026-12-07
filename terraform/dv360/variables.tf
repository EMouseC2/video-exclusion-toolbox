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
  description = "Comma-separated DV360 advertiser ids used when the config sheet is empty. Example: 6791933647."
  default     = ""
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
  description = "When true, vet-dv360-dispatch-advertisers and vet-dv360-keyword-match are applied paused. Set this before a later apply if the jobs were paused in the console and must stay paused."
  default     = false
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
