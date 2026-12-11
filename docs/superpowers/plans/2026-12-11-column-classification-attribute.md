# Column Classification Attribute Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Publish each column's MDSF level to a new free-text `classification` custom property on OpenMetadata columns instead of as an `MDSF.*` tag.

**Architecture:** `setup_custom_properties.py` registers a `string` property on the `tableColumn` entity type (sync already runs setup on every connect). `publish.py` stops emitting `MDSF.*` TagLabels and instead adds `columns/<i>/extension` to the post-PUT JSON-Patch it already sends per table; because that patch replaces each column's whole tag list, old MDSF tags vanish on the next publish.

**Tech Stack:** Python 3.12, `openmetadata-ingestion` 2.0.2, pytest with `MagicMock` fake clients, Docker Compose (local OpenMetadata 2.0.2 + MinIO).

**Spec:** `docs/superpowers/specs/2026-12-11-column-classification-attribute-design.md`

## Global Constraints

- OpenMetadata server and SDK: 2.0.2.
- Custom property: entity type `tableColumn`, name `classification`, type `string`, description `MDSF per-field classification level (Public, Internal, Confidential, Restricted, PII, Financial, Health). Set by the schema-registry pipeline.`
- Blank curated `classification` must clear the attribute in OpenMetadata.
- No changes under `apps/` (user decision 2026-12-11).
- Work only on branch `feature/column-classification-attribute` → environment `local` (local MinIO + local OpenMetadata). Never point at Dev from this branch.
- FieldTag vocabulary and rules unchanged.
- Run Python from `data_services/` with `python` (Windows; `python3` in README examples). Use `127.0.0.1`, not `localhost`, for MinIO.

## Review Focus

1. A curated snapshot with a `CAT-<n>` value in a column's `classification` (older snapshots; the category-floor check reads them) — must still publish (stored as free text), not be rejected by the new validation. Test in Task 3.
2. A table already in OpenMetadata carrying `MDSF.*` tags is republished — every column's tag list must come back without `MDSF.*` and the extension set. Test in Task 3 (republish test) and live in Task 4.
3. A column whose `classification` goes from a value to blank — the attribute must clear, not keep the old value. Test in Task 3.
4. The bulk publish path (`publish_tables`) — must carry the extension too, since it shares `_finish_table_publish`. Test in Task 3.
5. Server returns columns in a different order than the request — extension must land on the right column (matched by name). Test in Task 3.

---

### Task 1: Go/no-go check on local OpenMetadata

Throwaway: nothing from this task is committed except a note. It answers the spec's two open questions before code is written: the JSON-Patch shape for a column `extension` and where the 2.0.2 UI shows it.

**Files:**
- Create (scratch, not committed): `<scratchpad>/column_ext_spike.py`

- [ ] **Step 1: Start local stacks**

Run (from repo root): `docker compose -f infrastructure/openmetadata/docker-compose.yml up -d` and `docker compose -f infrastructure/minio/docker-compose.yml up -d`, then `python infrastructure/minio/init_buckets.py`.
Expected: `curl -s http://127.0.0.1:8585/api/v1/system/version` returns `"version":"2.0.2"`.

- [ ] **Step 2: Get one real table into local OpenMetadata with the current code**

Run (from `data_services/`): `python -m src.schema_registry.sync --department labour_department`.
Expected: summary with `0 failed`; config log line shows `ENVIRONMENT=local`. This table also serves as the "before" state (columns carry `MDSF.*` tags) for Task 4.

- [ ] **Step 3: Write and run the spike**

Script, using `load_env()` + `OPENMETADATA_HOST_PORT`/`OPENMETADATA_JWT_TOKEN` and raw `requests`:
1. Add `classification` (string) to type `tableColumn` exactly as `setup_custom_properties.setup()` does for `table`.
2. Pick one labour table; `PATCH /v1/tables/{id}` with `[{"op":"add","path":"/columns/0/extension","value":{"classification":"PII"}}]` (Content-Type `application/json-patch+json`).
3. `GET /v1/tables/{id}?fields=columns,extension` and print `columns[0].extension`.
4. PATCH the same path with value `{}`; GET again.

