# The services on ECS Fargate (docs/plans/phase-7.md, section 4 and the contract):
#
# - web (port 3000), behind the load balancer;
# - agent (8100) and mcp (8000), found by private DNS in claimlens.internal;
# - loader, a task definition only, run once by scripts/aws/load_database.py.
#
# One task each. The agent and the MCP server keep quotas, the per-subject gate and the
# recent traces in one process (POLICY.md section 12), so a deploy stops the old task
# before it starts the new one. Every service starts at zero tasks until
# var.services_enabled is set (docs/DEPLOY.md, steps 4 to 6).
#
# Two kinds of role, each least-privilege:
#
# - the execution role is what ECS uses to start a task: pull its image, write its logs,
#   and read the secrets it injects as environment variables. One per service, reading
#   that service's own secrets only.
# - the task role is what the code inside the task may call. Only the agent (its ledger
#   on EFS) and the loader (the dump, the role passwords, RDS's master secret) have one;
#   the web and the MCP server call no AWS API.

resource "aws_ecs_cluster" "main" {
  name = "claimlens"

  setting {
    name  = "containerInsights"
    value = "disabled"
  }
}

resource "aws_service_discovery_private_dns_namespace" "internal" {
  name        = "claimlens.internal"
  description = "Private names of the agent and the MCP server"
  vpc         = aws_vpc.main.id
}

resource "aws_service_discovery_service" "agent" {
  name          = "agent"
  force_destroy = true

  dns_config {
    namespace_id   = aws_service_discovery_private_dns_namespace.internal.id
    routing_policy = "MULTIVALUE"

    dns_records {
      ttl  = 10
      type = "A"
    }
  }
}

resource "aws_service_discovery_service" "mcp" {
  name          = "mcp"
  force_destroy = true

  dns_config {
    namespace_id   = aws_service_discovery_private_dns_namespace.internal.id
    routing_policy = "MULTIVALUE"

    dns_records {
      ttl  = 10
      type = "A"
    }
  }
}

