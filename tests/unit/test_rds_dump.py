"""The RDS dump's record (scripts/rds_dump.py; docs/plans/phase-7.md, section 5).

results/deploy/rds_dump.json counts the dump's table of contents by schema, and
tests/unit/test_rds_loader.py reads those counts to show the dump holds no raw records
and none of the local audit log's rows. These tests check the counting itself, on a
listing in the form `pg_restore -l` prints.
"""

from __future__ import annotations

from scripts.rds_dump import pg_dump_args, toc_counts

LISTING = """\
;
; Archive created at 2026-12-05 20:30:00 UTC
;     dbname: claimlens
;     TOC Entries: 15
;     Compression: zstd
;     Format: CUSTOM
;     Dumped by pg_dump version: 17.12 (Debian 17.12-1.pgdg13+1)
;
;
; Selected TOC Entries:
;
4800; 0 0 ENCODING - ENCODING
6; 2615 16390 SCHEMA - audit cl_owner
4520; 0 0 COMMENT - SCHEMA audit cl_owner
7; 2615 16500 SCHEMA - mart cl_owner
4521; 0 0 ACL - SCHEMA mart cl_owner
230; 1259 16510 TABLE mart claims cl_owner
231; 1259 16400 TABLE audit events cl_owner
4400; 0 16510 TABLE DATA mart claims cl_owner
4522; 0 0 COMMENT mart TABLE claims cl_owner
3000; 2606 16600 CONSTRAINT mart claims claims_pkey cl_owner
3001; 2606 16601 FK CONSTRAINT mart claims claims_patient_key_fkey cl_owner
232; 1259 16700 MATERIALIZED VIEW v_sales claims_by_month cl_owner
4402; 0 16700 MATERIALIZED VIEW DATA v_sales claims_by_month cl_owner
4523; 0 0 DEFAULT ACL - DEFAULT PRIVILEGES FOR ROLE cl_owner cl_owner
;4401; 0 16400 TABLE DATA audit events cl_owner
"""


def test_entries_count_under_their_schema_and_a_schemas_own_entries_under_it() -> None:
    by_schema, data_by_schema = toc_counts(LISTING)
    assert by_schema == {"-": 2, "audit": 3, "mart": 7, "v_sales": 2}
    assert data_by_schema == {"mart": 1, "v_sales": 1}


def test_a_dumped_schema_counts_even_when_it_has_no_objects() -> None:
    # Were raw or ext dumped, their SCHEMA entry alone would show it.
    by_schema, _ = toc_counts("12; 2615 16384 SCHEMA - raw cl_owner\n")
    assert by_schema == {"raw": 1}


def test_the_dump_leaves_out_raw_seed_ext_and_the_audit_rows() -> None:
    args = pg_dump_args("/dump/claimlens.dump")
    for schema in ("raw", "seed", "ext"):
        assert f"--exclude-schema={schema}" in args
    assert "--exclude-extension=pgcrypto" in args
    assert "--exclude-table-data=audit.*" in args
    assert "--format=custom" in args
    # Owners and grants stay in: the loader makes the roles they name first.
    assert "--no-owner" not in args
    assert "--no-privileges" not in args
