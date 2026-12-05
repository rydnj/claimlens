// The three roles (mcp_server/policy/roles.py). The web shows the role and refuses a login
// without exactly one; the agent and the MCP server decide what the role may see.

export const ROLES = ["sales", "supervisor", "analyst"] as const;
export type Role = (typeof ROLES)[number];

/** The role named exactly, or null. */
export function parseRole(value: unknown): Role | null {
  return typeof value === "string" && (ROLES as readonly string[]).includes(value) ? (value as Role) : null;
}

/**
 * The role from Cognito's `cognito:groups` claim: a list holding exactly one group, which
 * is one of the three roles. No group, two groups, or an unknown group is no role.
 */
export function roleFromGroups(groups: unknown): Role | null {
  if (!Array.isArray(groups) || groups.length !== 1) {
    return null;
  }
  return parseRole(groups[0]);
}
