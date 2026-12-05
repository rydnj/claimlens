variable "services_enabled" {
  description = "Run the web, agent and MCP server, one task each. Off until the secrets are uploaded and the database is loaded (docs/DEPLOY.md, steps 4 to 6)."
  type        = bool
  default     = false
}

variable "image_tag" {
  description = "The tag of every image: the git commit scripts/aws/push_images.py built and pushed."
  type        = string

  validation {
    condition     = can(regex("^[0-9A-Za-z][0-9A-Za-z._-]{0,127}$", var.image_tag))
    error_message = "The image tag is one ECR accepts, such as a git commit."
  }
}

variable "llm_spent_before" {
  description = "What the local spend ledger has spent, in US dollars. The deployed agent's ledger starts from it, so the overall cap holds across both (docs/DEPLOY.md, step 4)."
  type        = string

  validation {
    condition     = can(regex("^[0-9]+(\\.[0-9]+)?$", var.llm_spent_before))
    error_message = "The amount spent is a decimal number of US dollars, such as 1.23."
  }
}

variable "db_log_min_duration_ms" {
  description = "The database logs each statement slower than this many milliseconds, with its text: -1 logs none, 0 logs all (docs/DEPLOY.md, following one request)."
  type        = number
  default     = -1

  validation {
    condition     = var.db_log_min_duration_ms >= -1
    error_message = "Use -1 (none), 0 (all) or a number of milliseconds."
  }
}
