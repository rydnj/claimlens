"""The AWS stack (infra/) and its bootstrap (infra/bootstrap/), read from the HCL.

Terraform is not run here: the owner applies it (docs/DEPLOY.md). python-hcl2 parses
each .tf file, and these tests check what the plan (docs/plans/phase-7.md, section 4) and
SPEC ask of the resources as written:

- the database is private and encrypted, and reachable from the MCP server, the agent
  and the loader only; each security group admits the one hop before it and leaves on
  443 and its next hop;
- the load balancer admits CloudFront's origin-facing addresses only, and forwards only
  requests that carry CloudFront's secret header;
- no NAT gateway; logs kept 7 days; secrets deleted at once on destroy; images scanned
  on push, with immutable tags;
- no Cognito user and no secret value in any file, and no secret in state but
  CloudFront's header;
- CloudFront caches the web app's static files only: every other answer is per user;
- the services get the contract's settings and secrets, each execution role reads its
  own service's secrets only, and only the agent and the loader have task roles;
- the web runs on a read-only root file system, and the dev issuer is never deployed;
- the bootstrap's state bucket is versioned, encrypted and private, and its CI role is
  trusted by this repository's pull requests and main only, and can only read.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from functools import cache
from pathlib import Path
from typing import Any

import hcl2
from hcl2.utils import SerializationOptions

from scripts.aws import push_images

ROOT = Path(__file__).resolve().parents[2]
INFRA = ROOT / "infra"
BOOTSTRAP = INFRA / "bootstrap"
# The plan's table (section 4), and the three files every Terraform root has.
STACK_FILES = (
    "main.tf",
    "variables.tf",
    "outputs.tf",
    "network.tf",
    "ecr.tf",
    "ecs.tf",
    "alb.tf",
    "cdn.tf",
    "rds.tf",
    "cognito.tf",
    "secrets.tf",
    "s3.tf",
    "efs.tf",
    "logs.tf",
)
OPTIONS = SerializationOptions(with_comments=False, explicit_blocks=False, strip_string_quotes=True)
GROUP_REF = re.compile(r"^\$\{aws_security_group\.(\w+)\.id\}$")
CLOUDFRONT = "prefix:${data.aws_ec2_managed_prefix_list.cloudfront.id}"
ANYWHERE = "0.0.0.0/0"
# In a task, a service listens on its network interface; its security group guards it.
ALL_INTERFACES = "0.0.0.0"  # noqa: S104 - the value the tasks are checked for
MCP_URL = "http://mcp.claimlens.internal:8000/mcp"
LOGIN_ROLES = [
    "cl_sales",
    "cl_supervisor",
    "cl_analyst",
    "cl_audit_writer",
    "cl_policy_reader",
    "cl_question_writer",
]

# One hop each (docs/plans/phase-7.md, architecture): {group: {(peer, port)}}, where a
# peer is another group, a CIDR, or a prefix list.
INGRESS = {
    "alb": {(CLOUDFRONT, 80)},
    "web": {("alb", 3000)},
    "agent": {("web", 8100)},
    "mcp": {("agent", 8000)},
    "rds": {("mcp", 5432), ("agent", 5432), ("loader", 5432)},
    "efs": {("agent", 2049)},
}
EGRESS = {
    "alb": {("web", 3000)},
    "web": {("agent", 8100), (ANYWHERE, 443)},
    "agent": {("mcp", 8000), ("rds", 5432), ("efs", 2049), (ANYWHERE, 443)},
    "mcp": {("rds", 5432), (ANYWHERE, 443)},
    "loader": {("rds", 5432), (ANYWHERE, 443)},
}

SHARED_SETTINGS = {
    "CL_AUTH_MODE",
    "CL_ISSUER_URL",
    "CL_CLIENT_ID",
    "CL_REQUIRED_SCOPE",
    "CL_ROLE_CLAIM",
    "CL_JWKS_JSON",
    "CL_TRUSTED_PROXIES",
    "CL_MCP_RESOURCE_URL",
    "DB_HOST",
    "DB_PORT",
    "DB_NAME",
    "DB_SSLMODE",
}
MCP_SETTINGS = SHARED_SETTINGS | {"CL_MCP_HOST", "CL_MCP_PORT"}
AGENT_SETTINGS = SHARED_SETTINGS | {
    "CL_AGENT_MCP_URL",
    "CL_AGENT_HOST",
    "CL_AGENT_PORT",
    "CL_LLM_LEDGER_PATH",
    "CL_LLM_CACHE",
    "CL_TRACE_PATH",
    "CL_LLM_SPENT_BEFORE",
    # The agent's own time limit, below CloudFront's wait (docs/plans/phase-7.md).
    "CL_AGENT_TIMEOUT_S",
}
CLOUDFRONT_WAIT_S = 60
# The web's own wait for the agent's answer (web/, phase 7).
WEB_WAIT_S = 58
# The contract's web settings, and Next.js's own two (its server binds to HOSTNAME:PORT).
WEB_SETTINGS = {
    "AUTH_MODE",
    "APP_URL",
    "COGNITO_ISSUER",
    "COGNITO_CLIENT_ID",
    "COGNITO_DOMAIN",
    "AGENT_URL",
    "PORT",
    "HOSTNAME",
}
LOADER_SETTINGS = {
    "DB_HOST",
    "DB_NAME",
    "MASTER_SECRET_ARN",
    "DUMP_URI",
    "ROLE_SECRET_PREFIX",
    "AWS_REGION",
}
# Each service's secrets (the contract's names): environment variable -> secret.
SECRETS = {
    "web": {"SESSION_SECRET": 'app["session"]'},
    "agent": {
        "OPENAI_API_KEY": 'app["openai"]',
        "CL_QUESTION_WRITER_PASSWORD": 'db["cl_question_writer"]',
    },
    "mcp": {
        "CL_FINGERPRINT_KEY": 'app["fingerprint"]',
        "CL_SALES_PASSWORD": 'db["cl_sales"]',
        "CL_SUPERVISOR_PASSWORD": 'db["cl_supervisor"]',
        "CL_ANALYST_PASSWORD": 'db["cl_analyst"]',
        "CL_AUDIT_WRITER_PASSWORD": 'db["cl_audit_writer"]',
        "CL_POLICY_READER_PASSWORD": 'db["cl_policy_reader"]',
    },
}

# What a committed file must never hold: an OpenAI key, an AWS access key, a private key,
# or a long hex secret such as scripts/init_env.py makes.
SECRET_SHAPES = (
    re.compile(r"sk-[A-Za-z0-9_-]{16,}"),
    re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"\b[0-9a-f]{32,}\b"),
)
SECRET_KEYS = re.compile(r"(?i)password|secret|api_key|private_key|access_key")
# The plan role reads configuration, never data: no wildcard where Get* would read data,
# and none of these.
READ_ONLY = re.compile(r"^[a-z0-9-]+:(Describe|Get|List)[A-Za-z0-9]*\*?$")
SAFE_WILDCARDS = {
    "cloudfront",
    "ec2",
    "ecs",
    "elasticfilesystem",
    "elasticloadbalancing",
    "rds",
    "servicediscovery",
}
DATA_READS = re.compile(
    r"^(secretsmanager:GetSecretValue|s3:GetObject\w*|kms:Decrypt|ssm:GetParameter\w*"
    r"|logs:(GetLogEvents|FilterLogEvents|GetQueryResults)"
    r"|cognito-idp:(ListUsers\w*|AdminGet\w*|GetUser)"
    r"|ecr:(GetDownloadUrlForLayer|BatchGetImage|GetAuthorizationToken)"
    r"|rds:Download\w*|ec2:GetPasswordData)$"
)


@cache
def blocks(folder: Path) -> dict[str, list[Any]]:
    """Every top-level block of the folder's .tf files, by block type."""
    found: dict[str, list[Any]] = {}
    for path in sorted(folder.glob("*.tf")):
        with path.open(encoding="utf-8") as handle:
            for kind, entries in hcl2.load(handle, serialization_options=OPTIONS).items():
                found.setdefault(kind, []).extend(entries)
    return found