Expected: step 3 prints `{'classification': 'PII'}`; step 4 prints `{}` or no `extension`. **If step 3 fails (4xx, or value not stored): stop and report to the user — spec says this is the only no-go.** If `{}` is rejected, try `op: remove` on the path when the column has an extension, and record which shape works.

- [ ] **Step 4: Look in the UI**

Open `http://localhost:8585`, the table, the column patched in Step 3. Record where (column side panel / custom properties tab / nowhere) the value appears. Not appearing is **not** a stop (user decision 1b).

- [ ] **Step 5: Record the findings**

Write the patch shape that worked for set and for clear, and where the UI shows it, at the top of Task 3's Step 3 notes (edit this plan file) and in the commit message of Task 3. Do not commit the spike script.

---

### Task 2: Register the column property

**Files:**
- Modify: `data_services/src/schema_registry/openmetadata/publish.py` (add constant near `EXTRA_METADATA_PROPERTY`, line ~479)
- Modify: `data_services/src/schema_registry/openmetadata/setup_custom_properties.py:23-55`
- Test: `data_services/tests/test_setup_custom_properties.py`

**Interfaces:**
- Produces: `publish.COLUMN_CLASSIFICATION_PROPERTY: str = "classification"` (used by Task 3).

- [ ] **Step 1: Write the failing test**

In `test_setup_custom_properties.py`, extend the existing fake `get` with `if url.endswith("/types/name/tableColumn"): return _response({"id": "column-type"})`, then:

```python
def test_setup_adds_the_column_classification_property():
    # same fake get as above, plus tableColumn -> "column-type"
    ...
    added = {(c.args[0].rsplit("/", 1)[1], c.kwargs["json"][0]["value"]["name"]) for c in patch_call.call_args_list}
    assert ("column-type", "classification") in added
    value = next(c.kwargs["json"][0]["value"] for c in patch_call.call_args_list
                 if c.args[0].endswith("/column-type"))
    assert value["propertyType"]["name"] == "string"
    assert value["description"].startswith("MDSF per-field classification level")
```

Also add: `test_setup_skips_the_column_property_when_it_exists` — `customProperties` for `column-type` returns `[{"name": "classification"}]`; assert no PATCH call targets `/column-type`.

- [ ] **Step 2: Run to verify it fails**

Run: `python -m pytest tests/test_setup_custom_properties.py -q`
Expected: the two new tests FAIL (no PATCH to `column-type`); the existing test also fails on the unknown `tableColumn` URL only if the fake doesn't handle it — fix the fake, not the code.

- [ ] **Step 3: Implement**

Add `COLUMN_CLASSIFICATION_PROPERTY = "classification"` in `publish.py`; import it in `setup_custom_properties.py`; add its description (Global Constraints text) to `_DESCRIPTIONS`; append `("tableColumn", [COLUMN_CLASSIFICATION_PROPERTY])` to the `(entity, names)` loop. Update the module docstring to mention the column property.

- [ ] **Step 4: Run to verify it passes**

Run: `python -m pytest tests/test_setup_custom_properties.py -q`
Expected: all PASS.

- [ ] **Step 5: Commit**

```bash
git add data_services/src/schema_registry/openmetadata/publish.py data_services/src/schema_registry/openmetadata/setup_custom_properties.py data_services/tests/test_setup_custom_properties.py
git commit -m "feat(openmetadata): register a classification custom property on columns"
```

---

### Task 3: Publish classification to the column attribute instead of a tag

**Files:**
- Modify: `data_services/src/schema_registry/openmetadata/publish.py` — `_column_tags` (253-265), `_columns_for_put` (268-292, delete), `_prepare_table` (line ~1003), `_patch_table_fields` (807-875), `_ensure_tags_and_terms` (878-927), `_ensure_mdsf_levels` (773-802, delete), `_MDSF_LEVEL_DESCRIPTIONS` / `_MDSF_CLASSIFICATION` (163-178, delete if unused), comment block at 155-161.
- Test: `data_services/tests/test_openmetadata_publish.py`

