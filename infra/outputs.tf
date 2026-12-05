output "app_url" {
  description = "The site, behind CloudFront."
  value       = local.app_url
}

output "ecr_repository_urls" {
  description = "Where scripts/aws/push_images.py pushes each image."
  value       = { for name, repository in aws_ecr_repository.this : name => repository.repository_url }
}

output "ecs_cluster" {
  description = "The cluster the services and the loader run on."
  value       = aws_ecs_cluster.main.name
}

output "loader_run_task" {
  description = "The arguments of `aws ecs run-task` for the loader, which scripts/aws/load_database.py passes."
  value = {
    cluster         = aws_ecs_cluster.main.name
    task_definition = aws_ecs_task_definition.loader.arn
    launch_type     = "FARGATE"
    network_configuration = {
      awsvpcConfiguration = {
        subnets        = aws_subnet.public[*].id
        securityGroups = [aws_security_group.loader.id]
        assignPublicIp = "ENABLED"
      }
    }
  }
}

output "log_groups" {
  description = "Where each service's logs go, and the database's."
  value = merge(
    { for name, group in aws_cloudwatch_log_group.service : name => group.name },
    { database = aws_cloudwatch_log_group.database.name },
  )
}

output "cognito_user_pool_id" {
  description = "The user pool scripts/aws/demo_users.py adds the demo users to."
  value       = aws_cognito_user_pool.main.id
}

output "cognito_client_id" {
  description = "The web's public app client."
  value       = aws_cognito_user_pool_client.web.id
}

output "cognito_domain" {
  description = "Cognito's hosted login page."
  value       = local.cognito_domain_url
}

output "cognito_issuer" {
  description = "The issuer of the access tokens the agent and the MCP server accept."
  value       = local.issuer_url
}

output "dump_bucket" {
  description = "The private bucket the database dump goes to."
  value       = aws_s3_bucket.dump.bucket
}

output "dump_key" {
  description = "The dump's key in that bucket."
  value       = local.dump_key
}

# The last apply's settings, which CI's plan reuses so that it shows what deploying a commit
# would change rather than a redeploy (.github/workflows/ci.yml, the plan job).
output "llm_spent_before" {
  description = "The spend the deployed agent's ledger began from, in US dollars."
  value       = var.llm_spent_before
}

output "services_enabled" {
  description = "Whether the last apply ran the services."
  value       = var.services_enabled
}
