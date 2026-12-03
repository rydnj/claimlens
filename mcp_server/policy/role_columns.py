"""Loader for role_columns.yaml, the reviewed column manifest per role."""

from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from mcp_server.policy.roles import Role

ROLE_COLUMNS_PATH = Path(__file__).with_name("role_columns.yaml")


class Column(BaseModel):
    """One exposed column."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    type: str = Field(min_length=1)
    description: str = Field(min_length=1)


class Relation(BaseModel):
    """One view in a role's schema."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    description: str = Field(min_length=1)
    columns: dict[str, Column] = Field(min_length=1)


class RoleManifest(BaseModel):
    """Everything one role's views may expose."""

    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)

    schema_name: str = Field(alias="schema")
    relations: dict[str, Relation]

    def column_types(self) -> dict[str, dict[str, str]]:
        """Relation name to column name to type, in manifest order."""
        return {
            name: {column: spec.type for column, spec in relation.columns.items()}
            for name, relation in self.relations.items()
        }


_MANIFEST = TypeAdapter(dict[Role, RoleManifest])


def load_role_columns(path: Path = ROLE_COLUMNS_PATH) -> dict[Role, RoleManifest]:
    """Parse and validate the manifest; every role must be present."""
    manifests = _MANIFEST.validate_python(yaml.safe_load(path.read_text(encoding="utf-8")))
    missing = set(Role) - manifests.keys()
    if missing:
        raise ValueError(f"role_columns.yaml has no entry for {sorted(missing)}")
    return manifests