def _labelled(block: str, kind: str, folder: Path) -> dict[str, dict[str, Any]]:
    found: dict[str, dict[str, Any]] = {}
    for entry in blocks(folder).get(block, []):
        found.update(entry.get(kind, {}))
    return found


def resources(kind: str, folder: Path = INFRA) -> dict[str, dict[str, Any]]:
    """The folder's resources of one type, by name."""
    return _labelled("resource", kind, folder)


def data(kind: str, folder: Path = INFRA) -> dict[str, dict[str, Any]]:
    """The folder's data sources of one type, by name."""
    return _labelled("data", kind, folder)


def variables(folder: Path = INFRA) -> dict[str, dict[str, Any]]:
    found: dict[str, dict[str, Any]] = {}
    for entry in blocks(folder).get("variable", []):
        found.update(entry)
    return found


def local_values(folder: Path = INFRA) -> dict[str, Any]:
    merged: dict[str, Any] = {}
    for entry in blocks(folder).get("locals", []):
        merged.update(entry)
    return merged


def the_one(kind: str, folder: Path = INFRA) -> dict[str, Any]:
    found = resources(kind, folder)
    assert len(found) == 1, f"{kind}: {sorted(found)}"
    return next(iter(found.values()))


def text(folder: Path = INFRA) -> str:
    """The folder's Terraform files, the bootstrap's among them, as one text."""
    paths = [*folder.glob("*.tf"), *folder.glob("*.hcl"), *folder.glob("bootstrap/*.tf")]
    return "\n".join(path.read_text(encoding="utf-8") for path in sorted(set(paths)))


