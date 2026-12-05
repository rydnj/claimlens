// The plain messages the browser sees. The agent's error codes (agent/api.py) map to the
// web's own words; any other code gets a general message, so no text from the agent, a
// model or a provider is ever shown as an error.

const AGENT_MESSAGES: Readonly<Record<string, string>> = {
  unauthorized: "Log in to continue.",
  unauthorized_agent: "Your session has ended. Log in again.",
  invalid_token: "Your session has ended. Log in again.",
  insufficient_scope: "Your login does not allow questions. Log in again, or ask the owner to check your account.",
  locked_out: "Your account is locked for a while after repeated refused queries. Try again later.",
  too_many_requests: "Too many requests. Wait a minute, then try again.",
  quota_exceeded: "You have asked the most questions allowed for now. Try again later.",
  daily_share_used: "You have used your share of today's model budget. Try again tomorrow (UTC).",
  budget_spent: "The service has used its model budget for now. Try again later.",
  busy: "The service is busy. Try again shortly.",
  timeout: "The question took too long to answer. Try a narrower question.",
  model_failed: "The language model gave no usable answer. Try again.",
  data_unavailable: "The data service did not answer. Try again later.",
  audit_unavailable: "The audit log is unavailable, so the question was not run. Try again later.",
  invalid_request: "The question is not valid: it must be 1 to 1,000 characters.",
  too_large: "The question is too long.",
  unsupported_media_type: "The request must be JSON.",
  not_found: "There is no such trace for you. Traces are kept for a while, for the user who asked.",
  internal_error: "The question could not be answered. Try again.",
  agent_unreachable: "The agent did not answer. Try again shortly.",
  agent_malformed: "The agent's answer could not be read. Try again.",
  misconfigured: "The web app is not configured. The owner has been told in the logs.",
  dev_login_refused: "Dev login works only when the app runs on this machine (AUTH_MODE=dev, APP_URL on http://localhost).",
  invalid_role: "There is no such role. Pick sales, supervisor or analyst.",
};

const GENERAL = "Something went wrong. Try again.";

export function plainMessage(code: string): string {
  return Object.hasOwn(AGENT_MESSAGES, code) ? (AGENT_MESSAGES[code] ?? GENERAL) : GENERAL;
}

// Why the login page was shown again (?error=...): the routes set only these codes.
const LOGIN_MESSAGES: Readonly<Record<string, string>> = {
  expired: "Your session has ended. Log in again.",
  role: "Your account is not in exactly one ClaimLens group (sales, supervisor or analyst), so it cannot log in. Ask the owner to fix its group.",
  login_failed: "The login could not be completed. Try again.",
  denied: "The login was cancelled or refused.",
  provider: "The login service did not answer. Try again shortly.",
  issuer: "The local token issuer did not answer. Is it running?",
};

export function loginMessage(code: string | undefined): string | null {
  if (code === undefined) {
    return null;
  }
  return Object.hasOwn(LOGIN_MESSAGES, code) ? (LOGIN_MESSAGES[code] ?? null) : LOGIN_MESSAGES["login_failed"] ?? null;
}
