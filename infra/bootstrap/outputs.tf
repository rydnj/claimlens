output "plan_role_arn" {
  description = "The role CI assumes to run terraform plan: GitHub's repository variable AWS_ROLE_ARN."
  value       = aws_iam_role.plan.arn
}

output "state_bucket" {
  description = "The bucket that holds the stack's state."
  value       = aws_s3_bucket.state.bucket
}

output "backend_config" {
  description = "The stack's backend settings: infra/backend.hcl holds all but the bucket."
  value = {
    bucket       = aws_s3_bucket.state.bucket
    key          = local.state_key
    region       = "us-east-1"
    use_lockfile = true
    encrypt      = true
  }
}

output "init_command" {
  description = "Initialises the stack's backend, run from the repository's root."
  value       = "terraform -chdir=infra init -backend-config=backend.hcl -backend-config=bucket=${aws_s3_bucket.state.bucket}"
}