**Interfaces:**
- Consumes: `COLUMN_CLASSIFICATION_PROPERTY` (Task 2); Task 1's recorded patch shape.
- Produces: per-table JSON-Patch containing, for every column index `i`, `/columns/{i}/extension` = `{"classification": "<value>"}` when the curated value is non-blank, else the clear shape from Task 1 (default `{}`).

- [ ] **Step 1: Write the failing tests** (in `test_openmetadata_publish.py`)

```python
def test_publish_table_puts_classification_in_the_column_extension(tmp_path):
    storage = _ingested_storage(tmp_path)
    client = _fake_client()
    publish_table(client, storage, "pwd.vishwakarma.tbd_confirm_with_pwd")
    body = _last_patch_body(client, "/tables/")
    assert body["/columns/0/extension"] == {}                                   # sno: no level
    assert body["/columns/1/extension"] == {"classification": "PII"}            # firm_name
    assert body["/columns/2/extension"] == {"classification": "Financial"}      # total_cost
    assert [[t["tagFQN"] for t in body[f"/columns/{i}/tags"]] for i in range(3)] == [
        [], ["FieldTag.Firm/Contractor-Identifier"], ["FieldTag.Financial"],
    ]

def test_publish_table_creates_no_mdsf_classification_or_tags(tmp_path):
    # created Classification requests == ["FieldTag"]; Tag requests == ["Firm/Contractor-Identifier", "Financial"]

def test_publish_table_clears_a_blanked_classification(tmp_path):
    # _run_with(... "beneficiary_email character varying(100), remarks text", category="CAT-3"); publish
    # -> "/columns/0/extension" == {"classification": "PII"}
    # _set_column_classification(storage, "pwd.vishwakarma.t1", "beneficiary_email", ""); publish again
    # -> "/columns/0/extension" == {}

def test_publish_rejects_an_unknown_classification_in_a_tampered_snapshot(tmp_path):
    # _set_column_classification(storage, "pwd.vishwakarma.t1", "remarks", "Secret")
    # pytest.raises(ValueError, match="Unknown classification 'Secret'")

def test_publish_keeps_a_cat_level_column_classification_as_text(tmp_path):
    # _set_column_classification(..., "beneficiary_email", "CAT-3") with dataset category CAT-3
    # publishes; "/columns/0/extension" == {"classification": "CAT-3"}
```

Also: in `test_publish_table_matches_column_tags_by_name_not_request_order` add `assert body["/columns/1/extension"] == {"classification": "PII"}` and `body["/columns/0/extension"] == {}`; in `test_publish_tables_batches_requests_and_preserves_per_table_results` assert each table's patch body has a `/columns/0/extension` key (bulk path).

- [ ] **Step 2: Run to verify they fail**

Run: `python -m pytest tests/test_openmetadata_publish.py -q`
Expected: new tests FAIL (no `/columns/N/extension` key; MDSF classification still created).

- [ ] **Step 3: Implement**

*(Task 1 findings, local OpenMetadata 2.0.2, 2026-12-11: set/change = `add` `/columns/<i>/extension` value `{"classification": "PII"}` → 200, stored; clear = same path, value `{}` → 200, stored as `{}`. The server does NOT validate column extension keys (an unknown `bogusProp` was accepted), so our publish-time validation is the only guard. UI location: not checked by the executor — for the user to look.)*

