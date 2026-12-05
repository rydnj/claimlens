# The agent's spend ledger (POLICY.md section 12; docs/plans/phase-7.md, architecture),
# on EFS so that a restarted agent keeps counting toward the caps. Encrypted at rest and
# in transit. Three locks: the security group admits the agent alone; this file
# system's policy admits only the agent's task role, through the access point; and the
# access point pins the folder and the owner of every file.

resource "aws_efs_file_system" "ledger" {
  encrypted = true

  tags = {
    Name = "claimlens-ledger"
  }
}

resource "aws_efs_mount_target" "ledger" {
  count           = 2
  file_system_id  = aws_efs_file_system.ledger.id
  subnet_id       = aws_subnet.public[count.index].id
  security_groups = [aws_security_group.efs.id]
}

# Whatever user the agent's container runs as, EFS acts as uid and gid 10001, inside
# /ledger, which it makes on first use for that owner alone.
resource "aws_efs_access_point" "ledger" {
  file_system_id = aws_efs_file_system.ledger.id

  posix_user {
    uid = 10001
    gid = 10001
  }

  root_directory {
    path = "/ledger"

    creation_info {
      owner_uid   = 10001
      owner_gid   = 10001
      permissions = "0700"
    }
  }

  tags = {
    Name = "claimlens-ledger"
  }
}

data "aws_iam_policy_document" "ledger" {
  statement {
    sid       = "TheAgentThroughTheAccessPoint"
    actions   = ["elasticfilesystem:ClientMount", "elasticfilesystem:ClientWrite"]
    resources = [aws_efs_file_system.ledger.arn]

    principals {
      type        = "AWS"
      identifiers = [aws_iam_role.agent_task.arn]
    }

    condition {
      test     = "StringEquals"
      variable = "elasticfilesystem:AccessPointArn"
      values   = [aws_efs_access_point.ledger.arn]
    }
  }

  statement {
    sid       = "TlsOnly"
    effect    = "Deny"
    actions   = ["*"]
    resources = [aws_efs_file_system.ledger.arn]

    principals {
      type        = "AWS"
      identifiers = ["*"]
    }

    condition {
      test     = "Bool"
      variable = "aws:SecureTransport"
      values   = ["false"]
    }
  }
}

resource "aws_efs_file_system_policy" "ledger" {
  file_system_id = aws_efs_file_system.ledger.id
  policy         = data.aws_iam_policy_document.ledger.json
}
