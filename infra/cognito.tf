# The hosted login (D202; docs/plans/phase-7.md, architecture):
#
# - a user pool where only an administrator creates users (scripts/aws/demo_users.py
#   makes one per role, and sets the passwords; Terraform never does);
# - Cognito's hosted page, on a prefix domain;
# - the claimlens/query scope the agent and the MCP server require;
# - the web's public app client: code flow with PKCE, so no client secret;
# - a group per role. The services take the role from the access token's
#   cognito:groups, and refuse a token with none or more than one.

resource "aws_cognito_user_pool" "main" {
  name                = "claimlens"
  deletion_protection = "INACTIVE"
  # The demo logins are shared with whoever tries the site, so no second factor.
  mfa_configuration = "OFF"

  admin_create_user_config {
    allow_admin_create_user_only = true
  }

  username_configuration {
    case_sensitive = false
  }

  password_policy {
    minimum_length                   = 16
    require_lowercase                = true
    require_uppercase                = true
    require_numbers                  = true
    require_symbols                  = false
    temporary_password_validity_days = 1
  }

  account_recovery_setting {
    recovery_mechanism {
      name     = "admin_only"
      priority = 1
    }
  }
}

# Prefix domains are global: a random suffix keeps this one free.
resource "random_id" "domain" {
  byte_length = 4
}

# Version 1 is the classic hosted page, which needs no branding resource.
resource "aws_cognito_user_pool_domain" "main" {
  domain                = "claimlens-${random_id.domain.hex}"
  user_pool_id          = aws_cognito_user_pool.main.id
  managed_login_version = 1
}

resource "aws_cognito_resource_server" "claimlens" {
  identifier   = "claimlens"
  name         = "ClaimLens"
  user_pool_id = aws_cognito_user_pool.main.id

  scope {
    scope_name        = "query"
    scope_description = "Ask ClaimLens questions"
  }
}

resource "aws_cognito_user_pool_client" "web" {
  name         = "claimlens-web"
  user_pool_id = aws_cognito_user_pool.main.id

  # Public: the web always sends a PKCE challenge, and there is no secret to keep.
  generate_secret                      = false
  allowed_oauth_flows_user_pool_client = true
  allowed_oauth_flows                  = ["code"]
  allowed_oauth_scopes                 = concat(["openid"], aws_cognito_resource_server.claimlens.scope_identifiers)
  supported_identity_providers         = ["COGNITO"]
  callback_urls                        = ["${local.app_url}/api/auth/callback"]
  logout_urls                          = ["${local.app_url}/"]
  explicit_auth_flows                  = ["ALLOW_REFRESH_TOKEN_AUTH", "ALLOW_USER_SRP_AUTH"]
  prevent_user_existence_errors        = "ENABLED"
  enable_token_revocation              = true

  access_token_validity  = 60
  id_token_validity      = 60
  refresh_token_validity = 60

  token_validity_units {
    access_token  = "minutes"
    id_token      = "minutes"
    refresh_token = "minutes"
  }
}

resource "aws_cognito_user_group" "role" {
  for_each     = toset(["sales", "supervisor", "analyst"])
  name         = each.key
  description  = "The ClaimLens ${each.key} role"
  user_pool_id = aws_cognito_user_pool.main.id
}

# The pool's signing keys, read at apply and given to the agent and the MCP server as
# CL_JWKS_JSON: neither service fetches keys at run time (docs/plans/phase-7.md, 1).
data "http" "jwks" {
  url = "${local.issuer_url}/.well-known/jwks.json"

  request_headers = {
    Accept = "application/json"
  }

  retry {
    attempts     = 5
    min_delay_ms = 2000
  }

  lifecycle {
    postcondition {
      condition     = self.status_code == 200 && can(jsondecode(self.response_body).keys)
      error_message = "Cognito's key set did not load."
    }
  }
}

locals {
  issuer_url         = "https://${aws_cognito_user_pool.main.endpoint}"
  cognito_domain_url = "https://${aws_cognito_user_pool_domain.main.domain}.auth.${local.region}.amazoncognito.com"
}