def leaves(value: Any, key: str = "") -> Iterator[tuple[str, Any]]:
    """Every scalar in a parsed block, with the name of the attribute it sits under."""
    if isinstance(value, dict):
        for inner_key, inner in value.items():
            yield from leaves(inner, str(inner_key))
    elif isinstance(value, list):
        for item in value:
            yield from leaves(item, key)
    else:
        yield key, value


def group_of(reference: Any) -> str:
    match = GROUP_REF.match(str(reference))
    assert match, reference
    return match.group(1)


def rules(direction: str) -> dict[str, set[tuple[str, int]]]:
    """Each group's rules in one direction: {group: {(peer, port)}}."""
    found: dict[str, set[tuple[str, int]]] = {}
    for name, rule in resources(f"aws_vpc_security_group_{direction}_rule").items():
        assert rule["ip_protocol"] == "tcp", name
        assert rule["from_port"] == rule["to_port"], name
        assert "cidr_ipv6" not in rule, name
        if "referenced_security_group_id" in rule:
            peer = group_of(rule["referenced_security_group_id"])
        elif "prefix_list_id" in rule:
            peer = "prefix:" + rule["prefix_list_id"]
        else:
            peer = rule["cidr_ipv4"]
        found.setdefault(group_of(rule["security_group_id"]), set()).add((peer, rule["from_port"]))
    return found


def test_the_stack_is_laid_out_as_the_plan_says() -> None:
    assert sorted(path.name for path in INFRA.glob("*.tf")) == sorted(STACK_FILES)
    assert (BOOTSTRAP / "main.tf").is_file()
    assert (INFRA / "backend.hcl").is_file()


# The database


def test_the_database_is_private_and_encrypted() -> None:
    database = the_one("aws_db_instance")
    assert database["publicly_accessible"] is False
    assert database["storage_encrypted"] is True
    assert database["engine"] == "postgres"
    assert database["instance_class"] == "db.t4g.micro"
    # RDS keeps the master password in Secrets Manager; Terraform never sees it.
    assert database["manage_master_user_password"] is True
    assert "password" not in database
    assert "aws_subnet.private" in str(the_one("aws_db_subnet_group")["subnet_ids"])


def test_the_database_forces_tls_and_bounds_temporary_files() -> None:
    parameters = {
        parameter["name"]: str(parameter["value"])
        for parameter in the_one("aws_db_parameter_group")["parameter"]
    }
    assert parameters["rds.force_ssl"] == "1"
    # 1 GB in kB, as db/sql/50_roles_grants.sql sets it for the user roles locally.
    assert parameters["temp_file_limit"] == "1048576"
    assert "ALTER ROLE" in (ROOT / "db" / "sql" / "50_roles_grants.sql").read_text("utf-8")


