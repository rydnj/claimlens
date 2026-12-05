# The database dump's bucket (docs/plans/phase-7.md, section 5). The owner uploads the
# dump (scripts/aws/load_database.py) and the loader task reads it. Private, encrypted,
# reachable over TLS only; destroy empties and deletes it.

locals {
  dump_key = "claimlens.dump"
}

resource "aws_s3_bucket" "dump" {
  bucket_prefix = "claimlens-dump-"
  force_destroy = true
}

resource "aws_s3_bucket_public_access_block" "dump" {
  bucket                  = aws_s3_bucket.dump.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_server_side_encryption_configuration" "dump" {
  bucket = aws_s3_bucket.dump.id

  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

data "aws_iam_policy_document" "dump_bucket" {
  statement {
    sid       = "TlsOnly"
    effect    = "Deny"
    actions   = ["s3:*"]
    resources = [aws_s3_bucket.dump.arn, "${aws_s3_bucket.dump.arn}/*"]

    principals {
      type        = "*"
      identifiers = ["*"]
    }

    condition {
      test     = "Bool"
      variable = "aws:SecureTransport"
      values   = ["false"]
    }
  }
}

resource "aws_s3_bucket_policy" "dump" {
  bucket = aws_s3_bucket.dump.id
  policy = data.aws_iam_policy_document.dump_bucket.json

  depends_on = [aws_s3_bucket_public_access_block.dump]
}
