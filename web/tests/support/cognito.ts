import { exportJWK, generateKeyPair, SignJWT, type JWK } from "jose";

import { CLIENT_ID, COGNITO_DOMAIN, COGNITO_ISSUER } from "./env";

// A fake Cognito user pool: its discovery document, and tokens shaped as Cognito's,
// signed by a key made for the test. Nothing here calls AWS.

export function discovery(): Record<string, unknown> {
  return {
    issuer: COGNITO_ISSUER,
    authorization_endpoint: `${COGNITO_DOMAIN}/oauth2/authorize`,
    token_endpoint: `${COGNITO_DOMAIN}/oauth2/token`,
    userinfo_endpoint: `${COGNITO_DOMAIN}/oauth2/userInfo`,
    revocation_endpoint: `${COGNITO_DOMAIN}/oauth2/revoke`,
    jwks_uri: `${COGNITO_ISSUER}/.well-known/jwks.json`,
    response_types_supported: ["code", "token"],
    subject_types_supported: ["public"],
    id_token_signing_alg_values_supported: ["RS256"],
    scopes_supported: ["openid", "email", "phone", "profile"],
    token_endpoint_auth_methods_supported: ["client_secret_basic", "client_secret_post"],
  };
}

export interface Pool {
  jwks: { keys: JWK[] };
  access: (claims?: Record<string, unknown>) => Promise<string>;
  id: (claims?: Record<string, unknown>) => Promise<string>;
}

export const SUBJECT = "3f6b2c9e-0d1a-4c5b-9e8f-7a6b5c4d3e2f";

export async function pool(): Promise<Pool> {
  const { privateKey, publicKey } = await generateKeyPair("RS256");
  const jwk = { ...(await exportJWK(publicKey)), kid: "test-key", alg: "RS256", use: "sig" };
  const sign = (claims: Record<string, unknown>, audience: string | null): Promise<string> => {
    const now = Math.floor(Date.now() / 1000);
    const jwt = new SignJWT(claims)
      .setProtectedHeader({ alg: "RS256", kid: "test-key" })
      .setIssuer(COGNITO_ISSUER)
      .setSubject(SUBJECT)
      .setIssuedAt(now)
      .setExpirationTime(now + 3600);
    return (audience === null ? jwt : jwt.setAudience(audience)).sign(privateKey);
  };
  return {
    jwks: { keys: [jwk] },
    // Cognito's access tokens carry client_id and no aud.
    access: (claims = {}) =>
      sign(
        {
          token_use: "access",
          client_id: CLIENT_ID,
          scope: "openid claimlens/query",
          "cognito:groups": ["supervisor"],
          ...claims,
        },
        null,
      ),
    id: (claims = {}) => sign({ token_use: "id", "cognito:groups": ["supervisor"], ...claims }, CLIENT_ID),
  };
}
