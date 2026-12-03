"""User roles, and the database login role and view schema behind each one."""

from __future__ import annotations

from enum import StrEnum


class Role(StrEnum):
    """The three user roles. The value is the role claim's value in an access token."""

    SALES = "sales"
    SUPERVISOR = "supervisor"
    ANALYST = "analyst"

    @property
    def view_schema(self) -> str:
        """The only schema this role's database login can read (POLICY.md section 4)."""
        return f"v_{self.value}"


class DbRole(StrEnum):
    """Database login roles (POLICY.md section 6). Each user role has its own login."""

    SALES = "cl_sales"
    SUPERVISOR = "cl_supervisor"
    ANALYST = "cl_analyst"
    AUDIT_WRITER = "cl_audit_writer"
    POLICY_READER = "cl_policy_reader"
    QUESTION_WRITER = "cl_question_writer"

    @classmethod
    def for_role(cls, role: Role) -> DbRole:
        """The login role that runs a user role's queries."""
        return cls(f"cl_{role.value}")


USER_DB_ROLES = (DbRole.SALES, DbRole.SUPERVISOR, DbRole.ANALYST)
SERVICE_DB_ROLES = (DbRole.AUDIT_WRITER, DbRole.POLICY_READER, DbRole.QUESTION_WRITER)