def test_the_private_subnets_have_no_route_out() -> None:
    tables = resources("aws_route_table")
    assert set(tables) == {"public", "private"}
    assert "route" not in tables["private"]
    for name, route in resources("aws_route").items():
        assert "aws_route_table.private" not in route["route_table_id"], name
    endpoint = the_one("aws_vpc_endpoint")
    assert endpoint["vpc_endpoint_type"] == "Gateway"
    assert "aws_route_table.private" not in str(endpoint["route_table_ids"])


def test_the_database_is_reachable_from_the_mcp_server_the_agent_and_the_loader_only() -> None:
    assert the_one("aws_db_instance")["vpc_security_group_ids"] == ["${aws_security_group.rds.id}"]
    assert rules("ingress")["rds"] == {("mcp", 5432), ("agent", 5432), ("loader", 5432)}
    assert "rds" not in rules("egress")


def test_each_group_admits_one_hop_and_leaves_on_443_and_its_next_hop() -> None:
    groups = resources("aws_security_group")
    assert set(groups) == {"alb", "web", "agent", "mcp", "loader", "rds", "efs"}
    for name, group in groups.items():
        # Rules live in their own resources, so none hides inline.
        assert "ingress" not in group, name
        assert "egress" not in group, name
    assert resources("aws_security_group_rule") == {}
    assert rules("ingress") == INGRESS
    assert rules("egress") == EGRESS
    # The default group of the VPC keeps no rules.
    default = the_one("aws_default_security_group")
    assert "ingress" not in default
    assert "egress" not in default


# The way in


def test_the_load_balancer_admits_cloudfront_only() -> None:
    prefix_list = data("aws_ec2_managed_prefix_list")["cloudfront"]
    assert prefix_list["name"] == "com.amazonaws.global.cloudfront.origin-facing"
    assert rules("ingress")["alb"] == {(CLOUDFRONT, 80)}
    assert the_one("aws_lb")["security_groups"] == ["${aws_security_group.alb.id}"]


def test_the_load_balancer_forwards_only_with_cloudfronts_secret_header() -> None:
    default = the_one("aws_lb_listener")["default_action"][0]
    assert default["type"] == "fixed-response"
    assert str(default["fixed_response"][0]["status_code"]) == "403"
    rule = the_one("aws_lb_listener_rule")
    assert rule["action"][0]["type"] == "forward"
    header = rule["condition"][0]["http_header"][0]
    assert header["values"] == ["${random_password.origin_header.result}"]
    origin = the_one("aws_cloudfront_distribution")["origin"][0]
    assert origin["custom_header"][0] == {
        "name": header["http_header_name"],
        "value": "${random_password.origin_header.result}",
    }
    assert origin["custom_origin_config"][0]["origin_read_timeout"] == 60


def test_viewers_are_sent_to_https_with_hsts() -> None:
    distribution = the_one("aws_cloudfront_distribution")
    behavior = distribution["default_cache_behavior"][0]
    assert behavior["viewer_protocol_policy"] == "redirect-to-https"
    assert "aws_cloudfront_response_headers_policy" in behavior["response_headers_policy_id"]
    headers = the_one("aws_cloudfront_response_headers_policy")
    assert headers["security_headers_config"][0]["strict_transport_security"]
    assert distribution["viewer_certificate"][0]["cloudfront_default_certificate"] is True


