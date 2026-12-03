-- 70_fingerprints.sql: the tables behind the output filter's identifier fingerprints
-- (POLICY.md section 8). `python -m datagen load` fills them right after this file
-- (datagen/fingerprints.py) with keyed digests of every patient identifier in raw, never
-- the identifiers themselves, and a check digest that tells the server whether it holds
-- the key they were made with. They follow raw and the key, so every load rebuilds them.
-- Until the build fills them they are empty, and the server refuses to start.

BEGIN;
SET LOCAL ROLE cl_owner;

DROP TABLE IF EXISTS policy.fingerprints, policy.fingerprint_key;

CREATE TABLE policy.fingerprints (
  digest bytea NOT NULL CHECK (octet_length(digest) = 32),
  kind text NOT NULL CHECK (kind IN ('patient_id', 'ssn', 'drivers', 'passport', 'name',
                                     'maiden_name', 'owner_name', 'address', 'member_id')),
  PRIMARY KEY (digest, kind)
);

CREATE TABLE policy.fingerprint_key (
  only_row boolean PRIMARY KEY DEFAULT true CHECK (only_row),
  key_check bytea NOT NULL CHECK (octet_length(key_check) = 32),
  built_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

COMMENT ON TABLE policy.fingerprints IS
  'HMAC-SHA256 digests of normalized patient identifiers, keyed with CL_FINGERPRINT_KEY.';
COMMENT ON TABLE policy.fingerprint_key IS
  'The digest of a fixed text under the fingerprint key, so the server can check its key.';

RESET ROLE;

REVOKE ALL ON policy.fingerprints, policy.fingerprint_key FROM PUBLIC;
GRANT SELECT ON policy.fingerprints, policy.fingerprint_key TO cl_policy_reader;

COMMIT;
