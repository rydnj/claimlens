# ClaimLens on AWS (docs/plans/phase-7.md, section 4; the runbook is docs/DEPLOY.md):
#
#   Browser --HTTPS--> CloudFront --HTTP + secret header--> load balancer (CloudFront only)
#     --> web (Next.js) --> agent API --> MCP server --> RDS PostgreSQL
#
# ECS Fargate tasks sit in public subnets, each behind a security group that admits only
# the hop before it; the database sits in private subnets with no route out. Cognito's
# hosted page logs users in. Every secret lives in Secrets Manager, and Terraform's state
# holds none but CloudFront's header.

terraform {
  required_version = ">= 1.10"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
    http = {
      source  = "hashicorp/http"
      version = "~> 3.4"
    }
    random = {
      source  = "hashicorp/random"
      version = "~> 3.6"
    }
  }

  # The settings are in backend.hcl, and the bucket comes from the bootstrap.
  backend "s3" {}
}

provider "aws" {
  region = local.region

  default_tags {
    tags = {
      Project   = "claimlens"
      ManagedBy = "terraform"
    }
  }
}

data "aws_caller_identity" "current" {}

# Two zones. use1-az3 is left out: it lacks capacity for some instance types.
data "aws_availability_zones" "available" {
  state            = "available"
  exclude_zone_ids = ["use1-az3"]
}

locals {
  region     = "us-east-1"
  account_id = data.aws_caller_identity.current.account_id
  zones      = slice(data.aws_availability_zones.available.names, 0, 2)
  vpc_cidr   = "10.40.0.0/16"
  db_name    = "claimlens"

  # The four images, each with its repository and its log group.
  services = ["web", "agent", "mcp", "loader"]
}