def test_only_the_web_apps_static_files_are_cached() -> None:
    distribution = the_one("aws_cloudfront_distribution")
    cache_policies = data("aws_cloudfront_cache_policy")
    assert set(cache_policies) == {"disabled", "optimized"}
    assert resources("aws_cloudfront_cache_policy") == {}
    # Every other answer is per user: never cached, and the origin gets the viewer's
    # cookies, query string and headers but Host, with CloudFront-Viewer-Address.
    default = distribution["default_cache_behavior"][0]
    assert default["cache_policy_id"] == "${data.aws_cloudfront_cache_policy.disabled.id}"
    assert cache_policies["disabled"]["name"] == "Managed-CachingDisabled"
    request_policy = data("aws_cloudfront_origin_request_policy")["all_viewer_except_host"]
    assert request_policy["name"] == "Managed-AllViewerExceptHostHeader"
    assert default["origin_request_policy_id"] == (
        "${data.aws_cloudfront_origin_request_policy.all_viewer_except_host.id}"
    )
    # Next.js's build output, named by its content, so the same for every viewer. No
    # origin request policy: the origin sees no viewer's cookie there, so nothing it
    # answers on that path can be one user's.
    (static,) = distribution["ordered_cache_behavior"]
    assert static["path_pattern"] == "/_next/static/*"
    assert static["cache_policy_id"] == "${data.aws_cloudfront_cache_policy.optimized.id}"
    assert cache_policies["optimized"]["name"] == "Managed-CachingOptimized"
    assert "origin_request_policy_id" not in static
    assert static["allowed_methods"] == ["GET", "HEAD"]
    assert static["cached_methods"] == ["GET", "HEAD"]
    assert static["viewer_protocol_policy"] == "redirect-to-https"
    assert static["response_headers_policy_id"] == default["response_headers_policy_id"]
    assert static["target_origin_id"] == default["target_origin_id"]


def test_there_is_no_nat_gateway_and_no_elastic_ip() -> None:
    assert resources("aws_vpc"), "the stack has its network"
    assert resources("aws_nat_gateway") == {}
    assert resources("aws_eip") == {}


# What destroy must not leave behind


def test_every_log_group_keeps_seven_days() -> None:
    groups = resources("aws_cloudwatch_log_group")
    assert groups
    for name, group in groups.items():
        assert group["retention_in_days"] == 7, name
    # A log RDS exports goes to a group Terraform made, not one RDS would make and keep.
    names = [group["name"] for group in groups.values()]
    for kind in the_one("aws_db_instance").get("enabled_cloudwatch_logs_exports", []):
        assert any(
            name.startswith("/aws/rds/instance/") and name.endswith(f"/{kind}") for name in names
        ), kind
    assert "awslogs-create-group" not in text()


def test_secrets_are_deleted_at_once_on_destroy() -> None:
    secrets = resources("aws_secretsmanager_secret")
    assert set(secrets) == {"app", "db"}
    for name, secret in secrets.items():
        assert secret["recovery_window_in_days"] == 0, name


def test_the_secrets_have_the_contracts_names() -> None:
    values = local_values()
    assert set(values["app_secret_names"].values()) == {
        "claimlens/openai",
        "claimlens/fingerprint",
        "claimlens/session",
    }
    assert values["db_login_roles"] == LOGIN_ROLES
    assert resources("aws_secretsmanager_secret")["db"]["name"] == "claimlens/db/${each.key}"


def test_images_are_scanned_on_push_with_immutable_tags() -> None:
    repository = the_one("aws_ecr_repository")
    assert repository["for_each"] == "${toset(local.services)}"
    assert local_values()["services"] == ["web", "agent", "mcp", "loader"]
    assert repository["image_tag_mutability"] == "IMMUTABLE"
    assert repository["image_scanning_configuration"][0]["scan_on_push"] is True
    assert repository["force_delete"] is True


def test_no_cognito_user_and_no_secret_value_in_any_file() -> None:
    for folder in (INFRA, BOOTSTRAP):
        assert blocks(folder), folder
        assert resources("aws_cognito_user", folder) == {}
        assert resources("aws_secretsmanager_secret_version", folder) == {}
        for kind in ("resource", "data", "locals", "variable", "output"):
            for key, value in leaves(blocks(folder).get(kind, [])):
                if SECRET_KEYS.search(key) and isinstance(value, str):
                    # A reference, or the name of a secret: never a value.
                    assert value.startswith(("${", "claimlens/")), key
    terraform = text()
    assert not re.search(r'resource\s+"aws_cognito_user"\s', terraform)
    for shape in SECRET_SHAPES:
        assert not shape.search(terraform), shape.pattern
    # The one secret in state is CloudFront's header; the app client has no secret.
    assert set(resources("random_password")) == {"origin_header"}
    assert the_one("aws_cognito_user_pool_client")["generate_secret"] is False
    for name, variable in variables().items():
        assert "default" not in variable or not SECRET_KEYS.search(name), name


