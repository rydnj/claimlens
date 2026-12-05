# The claims database: the smallest RDS PostgreSQL 17 instance (SPEC), in the private
# subnets, not public, encrypted, reachable from three security groups only
# (network.tf). The loader restores the locally built database into it
# (docs/plans/phase-7.md, section 5). Destroy leaves nothing: no backups, no final
# snapshot, no protection against deletion.

locals {
  db_identifier = "claimlens"
}

resource "aws_db_subnet_group" "main" {
  name       = "claimlens"
  subnet_ids = aws_subnet.private[*].id
}

# The settings RDS keeps out of the master user's reach.
resource "aws_db_parameter_group" "main" {
  name   = "claimlens-postgres17"
  family = "postgres17"

  # Every client must use TLS; the services connect with sslmode=require.
  parameter {
    name  = "rds.force_ssl"
    value = "1"
  }

  # A session's temporary files may not pass 1 GB (the value is in kB). The local build
  # sets this per user role (db/sql/50_roles_grants.sql), but only a superuser may, and
  # RDS makes no one superuser, so here it holds for every session.
  parameter {
    name  = "temp_file_limit"
    value = "1048576"
  }

  # Statements slower than this are logged with their text; -1 logs none.
  parameter {
    name  = "log_min_duration_statement"
    value = tostring(var.db_log_min_duration_ms)
  }
}

resource "aws_db_instance" "main" {
  identifier     = local.db_identifier
  engine         = "postgres"
  engine_version = "17"
  instance_class = "db.t4g.micro"

  allocated_storage = 20
  storage_type      = "gp3"
  storage_encrypted = true

  db_name  = local.db_name
  username = "claimlens_admin"
  # RDS makes the master password and keeps it in its own Secrets Manager secret, so it
  # never passes through Terraform or its state. Only the loader's task role reads it.
  manage_master_user_password = true

  db_subnet_group_name   = aws_db_subnet_group.main.name
  vpc_security_group_ids = [aws_security_group.rds.id]
  parameter_group_name   = aws_db_parameter_group.main.name
  publicly_accessible    = false
  multi_az               = false

  # The PostgreSQL log goes to CloudWatch (logs.tf), for following a request into the
  # database (docs/DEPLOY.md).
  enabled_cloudwatch_logs_exports = ["postgresql"]

  backup_retention_period  = 0
  delete_automated_backups = true
  skip_final_snapshot      = true
  deletion_protection      = false

  apply_immediately          = true
  auto_minor_version_upgrade = true

  depends_on = [aws_cloudwatch_log_group.database]
}
