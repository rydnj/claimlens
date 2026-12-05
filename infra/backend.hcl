# The stack's backend settings, for `terraform init -backend-config=backend.hcl`.
# The bucket is the bootstrap's output `state_bucket`. Its name holds the AWS account's
# number, so it is passed on the command line rather than kept in this public file
# (docs/DEPLOY.md, step 2).
key          = "claimlens/terraform.tfstate"
region       = "us-east-1"
use_lockfile = true
encrypt      = true