def test_no_attribute_a_user_can_edit_could_carry_a_role() -> None:
    # POLICY.md section 10: the role is the user's one group, which only an administrator
    # sets, and the services read it from cognito:groups alone (below; test_auth.py). The
    # pool declares no custom attribute, and only an administrator makes users.
    pool = the_one("aws_cognito_user_pool")
    assert "schema" not in pool
    assert pool["admin_create_user_config"][0]["allow_admin_create_user_only"] is True
    groups = resources("aws_cognito_user_group")
    assert set(groups) == {"role"}
    assert "sales" in groups["role"]["for_each"]


# The services


def test_the_mcp_server_and_the_agent_get_the_contracts_settings() -> None:
    values = local_values()
    mcp, agent = values["mcp_environment"], values["agent_environment"]
    assert set(mcp) == MCP_SETTINGS
    assert set(agent) == AGENT_SETTINGS
    for environment in (mcp, agent):
        assert environment["CL_AUTH_MODE"] == "cognito"
        assert environment["CL_ISSUER_URL"] == "${local.issuer_url}"
        assert environment["CL_CLIENT_ID"] == "${aws_cognito_user_pool_client.web.id}"
        assert environment["CL_REQUIRED_SCOPE"] == "claimlens/query"
        assert environment["CL_ROLE_CLAIM"] == "cognito:groups"
        assert environment["CL_JWKS_JSON"] == "${data.http.jwks.response_body}"
        assert environment["CL_TRUSTED_PROXIES"] == "${aws_vpc.main.cidr_block}"
        assert environment["CL_MCP_RESOURCE_URL"] == MCP_URL
        assert environment["DB_HOST"] == "${aws_db_instance.main.address}"
        assert environment["DB_SSLMODE"] == "require"
    assert mcp["CL_MCP_HOST"] == ALL_INTERFACES
    assert agent["CL_AGENT_HOST"] == ALL_INTERFACES
    assert agent["CL_AGENT_MCP_URL"] == MCP_URL
    assert agent["CL_LLM_CACHE"] == "off"
    assert agent["CL_TRACE_PATH"] == ""
    assert agent["CL_LLM_SPENT_BEFORE"] == "${var.llm_spent_before}"
    # The agent gives up first, then the web's call to it, then CloudFront, so a slow
    # question ends with the agent's own answer rather than a 504; the load balancer
    # waits longer than all three.
    assert agent["CL_AGENT_TIMEOUT_S"] == "55"
    assert float(agent["CL_AGENT_TIMEOUT_S"]) < WEB_WAIT_S < CLOUDFRONT_WAIT_S
    origin = the_one("aws_cloudfront_distribution")["origin"][0]["custom_origin_config"][0]
    assert origin["origin_read_timeout"] == CLOUDFRONT_WAIT_S
    assert the_one("aws_lb")["idle_timeout"] > CLOUDFRONT_WAIT_S
    assert agent["CL_LLM_LEDGER_PATH"] == "${local.ledger_mount}/llm_spend.jsonl"
    assert (
        "local.ledger_mount"
        in resources("aws_ecs_task_definition")["agent"]["container_definitions"]
    )
    assert "default" not in variables()["llm_spent_before"]


def test_the_web_and_the_loader_get_the_contracts_settings() -> None:
    values = local_values()
    web = values["web_environment"]
    assert set(web) == WEB_SETTINGS
    assert web["AUTH_MODE"] == "cognito"
    assert web["APP_URL"] == "${local.app_url}"
    assert web["COGNITO_ISSUER"] == "${local.issuer_url}"
    assert web["AGENT_URL"] == "http://agent.claimlens.internal:8100"
    loader = values["loader_environment"]
    assert set(loader) == LOADER_SETTINGS
    assert loader["ROLE_SECRET_PREFIX"] == "claimlens/db/"
    assert "master_user_secret" in loader["MASTER_SECRET_ARN"]
    assert loader["DUMP_URI"].startswith("s3://")
    assert the_one("aws_service_discovery_private_dns_namespace")["name"] == "claimlens.internal"


