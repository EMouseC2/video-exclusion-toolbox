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
  default     = 30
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
  description = "Cloud Scheduler timezone."
  default     = "Etc/UTC"
}
