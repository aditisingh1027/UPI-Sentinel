# Data Availability & Reproducibility Statement

This sanitized public release shares **all engineering code, SQL schemas, analytical methodology, synthetic tests, and design documentation** while withholding third-party data and restricted outputs.

## 1. Included in This Public Release

- Production Python package (`src/upi_sentinel/`, 18 modules)
- Sanitized Power BI project validator (`scripts/validate_pbip.py`)
- MySQL `8.4` LTS schema DDL, views, least-privilege grant templates, reconciliation checks, and descriptive EDA SQL (`sql/`)
- **61 synthetic-only `pytest` tests** (`tests/`) — run standalone with **zero** NPCI files or database server
- Pure methodology/policy configs (`config/backtest_config.json`, `config/backtest_release_lock.json`, `config/transform_policy.json`)
- Schema-only example templates (`config/baseline_registry.example.json`, `config/transform_exceptions.example.json`, `.env.example`)
- Architecture, database design, ETL design, methodology, test plan, and Power BI model documentation (`docs/`)

## 2. Intentionally Withheld (Private / Redistribution-Restricted)

| Artifact | Reason Withheld |
| :--- | :--- |
| Raw NPCI Excel workbooks & quarantined files (`data/raw/`, `data/feasibility_samples/`) | Third-party copyright (`© 2025 NPCI. All rights reserved`); no open redistribution license |
| Derived staging, validated, EDA, reconciliation, and backtest output files (`data/intermediate/`) | Derived from NPCI reports; contains bank-level observations and selections |
| `data/intermediate/identity/entity_mapping_private.json` | Contains source-derived institution names and alias mappings |
| `docs/ACQUISITION_MANIFEST.json`, `docs/DATA_SOURCE_REGISTER.md`, `docs/MEMBER_LINEAGE_REFERENCE.md` | Contain source-file fingerprints/filenames or specific bank lineage records |
| `config/baseline_registry.json` & `config/transform_exceptions.json` | Contain private config hashes, exclusion rule references, or a specific source-cell fingerprint |
| Empirical reports (`PHASE_5A`, `PHASE_6A–6C`, `PHASE_0–4` findings) | Contain NPCI-derived empirical results preserved privately |
| Power BI files (`dashboard/*.pbix`, `*.pbip`, `.Report/`, `.SemanticModel/`, `*.abf`) & screenshots | Contain imported NPCI data caches or bank-level metrics |
| Local `.env`, `.venv/`, original `.git/` development history | Credentials, local environment, and internal development history |

## 3. What Works Without Withheld Inputs vs. With Them

- **Works out of the box (no private inputs):**
  - `pytest -q` (runs all 61 synthetic unit, E2E ETL, loader-logic, leakage-control, and persistence-logic tests)
  - Inspecting and deploying empty MySQL 8.4 LTS DDL/views (`sql/00`–`sql/06`)
- **Requires local owner-acquired inputs:**
  - `run_pipeline`, `run_load`, `run_backtest`, `run_persist_backtest`, `verify_powerbi_views`, and `scripts/validate_pbip.py` (which require your own manifest, exception file, private identity mapping, `.env`, local MySQL 8.4 LTS instance, and local `.pbip` project).
  - *Note:* In `src/upi_sentinel/run_persist_backtest.py`, the two production bundle/snapshot SHA-256 placeholders (`SET_YOUR_LOCAL_APPROVED_*_SHA256`) must be populated locally with your own audited run hashes before persisting real results.

## 4. Reproducibility Honesty Note

Because the underlying NPCI workbooks and private mapping/configuration fingerprints are withheld pending redistribution clearance, **external reviewers can independently verify code correctness, SQL schemas, and synthetic test behavior**, but **cannot reproduce the exact private empirical outputs without acquiring the source reports and constructing their own manifest/mapping files.**
