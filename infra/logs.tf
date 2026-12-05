# Every log group the stack writes to, made here so that destroy removes it, and each
# kept 7 days. No task may make its own group.

# One per image: ECS sends each container's output here (ecs.tf).
resource "aws_cloudwatch_log_group" "service" {
  for_each          = toset(local.services)
  name              = "/claimlens/${each.key}"
  retention_in_days = 7
}

# RDS exports the PostgreSQL log here (rds.tf). Made before the database, so RDS does not
# make it itself, with no expiry and outside Terraform, where destroy would leave it.
resource "aws_cloudwatch_log_group" "database" {
  name              = "/aws/rds/instance/${local.db_identifier}/postgresql"
  retention_in_days = 7
}
