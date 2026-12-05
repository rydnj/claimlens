# The load balancer (docs/plans/phase-7.md, architecture). Two locks keep everyone but
# this stack's CloudFront out:
#
# - its security group admits CloudFront's origin-facing addresses only (network.tf);
# - CloudFront serves other customers from the same addresses, so the listener answers
#   403 unless the request carries a secret header that only this distribution sends.
#
# There is no domain, so no certificate here: CloudFront ends HTTPS (cdn.tf) and talks
# to this listener over HTTP.

# The header's value: random, made by Terraform, and the one secret Terraform's state
# holds. Lower-case letters and digits only: the listener's rule reads * and ? as
# wildcards, and compares without regard to case, so capitals would add nothing.
resource "random_password" "origin_header" {
  length  = 64
  special = false
  upper   = false
}

resource "aws_lb" "web" {
  name                       = "claimlens"
  load_balancer_type         = "application"
  internal                   = false
  subnets                    = aws_subnet.public[*].id
  security_groups            = [aws_security_group.alb.id]
  drop_invalid_header_fields = true
  enable_deletion_protection = false
  # Longer than CloudFront's 60 s wait for an answer (cdn.tf).
  idle_timeout = 75
}

resource "aws_lb_target_group" "web" {
  name                 = "claimlens-web"
  port                 = 3000
  protocol             = "HTTP"
  target_type          = "ip"
  vpc_id               = aws_vpc.main.id
  deregistration_delay = 30

  health_check {
    path                = "/api/healthz"
    matcher             = "200"
    interval            = 15
    timeout             = 5
    healthy_threshold   = 2
    unhealthy_threshold = 3
  }
}

resource "aws_lb_listener" "http" {
  load_balancer_arn = aws_lb.web.arn
  port              = 80
  protocol          = "HTTP"

  default_action {
    type = "fixed-response"

    fixed_response {
      content_type = "text/plain"
      message_body = "Forbidden"
      status_code  = "403"
    }
  }
}

resource "aws_lb_listener_rule" "web" {
  listener_arn = aws_lb_listener.http.arn
  priority     = 1

  condition {
    http_header {
      http_header_name = "X-Origin-Verify"
      values           = [random_password.origin_header.result]
    }
  }

  action {
    type             = "forward"
    target_group_arn = aws_lb_target_group.web.arn
  }
}