def test_each_service_gets_its_own_secrets_and_its_execution_role_reads_only_those() -> None:
    values = local_values()
    for service, expected in SECRETS.items():
        found = values[f"{service}_secrets"]
        assert set(found) == set(expected), service
        for variable, secret in expected.items():
            assert found[variable] == f"${{aws_secretsmanager_secret.{secret}.arn}}"
        assert (
            f"local.{service}_secrets"
            in resources("aws_ecs_task_definition")[service]["container_definitions"]
        )
    assert values["execution_secrets"] == {
        "web": "${values(local.web_secrets)}",
        "agent": "${values(local.agent_secrets)}",
        "mcp": "${values(local.mcp_secrets)}",
        "loader": [],
    }
    policy = data("aws_iam_policy_document")["execution"]
    assert policy["for_each"] == "${local.execution_secrets}"
    reads = policy["dynamic"][0]["statement"]["content"][0]
    assert reads["actions"] == ["secretsmanager:GetSecretValue"]
    assert reads["resources"] == "${each.value}"
    for statement in policy["statement"]:
        assert not any(action.startswith("secretsmanager:") for action in statement["actions"])
        assert statement["resources"] == ["*"] or all(
            "[each.key]" in resource for resource in statement["resources"]
        )


def test_only_the_agent_and_the_loader_have_task_roles() -> None:
    definitions = resources("aws_ecs_task_definition")
    assert set(definitions) == {"web", "agent", "mcp", "loader"}
    for name, definition in definitions.items():
        assert definition["execution_role_arn"] == f'${{aws_iam_role.execution["{name}"].arn}}'
    assert "task_role_arn" not in definitions["web"]
    assert "task_role_arn" not in definitions["mcp"]
    assert definitions["agent"]["task_role_arn"] == "${aws_iam_role.agent_task.arn}"
    assert definitions["loader"]["task_role_arn"] == "${aws_iam_role.loader_task.arn}"
    policies = data("aws_iam_policy_document")
    agent = {action for s in policies["agent_task"]["statement"] for action in s["actions"]}
    assert agent == {"elasticfilesystem:ClientMount", "elasticfilesystem:ClientWrite"}
    loader = {action for s in policies["loader_task"]["statement"] for action in s["actions"]}
    assert loader == {
        "s3:GetObject",
        "secretsmanager:GetSecretValue",
        "secretsmanager:PutSecretValue",
    }


def test_the_web_runs_on_a_read_only_root_with_a_writable_tmp() -> None:
    web = resources("aws_ecs_task_definition")["web"]
    # A volume with no source is the task's own storage, gone when the task stops.
    assert web["volume"] == [{"name": "tmp"}]
    container = web["container_definitions"]
    assert "readonlyRootFilesystem = true" in container
    assert (
        'mountPoints = [{sourceVolume = "tmp", containerPath = "/tmp", readOnly = false}]'
        in container
    )


def test_the_web_image_declares_the_tmp_it_writes() -> None:
    # On Fargate, a task volume with no source starts owned by root with mode 0755, unless
    # the image declares VOLUME for the same path: then it takes the image's owner and mode
    # (root and 1777 for /tmp). The web runs as `node`, so without the declaration it could
    # not write /tmp. Docker's legacy builder drops a later step's changes to a declared
    # volume, so the declaration comes after the runtime stage's last RUN.
    dockerfile = (ROOT / "web" / "Dockerfile").read_text(encoding="utf-8")
    runtime = dockerfile.split(" AS runtime", 1)[1].splitlines()
    steps = [line.split(maxsplit=1) for line in runtime if re.match(r"[A-Z]+\s", line)]
    names = [step[0] for step in steps]
    assert ["VOLUME", "/tmp"] in steps  # noqa: S108 - the Dockerfile's text, no file used
    assert names.index("VOLUME") > max(i for i, name in enumerate(names) if name == "RUN")


