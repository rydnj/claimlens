# The network: one VPC across two zones (docs/plans/phase-7.md, architecture).
#
# - Public subnets hold the load balancer and the ECS tasks. Each task has a public
#   address, so it pulls its image, reads its secrets and writes its logs without a NAT
#   gateway, which bills by the hour even when idle (SPEC). Security groups keep every
#   task but the web unreachable, and the web reachable from the load balancer only.
# - Private subnets hold the database alone. Their route table has no route out.

resource "aws_vpc" "main" {
  cidr_block           = local.vpc_cidr
  enable_dns_support   = true
  enable_dns_hostnames = true

  tags = {
    Name = "claimlens"
  }
}

resource "aws_internet_gateway" "main" {
  vpc_id = aws_vpc.main.id

  tags = {
    Name = "claimlens"
  }
}

resource "aws_subnet" "public" {
  count             = 2
  vpc_id            = aws_vpc.main.id
  availability_zone = local.zones[count.index]
  cidr_block        = cidrsubnet(local.vpc_cidr, 8, count.index)

  tags = {
    Name = "claimlens-public-${count.index}"
  }
}

resource "aws_subnet" "private" {
  count             = 2
  vpc_id            = aws_vpc.main.id
  availability_zone = local.zones[count.index]
  cidr_block        = cidrsubnet(local.vpc_cidr, 8, count.index + 10)

  tags = {
    Name = "claimlens-private-${count.index}"
  }
}

resource "aws_route_table" "public" {
  vpc_id = aws_vpc.main.id

  tags = {
    Name = "claimlens-public"
  }
}

resource "aws_route" "internet" {
  route_table_id         = aws_route_table.public.id
  destination_cidr_block = "0.0.0.0/0"
  gateway_id             = aws_internet_gateway.main.id
}

resource "aws_route_table_association" "public" {
  count          = 2
  subnet_id      = aws_subnet.public[count.index].id
  route_table_id = aws_route_table.public.id
}

# The database's route table: the VPC's own local route alone.
resource "aws_route_table" "private" {
  vpc_id = aws_vpc.main.id

  tags = {
    Name = "claimlens-private"
  }
}

resource "aws_route_table_association" "private" {
  count          = 2
  subnet_id      = aws_subnet.private[count.index].id
  route_table_id = aws_route_table.private.id
}

# Image layers come from S3; this endpoint keeps that traffic inside AWS, at no charge.
# It serves the public subnets only.
resource "aws_vpc_endpoint" "s3" {
  vpc_id            = aws_vpc.main.id
  service_name      = "com.amazonaws.${local.region}.s3"
  vpc_endpoint_type = "Gateway"
  route_table_ids   = [aws_route_table.public.id]

  tags = {
    Name = "claimlens-s3"
  }
}

# The VPC's default group lets its members reach each other. Adopted here with no rules,
# it is emptied, so nothing can use it.
resource "aws_default_security_group" "default" {
  vpc_id = aws_vpc.main.id
}

# Security groups, one hop each. Each group admits only the hop before it, and leaves
# only for its next hop and, for the tasks, 443: images, secrets, logs, Cognito and
# OpenAI. Every rule is its own resource, so none hides inline.

data "aws_ec2_managed_prefix_list" "cloudfront" {
  name = "com.amazonaws.global.cloudfront.origin-facing"
}

resource "aws_security_group" "alb" {
  name        = "claimlens-alb"
  description = "Load balancer: HTTP from CloudFront only, out to the web tasks"
  vpc_id      = aws_vpc.main.id
}

resource "aws_security_group" "web" {
  name        = "claimlens-web"
  description = "Web tasks: from the load balancer, out to the agent and 443"
  vpc_id      = aws_vpc.main.id
}

resource "aws_security_group" "agent" {
  name        = "claimlens-agent"
  description = "Agent tasks: from the web, out to the MCP server, the database, EFS and 443"
  vpc_id      = aws_vpc.main.id
}

resource "aws_security_group" "mcp" {
  name        = "claimlens-mcp"
  description = "MCP server tasks: from the agent, out to the database and 443"
  vpc_id      = aws_vpc.main.id
}

resource "aws_security_group" "loader" {
  name        = "claimlens-loader"
  description = "The one-off loader task: nothing in, out to the database and 443"
  vpc_id      = aws_vpc.main.id
}

resource "aws_security_group" "rds" {
  name        = "claimlens-rds"
  description = "Database: PostgreSQL from the MCP server, the agent and the loader only"
  vpc_id      = aws_vpc.main.id
}

resource "aws_security_group" "efs" {
  name        = "claimlens-efs"
  description = "Spend ledger file system: NFS from the agent only"
  vpc_id      = aws_vpc.main.id
}

# The load balancer

resource "aws_vpc_security_group_ingress_rule" "alb_from_cloudfront" {
  security_group_id = aws_security_group.alb.id
  description       = "HTTP from CloudFront origin-facing addresses"
  prefix_list_id    = data.aws_ec2_managed_prefix_list.cloudfront.id
  ip_protocol       = "tcp"
  from_port         = 80
  to_port           = 80
}

resource "aws_vpc_security_group_egress_rule" "alb_to_web" {
  security_group_id            = aws_security_group.alb.id
  description                  = "To the web tasks"
  referenced_security_group_id = aws_security_group.web.id
  ip_protocol                  = "tcp"
  from_port                    = 3000
  to_port                      = 3000
}

# The web