- `_column_tags(row)`: drop the `classification` branch.
- Delete `_columns_for_put()`; `_prepare_table` passes `columns` straight to `CreateTableRequest` (no MDSF label is produced any more, and the stored MDSF labels don't conflict with a submission that carries none).
- `_patch_table_fields`: in the per-column loop add `fields[f"columns/{index}/extension"]` from the curated row matched **by column name** (build `{row["name"]: row.get("classification", "").strip()}` from `curated_columns`), using `COLUMN_CLASSIFICATION_PROPERTY` as the key. Keep it in the same single patch request; the display-name retry path must keep it.
- `_ensure_tags_and_terms`: stop calling `_ensure_mdsf_levels`; instead reject any non-blank classification that is neither in `CLASSIFICATION_LEVELS` nor matches `_CATEGORY_RE`, with `ValueError(f"Unknown classification '{value}' -- allowed: {', '.join(CLASSIFICATION_LEVELS)}.")`.
- Delete `_ensure_mdsf_levels`, `_MDSF_LEVEL_DESCRIPTIONS`, `_MDSF_CLASSIFICATION` and update the comment at 155-161 and `_check_category_covers_columns`'s docstring ("published under the MDSF classification" → "published as the column's classification attribute").

- [ ] **Step 4: Update the existing tests that assert `MDSF.*` labels**

Every assertion listing `MDSF.<level>` in a column's tags drops that entry and, where the test is about the level, asserts the `/columns/N/extension` value instead: `test_publish_table_builds_full_entity_chain` (classification/tag request lists, patch tag lists), `test_publish_table_pushes_classification_and_glossary_term`, `test_publish_table_clears_stale_category_and_description_on_republish`, `test_publish_table_patches_column_tags_right_after_the_put`, `test_publish_table_patches_an_empty_tag_list_to_clear_a_stale_label`, `test_add_generated_tags_reach_openmetadata_and_stay_unique`, `test_publish_table_replaces_column_tags_instead_of_merging` (now: extension goes `PII` → `Internal`), `test_publish_table_matches_column_tags_by_name_not_request_order`. `test_ensure_classification_is_idempotent`: keep, rename its docstring to the FieldTag classification. Remove comments about the MDSF mutually-exclusive PUT workaround.

- [ ] **Step 5: Run to verify all pass**

Run: `python -m pytest tests/test_openmetadata_publish.py tests/test_setup_custom_properties.py -q`
Expected: all PASS. Then `grep -rn "MDSF\." src/schema_registry/openmetadata/` → no tagFQN construction left.

- [ ] **Step 6: Commit**

```bash
git add data_services/src/schema_registry/openmetadata/publish.py data_services/tests/test_openmetadata_publish.py
git commit -m "feat(publish): MDSF level goes to the column classification attribute, not a tag"
```

---

### Task 4: Live check on local OpenMetadata, docs, records

**Files:**
- Modify: `data_services/README.md` (Publishing section; where the attribute shows in the UI)
- Modify: `progress.md` (repo root), `WORK_RECORD.md` (repo root, untracked)

- [ ] **Step 1: Full suite**

Run (from `data_services/`): `python -m pytest tests/ -q`
Expected: all pass (MinIO integration tests skip unless `SDA_MINIO_INTEGRATION=1`).

- [ ] **Step 2: Republish the Task 1 department with the new code**

Run: `python -m src.schema_registry.sync --department labour_department` (re-add first if sync reports nothing to do: `add` each labour table per `catalog.yaml`, as the 2026-12-10 rule requires).
Expected: `0 failed`.

- [ ] **Step 3: Verify against the live local server**

Script (scratch): for every labour table, `GET /v1/tables/name/{fqn}?fields=columns,extension` and count columns whose `tags` contain a `tagFQN` starting `MDSF.` (expect **0**) and columns whose curated `classification` (latest snapshot in storage) is non-blank but `extension.classification` differs (expect **0**). Also check one column in the UI shows a single "Financial" chip.

- [ ] **Step 4: Docs and records**

README: in the publishing description, `classification` → column custom property `classification` (not an `MDSF.*` tag); note where the 2.0.2 UI shows it (Task 1 Step 4); note that other teams' departments keep `MDSF.*` tags until republished; note the website hand-off list from the spec. `progress.md`: status, files changed, commands run, local verification numbers, remaining work (merge, re-add our departments on `main`, tell full-stack dev, later remove unused `MDSF` classification from OpenMetadata). `WORK_RECORD.md`: dated entry with evidence.

- [ ] **Step 5: Commit**

```bash
git add data_services/README.md progress.md
git commit -m "docs: column classification attribute — README and progress"
```
