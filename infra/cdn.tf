# CloudFront: the site's HTTPS front door, on its own address and default certificate
# (the owner's answer of 2026-12-04: no domain to buy).
#
# - Viewers on HTTP are redirected to HTTPS, and every answer carries HSTS.
# - Only the web app's static files (/_next/static/) are cached: Next.js names each by
#   its content, so they are the same for every viewer. Every other answer is per user
#   and never cached.
# - Requests reach the load balancer over HTTP with the secret header (alb.tf), and
#   CloudFront waits up to 60 s for an answer; the agent (55 s) and the web's call to it
#   (58 s) give up before that.
# - The origin gets every viewer header but Host, plus CloudFront's own viewer headers,
#   CloudFront-Viewer-Address among them: the web takes the viewer's address from it,
#   as no viewer can set it (docs/plans/phase-7.md, section 1).

data "aws_cloudfront_cache_policy" "disabled" {
  name = "Managed-CachingDisabled"
}

data "aws_cloudfront_cache_policy" "optimized" {
  name = "Managed-CachingOptimized"
}

data "aws_cloudfront_origin_request_policy" "all_viewer_except_host" {
  name = "Managed-AllViewerExceptHostHeader"
}

resource "aws_cloudfront_response_headers_policy" "hsts" {
  name    = "claimlens-hsts"
  comment = "HTTPS only, for a year"

  security_headers_config {
    strict_transport_security {
      access_control_max_age_sec = 31536000
      include_subdomains         = false
      preload                    = false
      override                   = true
    }
  }
}

resource "aws_cloudfront_distribution" "web" {
  enabled         = true
  is_ipv6_enabled = true
  comment         = "ClaimLens"
  price_class     = "PriceClass_100"

  origin {
    origin_id   = "load-balancer"
    domain_name = aws_lb.web.dns_name

    custom_origin_config {
      http_port                = 80
      https_port               = 443
      origin_protocol_policy   = "http-only"
      origin_ssl_protocols     = ["TLSv1.2"]
      origin_read_timeout      = 60
      origin_keepalive_timeout = 5
    }

    custom_header {
      name  = "X-Origin-Verify"
      value = random_password.origin_header.result
    }
  }

  default_cache_behavior {
    target_origin_id           = "load-balancer"
    viewer_protocol_policy     = "redirect-to-https"
    allowed_methods            = ["DELETE", "GET", "HEAD", "OPTIONS", "PATCH", "POST", "PUT"]
    cached_methods             = ["GET", "HEAD"]
    cache_policy_id            = data.aws_cloudfront_cache_policy.disabled.id
    origin_request_policy_id   = data.aws_cloudfront_origin_request_policy.all_viewer_except_host.id
    response_headers_policy_id = aws_cloudfront_response_headers_policy.hsts.id
  }

  # No origin request policy here: the origin gets only what the cache key holds (the
  # path and the accepted encoding), never a viewer's cookie, so nothing it answers on
  # this path can be one user's.
  ordered_cache_behavior {
    path_pattern               = "/_next/static/*"
    target_origin_id           = "load-balancer"
    viewer_protocol_policy     = "redirect-to-https"
    allowed_methods            = ["GET", "HEAD"]
    cached_methods             = ["GET", "HEAD"]
    compress                   = true
    cache_policy_id            = data.aws_cloudfront_cache_policy.optimized.id
    response_headers_policy_id = aws_cloudfront_response_headers_policy.hsts.id
  }

  restrictions {
    geo_restriction {
      restriction_type = "none"
    }
  }

  viewer_certificate {
    cloudfront_default_certificate = true
  }
}

locals {
  app_url = "https://${aws_cloudfront_distribution.web.domain_name}"
}