# Each service's settings, exactly as the contract names them. ECS takes every value as
# a string.
locals {
  ledger_mount = "/data/ledger"

  mcp_environment = {
    CL_AUTH_MODE        = "cognito"
    CL_ISSUER_URL       = local.issuer_url
    CL_CLIENT_ID        = aws_cognito_user_pool_client.web.id
    CL_REQUIRED_SCOPE   = "claimlens/query"
    CL_ROLE_CLAIM       = "cognito:groups"
    CL_JWKS_JSON        = data.http.jwks.response_body
    CL_TRUSTED_PROXIES  = aws_vpc.main.cidr_block
    CL_MCP_RESOURCE_URL = "http://mcp.claimlens.internal:8000/mcp"
    CL_MCP_HOST         = "0.0.0.0"
    CL_MCP_PORT         = "8000"
    DB_HOST             = aws_db_instance.main.address
    DB_PORT             = "5432"
    DB_NAME             = local.db_name
    DB_SSLMODE          = "require"
  }

  agent_environment = {
    CL_AUTH_MODE        = "cognito"
    CL_ISSUER_URL       = local.issuer_url
    CL_CLIENT_ID        = aws_cognito_user_pool_client.web.id
    CL_REQUIRED_SCOPE   = "claimlens/query"
    CL_ROLE_CLAIM       = "cognito:groups"
    CL_JWKS_JSON        = data.http.jwks.response_body
    CL_TRUSTED_PROXIES  = aws_vpc.main.cidr_block
    CL_MCP_RESOURCE_URL = "http://mcp.claimlens.internal:8000/mcp"
    CL_AGENT_MCP_URL    = "http://mcp.claimlens.internal:8000/mcp"
    CL_AGENT_HOST       = "0.0.0.0"
    CL_AGENT_PORT       = "8100"
    CL_LLM_LEDGER_PATH  = "${local.ledger_mount}/llm_spend.jsonl"
    CL_LLM_CACHE        = "off"
    CL_TRACE_PATH       = ""
    CL_LLM_SPENT_BEFORE = var.llm_spent_before
    # The agent gives up first: the web waits 58 s for it, CloudFront 60 s for the web
    # (cdn.tf), so a slow question ends with the agent's own answer rather than a 504.
    CL_AGENT_TIMEOUT_S = "55"
    DB_HOST            = aws_db_instance.main.address
    DB_PORT            = "5432"
    DB_NAME            = local.db_name
    DB_SSLMODE         = "require"
  }

  web_environment = {
    AUTH_MODE         = "cognito"
    APP_URL           = local.app_url
    COGNITO_ISSUER    = local.issuer_url
    COGNITO_CLIENT_ID = aws_cognito_user_pool_client.web.id
    COGNITO_DOMAIN    = local.cognito_domain_url
    AGENT_URL         = "http://agent.claimlens.internal:8100"
    # Next.js's own server listens on HOSTNAME:PORT.
    HOSTNAME = "0.0.0.0"
    PORT     = "3000"
  }

  loader_environment = {
    DB_HOST            = aws_db_instance.main.address
    DB_NAME            = local.db_name
    MASTER_SECRET_ARN  = aws_db_instance.main.master_user_secret[0].secret_arn
    DUMP_URI           = "s3://${aws_s3_bucket.dump.id}/${local.dump_key}"
    ROLE_SECRET_PREFIX = "claimlens/db/"
    AWS_REGION         = local.region
  }

  # Each service's secrets: environment variable -> Secrets Manager secret. ECS reads
  # them at start with the service's execution role.
  web_secrets = {
    SESSION_SECRET = aws_secretsmanager_secret.app["session"].arn
  }

  agent_secrets = {
    OPENAI_API_KEY              = aws_secretsmanager_secret.app["openai"].arn
    CL_QUESTION_WRITER_PASSWORD = aws_secretsmanager_secret.db["cl_question_writer"].arn
  }

  mcp_secrets = {
    CL_FINGERPRINT_KEY        = aws_secretsmanager_secret.app["fingerprint"].arn
    CL_SALES_PASSWORD         = aws_secretsmanager_secret.db["cl_sales"].arn
    CL_SUPERVISOR_PASSWORD    = aws_secretsmanager_secret.db["cl_supervisor"].arn
    CL_ANALYST_PASSWORD       = aws_secretsmanager_secret.db["cl_analyst"].arn
    CL_AUDIT_WRITER_PASSWORD  = aws_secretsmanager_secret.db["cl_audit_writer"].arn
    CL_POLICY_READER_PASSWORD = aws_secretsmanager_secret.db["cl_policy_reader"].arn
  }

  # What each execution role may read: its own service's secrets. The loader's has none;
  # its task role reads and writes its secrets while it runs.
  execution_secrets = {
    web    = values(local.web_secrets)
    agent  = values(local.agent_secrets)
    mcp    = values(local.mcp_secrets)
    loader = []
  }

  log_configuration = {
    for service in local.services : service => {
      logDriver = "awslogs"
      options = {
        "awslogs-group"         = aws_cloudwatch_log_group.service[service].name
        "awslogs-region"        = local.region
        "awslogs-stream-prefix" = service
      }
    }
  }

  image = {
    for service in local.services : service => "${aws_ecr_repository.this[service].repository_url}:${var.image_tag}"
  }
}

# Roles

# ECS starts tasks with the execution roles. AWS documents their trust with no
# conditions, so none is added; what each may do is still its own service's alone.
data "aws_iam_policy_document" "ecs_execution_assume" {
  statement {
    actions = ["sts:AssumeRole"]

    principals {
      type        = "Service"
      identifiers = ["ecs-tasks.amazonaws.com"]
    }
  }
}

# The code in a task uses the task roles, which ECS may take on for this account's tasks
# only (AWS's guard against a confused deputy).
data "aws_iam_policy_document" "ecs_tasks_assume" {
  statement {
    actions = ["sts:AssumeRole"]

    principals {
      type        = "Service"
      identifiers = ["ecs-tasks.amazonaws.com"]
    }

    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [local.account_id]
    }

    condition {
      test     = "ArnLike"
      variable = "aws:SourceArn"
      values   = ["arn:aws:ecs:${local.region}:${local.account_id}:*"]
    }
  }
}

resource "aws_iam_role" "execution" {
  for_each           = local.execution_secrets
  name               = "claimlens-${each.key}-execution"
  description        = "ECS starts the ${each.key} task with it: its image, its logs, its own secrets"
  assume_role_policy = data.aws_iam_policy_document.ecs_execution_assume.json
}

data "aws_iam_policy_document" "execution" {
  for_each = local.execution_secrets

  # ECR's login token covers the registry; it grants nothing by itself.
  statement {
    sid       = "LogInToTheRegistry"
    actions   = ["ecr:GetAuthorizationToken"]
    resources = ["*"]
  }

  statement {
    sid = "PullItsOwnImage"
    actions = [
      "ecr:BatchCheckLayerAvailability",
      "ecr:BatchGetImage",
      "ecr:GetDownloadUrlForLayer",
    ]
    resources = [aws_ecr_repository.this[each.key].arn]
  }

  statement {
    sid     = "WriteItsOwnLogs"
    actions = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = [
      aws_cloudwatch_log_group.service[each.key].arn,
      "${aws_cloudwatch_log_group.service[each.key].arn}:*",
    ]
  }

  dynamic "statement" {
    for_each = length(each.value) > 0 ? [each.key] : []

    content {
      sid       = "ReadItsOwnSecrets"
      actions   = ["secretsmanager:GetSecretValue"]
      resources = each.value
    }
  }
}

