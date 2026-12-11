# Automatic Field Tags Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Missing column tags are filled automatically by `add` (every file shape) and by `sync` (first processing, plus a safety net for tables already stored untagged).

**Architecture:** A new `tagging.py` holds the one tagger call (model if configured, else rules) that `add.py` and `pipeline.run()` share, plus a rules-only check `sync` uses to decide whether an unchanged table should be re-processed. Generated tags land in the curated snapshot and carry forward like any answer.

**Tech Stack:** Python 3.12, pytest, LocalObjectStorage in tests.

**Spec:** `docs/superpowers/specs/2026-12-11-automatic-field-tags-design.md`

> **Changed during the build (user, 2026-12-11):** only `add` makes tags. Tasks 3 and 4 were reverted; an Irrigation step for `add` was added; Task 5's README section describes `add` only. See the spec's "Decision change".

## Global Constraints

- Never overwrite a tag a column already has (submitted, previous or hand-set).
- Only tags in `curate.KNOWN_TAGS`.
- A second `sync` with no file changes reports every table `unchanged`.
- `sync` never rewrites a department's stored input file.
- The "can fill now" check uses rules only, never the model.
- `ai_metadata` imports `pipeline`: import `ai_metadata`/`tagging` inside functions in `pipeline.py` and `sync.py`.
- Work in `F:\WORK\SDA-auto-field-tags` (branch `feature/auto-field-tags`). Run tests from `data_services/` with `python -m pytest`.

## Review Focus

1. A column the rules cannot tag must not make `sync` re-process its table forever (Task 4 test).
2. `sync` must not replace a tag that came from the previous snapshot or the metadata file (Task 3 test).
3. A model failure during `sync` (network, bad JSON) falls back to rules with a warning instead of failing the table (Task 1 test).
4. A soft-deleted table in a field-dictionary dataset must not trigger re-processing (Task 4 test).
5. A developer with `ANTHROPIC_API_KEY` exported must not have the test suite call the model (Task 1 conftest).

---

### Task 1: Shared tagger module

**Files:**
- Create: `data_services/src/schema_registry/tagging.py`
- Create: `data_services/tests/conftest.py`
- Create: `data_services/tests/test_tagging.py`
- Modify: `data_services/src/schema_registry/add.py:181-224` (remove `_tags_for_missing_columns`, call `tagging.fill_missing_tags`)

**Interfaces:**
- Produces:
  - `rule_tags(columns: list[dict]) -> dict[str, str]` — `ai_metadata.apply_rules(columns, [])`, names whose rule tag is non-blank.
  - `fill_missing_tags(columns: list[dict], submitted: dict[str, str], previous: dict[str, str]) -> dict[str, str]` — same contract as today's `add._tags_for_missing_columns` (validates given tags, model if `has_model_provider()`, then `apply_rules`, warns about blanks), plus: if `draft_tags` raises, log a warning and continue with rules only.

- [ ] **Step 1:** `tests/conftest.py` autouse fixture: `monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)` and same for `TAG_GENERATION_CLI`.
- [ ] **Step 2: Write failing tests** in `tests/test_tagging.py`:
  - `test_rule_tags_uses_privacy_and_naming_rules`: `rule_tags([{"name":"owner_aadhaar_no"},{"name":"total_cost"},{"name":"room_name"}]) == {"owner_aadhaar_no":"PII","total_cost":"Financial"}`.
  - `test_fill_missing_tags_keeps_given_tags_and_fills_blanks`: columns `total_cost`, `fee_amount`; submitted `{"total_cost":"Quantity"}` → result `{"fee_amount":"Financial"}`.
  - `test_fill_missing_tags_rejects_an_unknown_submitted_tag`: submitted `{"total_cost":"Money"}` → `ValueError` matching `unknown tag`.
  - `test_fill_missing_tags_falls_back_to_rules_when_the_model_fails`: `has_model_provider` → True, `draft_tags` raises `RuntimeError("offline")` → result `{"total_cost":"Financial"}`, and a warning is logged.