resource "aws_vpc_security_group_ingress_rule" "web_from_alb" {
  security_group_id            = aws_security_group.web.id
  description                  = "From the load balancer"
  referenced_security_group_id = aws_security_group.alb.id
  ip_protocol                  = "tcp"
  from_port                    = 3000
  to_port                      = 3000
}

resource "aws_vpc_security_group_egress_rule" "web_to_agent" {
  security_group_id            = aws_security_group.web.id
  description                  = "To the agent API"
  referenced_security_group_id = aws_security_group.agent.id
  ip_protocol                  = "tcp"
  from_port                    = 8100
  to_port                      = 8100
}

resource "aws_vpc_security_group_egress_rule" "web_https" {
  security_group_id = aws_security_group.web.id
  description       = "HTTPS: image, secrets, logs, Cognito"
  cidr_ipv4         = "0.0.0.0/0"
  ip_protocol       = "tcp"
  from_port         = 443
  to_port           = 443
}

# The agent

resource "aws_vpc_security_group_ingress_rule" "agent_from_web" {
  security_group_id            = aws_security_group.agent.id
  description                  = "From the web"
  referenced_security_group_id = aws_security_group.web.id
  ip_protocol                  = "tcp"
  from_port                    = 8100
  to_port                      = 8100
}

resource "aws_vpc_security_group_egress_rule" "agent_to_mcp" {
  security_group_id            = aws_security_group.agent.id
  description                  = "To the MCP server"
  referenced_security_group_id = aws_security_group.mcp.id
  ip_protocol                  = "tcp"
  from_port                    = 8000
  to_port                      = 8000
}

resource "aws_vpc_security_group_egress_rule" "agent_to_rds" {
  security_group_id            = aws_security_group.agent.id
  description                  = "To the database: the question log"
  referenced_security_group_id = aws_security_group.rds.id
  ip_protocol                  = "tcp"
  from_port                    = 5432
  to_port                      = 5432
}

resource "aws_vpc_security_group_egress_rule" "agent_to_efs" {
  security_group_id            = aws_security_group.agent.id
  description                  = "To the spend ledger on EFS"
  referenced_security_group_id = aws_security_group.efs.id
  ip_protocol                  = "tcp"
  from_port                    = 2049
  to_port                      = 2049
}

resource "aws_vpc_security_group_egress_rule" "agent_https" {
  security_group_id = aws_security_group.agent.id
  description       = "HTTPS: image, secrets, logs, OpenAI"
  cidr_ipv4         = "0.0.0.0/0"
  ip_protocol       = "tcp"
  from_port         = 443
  to_port           = 443
}

# The MCP server

resource "aws_vpc_security_group_ingress_rule" "mcp_from_agent" {
  security_group_id            = aws_security_group.mcp.id
  description                  = "From the agent"
  referenced_security_group_id = aws_security_group.agent.id
  ip_protocol                  = "tcp"
  from_port                    = 8000
  to_port                      = 8000
}

resource "aws_vpc_security_group_egress_rule" "mcp_to_rds" {
  security_group_id            = aws_security_group.mcp.id
  description                  = "To the database"
  referenced_security_group_id = aws_security_group.rds.id
  ip_protocol                  = "tcp"
  from_port                    = 5432
  to_port                      = 5432
}

resource "aws_vpc_security_group_egress_rule" "mcp_https" {
  security_group_id = aws_security_group.mcp.id
  description       = "HTTPS: image, secrets, logs"
  cidr_ipv4         = "0.0.0.0/0"
  ip_protocol       = "tcp"
  from_port         = 443
  to_port           = 443
}

# The loader

resource "aws_vpc_security_group_egress_rule" "loader_to_rds" {
  security_group_id            = aws_security_group.loader.id
  description                  = "To the database"
  referenced_security_group_id = aws_security_group.rds.id
  ip_protocol                  = "tcp"
  from_port                    = 5432
  to_port                      = 5432
}

resource "aws_vpc_security_group_egress_rule" "loader_https" {
  security_group_id = aws_security_group.loader.id
  description       = "HTTPS: image, the dump in S3, secrets, logs"
  cidr_ipv4         = "0.0.0.0/0"
  ip_protocol       = "tcp"
  from_port         = 443
  to_port           = 443
}

# The database and the ledger: in only, from the groups that use them.

resource "aws_vpc_security_group_ingress_rule" "rds_from_mcp" {
  security_group_id            = aws_security_group.rds.id
  description                  = "PostgreSQL from the MCP server"
  referenced_security_group_id = aws_security_group.mcp.id
  ip_protocol                  = "tcp"
  from_port                    = 5432
  to_port                      = 5432
}

resource "aws_vpc_security_group_ingress_rule" "rds_from_agent" {
  security_group_id            = aws_security_group.rds.id
  description                  = "PostgreSQL from the agent: its question log"
  referenced_security_group_id = aws_security_group.agent.id
  ip_protocol                  = "tcp"
  from_port                    = 5432
  to_port                      = 5432
}

resource "aws_vpc_security_group_ingress_rule" "rds_from_loader" {
  security_group_id            = aws_security_group.rds.id
  description                  = "PostgreSQL from the one-off loader"
  referenced_security_group_id = aws_security_group.loader.id
  ip_protocol                  = "tcp"
  from_port                    = 5432
  to_port                      = 5432
}

resource "aws_vpc_security_group_ingress_rule" "efs_from_agent" {
  security_group_id            = aws_security_group.efs.id
  description                  = "NFS from the agent"
  referenced_security_group_id = aws_security_group.agent.id
  ip_protocol                  = "tcp"
  from_port                    = 2049
  to_port                      = 2049
}