resource "aws_iam_role_policy" "execution" {
  for_each = local.execution_secrets
  name     = "execution"
  role     = aws_iam_role.execution[each.key].id
  policy   = data.aws_iam_policy_document.execution[each.key].json
}

resource "aws_iam_role" "agent_task" {
  name               = "claimlens-agent-task"
  description        = "What the agent may call while it runs: its spend ledger on EFS"
  assume_role_policy = data.aws_iam_policy_document.ecs_tasks_assume.json
}

data "aws_iam_policy_document" "agent_task" {
  statement {
    sid       = "UseTheLedgerThroughItsAccessPoint"
    actions   = ["elasticfilesystem:ClientMount", "elasticfilesystem:ClientWrite"]
    resources = [aws_efs_file_system.ledger.arn]

    condition {
      test     = "StringEquals"
      variable = "elasticfilesystem:AccessPointArn"
      values   = [aws_efs_access_point.ledger.arn]
    }
  }
}

resource "aws_iam_role_policy" "agent_task" {
  name   = "ledger"
  role   = aws_iam_role.agent_task.id
  policy = data.aws_iam_policy_document.agent_task.json
}

resource "aws_iam_role" "loader_task" {
  name               = "claimlens-loader-task"
  description        = "What the loader may call while it runs: the dump, the role passwords, RDS master secret"
  assume_role_policy = data.aws_iam_policy_document.ecs_tasks_assume.json
}

data "aws_iam_policy_document" "loader_task" {
  statement {
    sid       = "ReadTheDump"
    actions   = ["s3:GetObject"]
    resources = ["${aws_s3_bucket.dump.arn}/${local.dump_key}"]
  }

  # The login roles' passwords: generated by the loader, written straight here.
  statement {
    sid       = "KeepTheRolePasswords"
    actions   = ["secretsmanager:GetSecretValue", "secretsmanager:PutSecretValue"]
    resources = [for secret in aws_secretsmanager_secret.db : secret.arn]
  }

  statement {
    sid       = "ReadTheMasterPassword"
    actions   = ["secretsmanager:GetSecretValue"]
    resources = [aws_db_instance.main.master_user_secret[0].secret_arn]
  }
}

resource "aws_iam_role_policy" "loader_task" {
  name   = "loader"
  role   = aws_iam_role.loader_task.id
  policy = data.aws_iam_policy_document.loader_task.json
}

# Task definitions. x86_64, as the owner's machine builds the images.

resource "aws_ecs_task_definition" "web" {
  family                   = "claimlens-web"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = 256
  memory                   = 512
  execution_role_arn       = aws_iam_role.execution["web"].arn

  runtime_platform {
    operating_system_family = "LINUX"
    cpu_architecture        = "X86_64"
  }

  # The web's root file system is read-only, so its process cannot change its own code;
  # it writes only to /tmp, the task's own storage, gone when the task stops. AWS gives
  # such a volume root as owner and mode 0755 by default, and takes the owner and mode
  # from the image when the image declares VOLUME for the same path: the web image runs
  # as `node`, so it declares VOLUME /tmp (docs/plans/phase-7-infra.md, I23).
  volume {
    name = "tmp"
  }

  container_definitions = jsonencode([
    {
      name                   = "web"
      image                  = local.image["web"]
      essential              = true
      readonlyRootFilesystem = true
      portMappings           = [{ containerPort = 3000, protocol = "tcp" }]
      environment            = [for name, value in local.web_environment : { name = name, value = value }]
      secrets                = [for name, arn in local.web_secrets : { name = name, valueFrom = arn }]
      mountPoints            = [{ sourceVolume = "tmp", containerPath = "/tmp", readOnly = false }]
      logConfiguration       = local.log_configuration["web"]
    }
  ])
}