- [ ] **Step 3:** Run `python -m pytest tests/test_tagging.py -q` → FAIL (module missing).
- [ ] **Step 4:** Implement `tagging.py`; make `add.py` call `tagging.fill_missing_tags` in both places that called `_tags_for_missing_columns`; keep add's log messages.
- [ ] **Step 5:** Run `python -m pytest tests/test_tagging.py tests/test_add.py -q` → PASS.
- [ ] **Step 6:** Commit `feat(tagging): one shared tagger for add and sync`.

### Task 2: `add` tags Labour field dictionaries

**Files:**
- Modify: `data_services/src/schema_registry/add.py` (the `elif department == "labour_department"` branch)
- Test: `data_services/tests/test_add.py`

**Interfaces:**
- Consumes: `add._field_dictionary_with_tags(storage, department, dataset, text, original_bytes, existing_tags)` and `add._field_dictionary_tags`, unchanged.

- [ ] **Step 1: Write failing test** `test_add_generates_tags_in_a_labour_field_dictionary`: Labour-shaped file (`Dataset Name,Dataset Field,Data Description,Format,Mandatory (Y/N)` with rows `Rooms,total_cost,...` and `Rooms,room_name,...`), catalog with a `labour_department` entry (or added via `department_name`), `has_model_provider` → False, backup patched → `add(storage, catalog, file, "labour_department", "rooms", department_name="Labour Department")`; the uploaded `inputs/labour_department/rooms/<file>` has a `tag` column with `total_cost` → `Financial` and `room_name` → `""`; the archived `source.csv` equals the original bytes.
- [ ] **Step 2:** Run it → FAIL (no `tag` column).
- [ ] **Step 3:** After the Labour branch's per-table validation, set `source_upload_bytes` exactly as the generic field-dictionary branch does (existing tags from `_current_field_dictionary_ref`, then `_field_dictionary_with_tags`). Share that code with the generic branch through a small helper rather than copying it.
- [ ] **Step 4:** Run `python -m pytest tests/test_add.py -q` → PASS.
- [ ] **Step 5:** Commit `fix(add): Labour field dictionaries get missing tags too`.

### Task 3: `pipeline.run()` fills blank tags

**Files:**
- Modify: `data_services/src/schema_registry/pipeline.py` (right after `business_metadata = _merge_business_metadata(...)`, before `curate_schema`)
- Test: `data_services/tests/test_pipeline.py`; update `tests/test_field_dictionary_ingest.py` (3 tests that pin "sync never tags") and `tests/test_pipeline.py:76`

**Interfaces:**
- Consumes: `tagging.fill_missing_tags(columns, {}, {})` on the columns whose merged tag is blank only, so `curate_schema` keeps validating given tags with its own message.

- [ ] **Step 1: Write failing tests** in `tests/test_pipeline.py`:
  - `test_run_fills_a_blank_tag_from_the_rules`: DDL `sno integer, total_cost double precision`, no metadata → curated `total_cost` tag `Financial`.
  - `test_run_keeps_a_tag_from_the_metadata_file`: metadata `name,tag\ntotal_cost,Quantity` → curated `Quantity`.
  - `test_run_keeps_the_previous_snapshot_tag`: first run with metadata `total_cost,Quantity`, second run without metadata → still `Quantity`.
  - `test_run_leaves_an_untaggable_column_blank`: column `zzz_misc text` → tag `""`, run succeeds.
