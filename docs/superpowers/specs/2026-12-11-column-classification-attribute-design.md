# Column Classification as its own attribute — design

**Date:** 2026-12-11
**Status:** draft, waiting for approval

## Why

Every column can carry two labels that OpenMetadata shows in the same
**Tags** list as chips showing only the short name:

- `tag` (field type) → `FieldTag.<value>`
- `classification` (MDSF sensitivity level) → `MDSF.<value>`

Both vocabularies contain `Financial` and `PII` (`curate.py`: `KNOWN_TAGS`
and `CLASSIFICATION_LEVELS`), and the name rules that fill them match nearly
the same words. So a column like `pwd.vishwakarma.HQ Data.goamount_shashan`
shows two "Financial" chips that look like a duplicate (34 of 213 columns in
HQ Data on Dev; across the stale local copy, 72 PII+PII and 58
Financial+Financial out of 972 columns).

The user wants the two kept apart **in OpenMetadata itself**: field type
stays a tag, and the MDSF level becomes a separate, third place on the
column — a **Classification** attribute.

## Goals

- Each column in OpenMetadata has a **Classification** custom property
  holding its MDSF level (Public / Internal / Confidential / Restricted /
  PII / Financial / Health), set by the pipeline.
- MDSF levels no longer appear in a column's Tags.
- Clearing `classification` in the curated data clears the attribute in
  OpenMetadata (same "blank means cleared" rule `sync` follows everywhere).

## Non-goals

- **Any change to `apps/web` or `apps/api`** (user, 2026-12-11: web work is
  done by the team's full-stack developer). See "Hand-off to the full-stack
  developer" for what they will notice.
- Changing the FieldTag vocabulary or rules. `Financial`/`PII` stay valid
  field tags.
- Changing the curated CSV format. `classification` stays a column in the
  curated schema; only where it lands in OpenMetadata changes.
- Dataset-level `category` (CAT-1..CAT-4, `DataSensitivity.*` on the
  Database). Untouched.
- Moving glossary terms.

## Anti-goals

- A republished column loses its MDSF tag but never gets the attribute
  value — its classification would vanish from OpenMetadata.
- A republished column showing the level in both places.
- Breaking the "every column gets a tag" rule — FieldTag behaviour is
  unchanged.

## Constraints

- OpenMetadata server and SDK are 2.0.2. Verified on Dev (read-only):
  the `tableColumn` entity type exists and has no custom properties yet; the
  SDK `Column` model has an `extension` field.
- Custom properties are entity-*type* changes, made by
  `openmetadata/setup_custom_properties.py` (already does this for Database
  and Table properties, all `string` type). `sync` runs it every time it
  connects (`sync.py:631`), so no manual step per instance.
- OpenMetadata's PUT merges `extension`; only a JSON-Patch makes a changed
  or cleared value stick (see `_replace_entity_fields`, `_patch_table_fields`).
- Branch decides environment: build and verify on a feature branch against
  local MinIO + local OpenMetadata first; Dev only from `main`.
- PWD (`pwd`) and some other departments are owned by other teams. Their
  tables only change in OpenMetadata when they are republished.

## Approaches considered

1. **Free-text (`string`) custom property on columns — chosen by the user.**
   Same property type every existing custom property in this project uses.
   OpenMetadata does not check the value; our pipeline already does
   (`curate.validate_classification`, plus the publish-time check below).
   A person typing in the OpenMetadata UI could enter anything, but the
   next `sync` overwrites UI edits anyway.
2. **Dropdown (`enum`) custom property.** OpenMetadata would enforce the 7
   values. Not chosen.
3. **Both for a while** (attribute added, MDSF tags kept until the web app
   switched). Not chosen: the duplicates would stay visible meanwhile.

## Decisions from the user (2026-12-11)

- **If OpenMetadata 2.0.2 stores the value but its UI doesn't display it on
  the column, go ahead anyway** (value still stored in OpenMetadata and
  reachable through its API).
- **No web or API changes** in this work, including no new Explore filter.
- **Nobody outside the team reads the MDSF tags**: the data is worked on only
  by the team (2 data engineers, 1 full-stack developer); it comes from the
  on-field team. Dev OpenMetadata check (read-only, 2026-12-11) agrees: none
  of its 18 access policies has a tag-based condition and no alert
  subscription mentions `MDSF`.

## Design

### OpenMetadata setup

`setup_custom_properties.py` also adds a `string` custom property to the
`tableColumn` entity type:

- name: `classification`
- description: "MDSF per-field classification level (Public, Internal,
  Confidential, Restricted, PII, Financial, Health). Set by the
  schema-registry pipeline."