resource "aws_ecs_task_definition" "agent" {
  family                   = "claimlens-agent"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = 512
  memory                   = 1024
  execution_role_arn       = aws_iam_role.execution["agent"].arn
  task_role_arn            = aws_iam_role.agent_task.arn

  runtime_platform {
    operating_system_family = "LINUX"
    cpu_architecture        = "X86_64"
  }

  volume {
    name = "ledger"

    efs_volume_configuration {
      file_system_id     = aws_efs_file_system.ledger.id
      transit_encryption = "ENABLED"

      authorization_config {
        access_point_id = aws_efs_access_point.ledger.id
        iam             = "ENABLED"
      }
    }
  }

  container_definitions = jsonencode([
    {
      name             = "agent"
      image            = local.image["agent"]
      essential        = true
      portMappings     = [{ containerPort = 8100, protocol = "tcp" }]
      environment      = [for name, value in local.agent_environment : { name = name, value = value }]
      secrets          = [for name, arn in local.agent_secrets : { name = name, valueFrom = arn }]
      mountPoints      = [{ sourceVolume = "ledger", containerPath = local.ledger_mount, readOnly = false }]
      logConfiguration = local.log_configuration["agent"]
    }
  ])
}

resource "aws_ecs_task_definition" "mcp" {
  family                   = "claimlens-mcp"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = 512
  memory                   = 1024
  execution_role_arn       = aws_iam_role.execution["mcp"].arn

  runtime_platform {
    operating_system_family = "LINUX"
    cpu_architecture        = "X86_64"
  }

  container_definitions = jsonencode([
    {
      name             = "mcp"
      image            = local.image["mcp"]
      essential        = true
      portMappings     = [{ containerPort = 8000, protocol = "tcp" }]
      environment      = [for name, value in local.mcp_environment : { name = name, value = value }]
      secrets          = [for name, arn in local.mcp_secrets : { name = name, valueFrom = arn }]
      logConfiguration = local.log_configuration["mcp"]
    }
  ])
}

resource "aws_ecs_task_definition" "loader" {
  family                   = "claimlens-loader"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = 1024
  memory                   = 2048
  execution_role_arn       = aws_iam_role.execution["loader"].arn
  task_role_arn            = aws_iam_role.loader_task.arn

  runtime_platform {
    operating_system_family = "LINUX"
    cpu_architecture        = "X86_64"
  }

  container_definitions = jsonencode([
    {
      name             = "loader"
      image            = local.image["loader"]
      essential        = true
      environment      = [for name, value in local.loader_environment : { name = name, value = value }]
      logConfiguration = local.log_configuration["loader"]
    }
  ])
}

# Services: web, agent and mcp. Each task gets a public address to reach AWS's APIs and
# OpenAI without a NAT gateway; its security group admits only the hop before it.

resource "aws_ecs_service" "web" {
  name                              = "web"
  cluster                           = aws_ecs_cluster.main.id
  task_definition                   = aws_ecs_task_definition.web.arn
  launch_type                       = "FARGATE"
  desired_count                     = var.services_enabled ? 1 : 0
  health_check_grace_period_seconds = 60

  network_configuration {
    subnets          = aws_subnet.public[*].id
    security_groups  = [aws_security_group.web.id]
    assign_public_ip = true
  }

  load_balancer {
    target_group_arn = aws_lb_target_group.web.arn
    container_name   = "web"
    container_port   = 3000
  }

  deployment_circuit_breaker {
    enable   = true
    rollback = false
  }

  depends_on = [aws_lb_listener_rule.web]
}

resource "aws_ecs_service" "agent" {
  name                               = "agent"
  cluster                            = aws_ecs_cluster.main.id
  task_definition                    = aws_ecs_task_definition.agent.arn
  launch_type                        = "FARGATE"
  desired_count                      = var.services_enabled ? 1 : 0
  deployment_minimum_healthy_percent = 0
  deployment_maximum_percent         = 100

  network_configuration {
    subnets          = aws_subnet.public[*].id
    security_groups  = [aws_security_group.agent.id]
    assign_public_ip = true
  }

  service_registries {
    registry_arn = aws_service_discovery_service.agent.arn
  }

  deployment_circuit_breaker {
    enable   = true
    rollback = false
  }

  depends_on = [aws_efs_mount_target.ledger, aws_efs_file_system_policy.ledger]
}

resource "aws_ecs_service" "mcp" {
  name                               = "mcp"
  cluster                            = aws_ecs_cluster.main.id
  task_definition                    = aws_ecs_task_definition.mcp.arn
  launch_type                        = "FARGATE"
  desired_count                      = var.services_enabled ? 1 : 0
  deployment_minimum_healthy_percent = 0
  deployment_maximum_percent         = 100

  network_configuration {
    subnets          = aws_subnet.public[*].id
    security_groups  = [aws_security_group.mcp.id]
    assign_public_ip = true
  }

  service_registries {
    registry_arn = aws_service_discovery_service.mcp.arn
  }

  deployment_circuit_breaker {
    enable   = true
    rollback = false
  }
}
