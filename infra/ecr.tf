# One repository per image (the contract's Images): web, agent, mcp and loader. Each
# image is scanned for known vulnerabilities on push; tags are immutable, so a tag (a git
# commit) always names one build; destroy deletes the repositories with their images.
resource "aws_ecr_repository" "this" {
  for_each             = toset(local.services)
  name                 = "claimlens/${each.key}"
  image_tag_mutability = "IMMUTABLE"
  force_delete         = true

  image_scanning_configuration {
    scan_on_push = true
  }
}