Re-running stays safe (skips existing properties).

### Publishing (`data_services/src/schema_registry/openmetadata/publish.py`)

- `_column_tags()` stops emitting `MDSF.<level>` labels. It still emits
  `FieldTag.*` and `BusinessGlossary.*`.
- In `_patch_table_fields()`, every column gets
  `columns/<i>/extension` = `{"classification": "<level>"}`, or `{}` when
  the curated value is blank, so a cleared value clears. Same `add`-op patch
  the column tags already use, in the same request.
- Because `_column_tags()` no longer produces MDSF labels and the existing
  patch replaces each column's whole tag list, the **next publish of a table
  removes its old MDSF tags automatically**. No separate clean-up step.
- Publish-time validation: an unknown `classification` value (not in
  `CLASSIFICATION_LEVELS`) fails the table publish with a clear message,
  like unknown tags do today in `_ensure_tags_and_terms`. This replaces the
  check OpenMetadata used to do for us by rejecting unknown MDSF tags.
- `_ensure_mdsf_levels()` is no longer called from publishing. The `MDSF`
  Classification and its tags stay in OpenMetadata (unused) until every
  department has republished; removing them is a later, separate step.
- `_PUBLISHED_ELSEWHERE` keeps `classification` (it is published, just
  somewhere else), so `extraMetadata` doesn't change.

### Rollout

1. **Go/no-go check first, before the rest of the build:** on a feature
   branch against local OpenMetadata 2.0.2, add the `tableColumn` property,
   publish one table, and confirm the value is stored via the table
   JSON-Patch. Note where (or whether) the OpenMetadata UI shows it; not
   showing it does not stop the work (user decision). If the value can't be
   stored at all, stop and bring that back to the user.
2. Build the rest, run tests, and `add` + `sync` one of our departments
   against local MinIO + local OpenMetadata.
3. Merge to `main`. No manual setup on Dev (`sync` runs it).
4. Re-add and sync our departments (already required by the 2026-12-10
   "every column gets a tag" rule), each scoped with `--department`.
5. Other teams' departments (e.g. `pwd`) switch over when their owners
   republish.
6. Update `data_services/README.md` and `progress.md`; tell the full-stack
   developer (below).

### Hand-off to the full-stack developer

Nothing in `apps/` is changed here, but once a table is republished:

- Its columns' `tags` no longer contain `MDSF.*`; the level is at
  `columns[].extension.classification`.
- The website table page's Tags column stops showing the MDSF level.
- The "sensitive columns" count (`isSensitiveTag` over `col.tags`,
  `apps/web/src/utils/format.ts:147`) no longer sees `MDSF.PII` /
  `Confidential` / `Restricted`; columns tagged only that way drop out of
  the count (FieldTag `PII`/`Sensitive` still count).
- MDSF values disappear from the Explore Tags filter
  (`visibility.table_tags()`).
- The data-dictionary CSV's `data_classification` cell
  (`apps/api/src/openmetadata/routers/registry.py:863`) is blank today
  already; it could now be filled from `column.extension.classification`.

### Tests (`data_services/tests/`)

- Publish: a column with `classification` gets `extension.classification`
  and no MDSF tag; a blank `classification` sends `{}`; an unknown level
  fails the publish.
- Setup: `tableColumn` property is added once and skipped on re-run.
- Existing tests that expect `MDSF.*` labels updated.

## Left to the builder

- Exact JSON shape OpenMetadata 2.0.2 accepts for a column's `extension`
  via JSON-Patch (verify live on local OpenMetadata).
- Where the 2.0.2 UI shows column custom properties (record it in the
  README).
- Whether `_columns_for_put()` keeps stripping stale `MDSF.*` labels from
  the PUT during the transition (likely yes: a table still carrying an old
  MDSF tag must not hit the mutually-exclusive 400) or the code can go.