def test_the_dev_issuer_is_never_deployed() -> None:
    # scripts/dev_issuer.py signs a token for any role: it serves local runs only, so no
    # repository, image, task or setting in AWS names it.
    services = local_values()["services"]
    assert services == ["web", "agent", "mcp", "loader"]
    assert not re.search(r"dev[-_]?issuer", text(), re.IGNORECASE)
    assert set(push_images.IMAGES) == set(services)
    for name, image in push_images.IMAGES.items():
        assert image.target in (None, name), name
    assert "local.services" in local_values()["image"]
    for name, definition in resources("aws_ecs_task_definition").items():
        assert f'image = local.image["{name}"]' in definition["container_definitions"], name


def test_the_services_start_off_and_run_one_task_each() -> None:
    services = resources("aws_ecs_service")
    assert set(services) == {"web", "agent", "mcp"}
    for name, service in services.items():
        assert service["desired_count"] == "${var.services_enabled ? 1 : 0}", name
        assert service["network_configuration"][0]["assign_public_ip"] is True, name
    # Quotas, the per-subject gate and the traces live in one process: never two at once.
    for name in ("agent", "mcp"):
        assert services[name]["deployment_maximum_percent"] == 100, name
    assert variables()["services_enabled"]["default"] is False


# The bootstrap


def test_the_state_bucket_is_versioned_encrypted_private_and_locked_natively() -> None:
    bucket = resources("aws_s3_bucket", BOOTSTRAP)["state"]
    assert bucket["lifecycle"][0]["prevent_destroy"] is True
    versioning = the_one("aws_s3_bucket_versioning", BOOTSTRAP)
    assert versioning["versioning_configuration"][0]["status"] == "Enabled"
    encryption = the_one("aws_s3_bucket_server_side_encryption_configuration", BOOTSTRAP)
    default = encryption["rule"][0]["apply_server_side_encryption_by_default"][0]
    assert default["sse_algorithm"] == "AES256"
    block = the_one("aws_s3_bucket_public_access_block", BOOTSTRAP)
    for flag in (
        "block_public_acls",
        "block_public_policy",
        "ignore_public_acls",
        "restrict_public_buckets",
    ):
        assert block[flag] is True, flag
    with (INFRA / "backend.hcl").open(encoding="utf-8") as handle:
        backend = hcl2.load(handle, serialization_options=OPTIONS)
    assert backend["use_lockfile"] is True
    assert backend["encrypt"] is True
    assert backend["key"] == local_values(BOOTSTRAP)["state_key"]
    terraform = blocks(INFRA)["terraform"][0]
    assert terraform["required_version"] == ">= 1.10"
    assert "s3" in terraform["backend"][0]


def test_ci_assumes_the_plan_role_from_this_repositorys_pull_requests_and_main_only() -> None:
    provider = the_one("aws_iam_openid_connect_provider", BOOTSTRAP)
    assert provider["url"] == "https://token.actions.githubusercontent.com"
    assert provider["client_id_list"] == ["sts.amazonaws.com"]
    (statement,) = data("aws_iam_policy_document", BOOTSTRAP)["github_trust"]["statement"]
    assert statement["actions"] == ["sts:AssumeRoleWithWebIdentity"]
    assert statement["principals"][0]["type"] == "Federated"
    conditions = {
        condition["variable"]: (condition["test"], condition["values"])
        for condition in statement["condition"]
    }
    assert conditions == {
        "token.actions.githubusercontent.com:aud": ("StringEquals", ["sts.amazonaws.com"]),
        "token.actions.githubusercontent.com:sub": (
            "StringEquals",
            [
                "repo:rydnj/claimlens:pull_request",
                "repo:rydnj/claimlens:ref:refs/heads/main",
            ],
        ),
    }


def test_the_plan_role_can_only_read_configuration_and_the_state() -> None:
    statements = data("aws_iam_policy_document", BOOTSTRAP)["plan"]["statement"]
    assert statements
    for statement in statements:
        assert statement.get("effect", "Allow") == "Allow"
        for action in statement["actions"]:
            assert READ_ONLY.match(action), action
            service = action.partition(":")[0]
            assert not action.endswith("*") or service in SAFE_WILDCARDS, action
            if action == "s3:GetObject":
                # The state file alone, and nothing that writes it or its lock.
                assert statement["resources"] == ["${aws_s3_bucket.state.arn}/${local.state_key}"]
            else:
                assert not DATA_READS.match(action), action