- [ ] **Step 2:** Run them → the fill test FAILs (tag blank); the keep tests may already pass.
- [ ] **Step 3:** Implement the fill: blank-tag columns → `fill_missing_tags` → write each generated tag into `business_metadata[name]["tag"]`; log `"{table_id}: generated N missing field tag(s)"`.
- [ ] **Step 4:** Update the tests that pinned the old behaviour, renaming them to what they now prove: `test_pipeline.py:76` expects `Financial`; `test_personal_data_column_is_classified_but_not_tagged_by_ingest` → tag `PII` (privacy rule, not the Personal Data cell); `test_personal_data_no_leaves_the_tag_blank` → `Financial`; `test_blank_tag_cell_leaves_the_tag_blank` → `PII`. Any create-call count that grows because a `FieldTag` tag is now published gets the new count with a one-line comment.
- [ ] **Step 5:** Run the full suite `python -m pytest tests -q -x` → PASS.
- [ ] **Step 6:** Commit `feat(pipeline): sync fills blank field tags the first time it processes a table`.

### Task 4: `sync` re-processes stored tables the rules can tag

**Files:**
- Modify: `data_services/src/schema_registry/sync.py` (`_table_needs_ingest`, both return-None paths; the field-dictionary `changed` check in `_ingest_dataset`)
- Test: `data_services/tests/test_sync.py`

**Interfaces:**
- Consumes: `tagging.rule_tags`.
- Produces: `_taggable_blank_count(storage, dept_id: str, ds_slug: str, table_slug: str) -> int` — latest curated snapshot's blank-tag columns that `rule_tags` can fill; 0 when there is no snapshot.

- [ ] **Step 1: Write failing tests** in `tests/test_sync.py`:
  - `test_sync_reprocesses_an_unchanged_table_with_rule_fillable_blank_tags`: sync once; then rewrite the latest curated snapshot with `tag` blanked for a `Financial`-named column (simulates a table stored before tagging existed); sync again → that table's outcome is `ingested` with detail containing `can be tagged`; its new snapshot has the tag.
  - `test_sync_after_filling_is_a_no_op`: a third sync → every outcome `unchanged`.
  - `test_untaggable_blank_does_not_trigger_reprocessing`: a table whose only blank column is rule-untaggable → second sync `unchanged`.
  - `test_field_dictionary_dataset_with_fillable_blank_is_reprocessed`: same as the first test for a field-dictionary dataset.
  - `test_soft_deleted_table_does_not_trigger_reprocessing`: blank fillable tag in a table soft-deleted via `lookups.soft_delete_table` → dataset `unchanged`.
  - `test_dry_run_reports_the_tagging_reason`: dry run after blanking → `would ingest`, detail contains `can be tagged`.
- [ ] **Step 2:** Run them → FAIL.
- [ ] **Step 3:** Implement: `_table_needs_ingest` returns `f"{n} untagged column(s) can be tagged"` instead of `None` when `n > 0` (both the index path and the download path). In `_ingest_dataset`, when a field dictionary is unchanged, sum `_taggable_blank_count` over the dataset's registered, not-deleted tables (`tables.csv` rows with `dataset_id == f"{dept.id}.{ds_slug}"`) and treat a positive sum as changed, with that reason as the dry-run detail.
- [ ] **Step 4:** Run `python -m pytest tests -q` → PASS (full suite).
- [ ] **Step 5:** Commit `feat(sync): re-process stored tables whose blank tags the rules can fill`.

### Task 5: Live check and docs

**Files:**
- Modify: `data_services/README.md` (a short "Field tags are filled automatically" section: where tags are made, that they carry forward, that `sync` re-processes untagged tables once, and that rules-untaggable columns stay blank and are logged)
- Modify (not committed): `progress.md`, `WORK_RECORD.md` in `F:\WORK\SDA`

- [ ] **Step 1:** From the worktree's `data_services`, with the local environment (feature branch → local MinIO/OpenMetadata), run `sync --department <a department with blank tags, not pwd> --dry-run`. Expected: tables listed `would ingest`, detail `... can be tagged`.
- [ ] **Step 2:** Run the same `sync --department ... --yes`. Expected: `0 failed`; read back from local OpenMetadata that blank `FieldTag`s are now filled.
- [ ] **Step 3:** Run it again. Expected: every table `unchanged`.
- [ ] **Step 4:** Write the README section; commit `docs(readme): field tags are filled automatically`.
