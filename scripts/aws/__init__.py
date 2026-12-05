"""The owner's deploy scripts (docs/DEPLOY.md), run by hand from the repository's root:

    uv run python -m scripts.aws.push_images      # build and push the images
    uv run python -m scripts.aws.upload_secrets   # the app's three secrets
    uv run python -m scripts.aws.load_database    # upload the dump, run the loader
    uv run python -m scripts.aws.demo_users       # one demo user per role

Standard library only: each calls git, terraform, the AWS CLI or docker through
subprocess, prints what it will change and asks y/N first. A secret never goes on a
command line or to the terminal: the AWS CLI reads it from a temporary file only its
owner can open (`--cli-input-json file://...`), and docker reads it on stdin. The demo
users' passwords are the one exception, printed once on purpose.
"""
