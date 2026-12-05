# The secrets, under the contract's names. Terraform makes each one empty and never holds
# a value:
#
# - the owner uploads the app's three with scripts/aws/upload_secrets.py;
# - the loader generates each database login role's password straight into its secret
#   (db/rds/, docs/plans/phase-7.md section 5).
#
# Destroy deletes them at once, with no recovery window, so that the next deploy can
# make them again under the same names.

locals {
  app_secret_names = {
    openai      = "claimlens/openai"
    fingerprint = "claimlens/fingerprint"
    session     = "claimlens/session"
  }

  # The MCP server's five login roles, and the agent's question writer.
  db_login_roles = [
    "cl_sales",
    "cl_supervisor",
    "cl_analyst",
    "cl_audit_writer",
    "cl_policy_reader",
    "cl_question_writer",
  ]
}

resource "aws_secretsmanager_secret" "app" {
  for_each                = local.app_secret_names
  name                    = each.value
  recovery_window_in_days = 0
}

resource "aws_secretsmanager_secret" "db" {
  for_each                = toset(local.db_login_roles)
  name                    = "claimlens/db/${each.key}"
  recovery_window_in_days = 0
}
