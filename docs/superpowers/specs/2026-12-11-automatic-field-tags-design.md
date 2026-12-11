# Automatic field tags on first processing: design

Date: 2026-12-11. Status: approved, then **changed by the user during the build** (below).
Size: small change (short design).

## Decision change (user, 2026-12-11, during the build)

"Only the `add` command creates the tags, but it creates and fills tags for
every department and every file type. `sync` will not add any tags; it
continues to work as it did before. The time-consuming task of adding tags
remains with `add` only."

So Design items 3 and 4 below (sync fills blanks; sync re-processes stored
untagged tables) were built, reviewed and then **reverted**. What ships:
item 1 (shared tagger, `tagging.fill_missing_tags`), item 2 (Labour field
dictionaries), plus Irrigation field dictionaries, which `add` also skipped.
Files already stored untagged get tags by being added again.

## Why

Every column must carry a field tag (team rule, 2026-12-10). We make the tags
ourselves; departments do not send them. Today tags are made in one place
only, `add`, and only for some file shapes. A file that never went through
that step stays untagged forever, and `sync` will not notice:

- Labour's field dictionaries skip tag generation in `add` (the
  `labour_department` branch in `add.py` validates and returns before the
  step that fills tags). All 108 Labour columns were untagged until they were
  hand-tagged on 2026-12-11.
- Files added before PR #80 (2026-12-10) were never tagged. Local storage
  today: Rural Development 0 of 96 columns tagged, Basic Education 4 of 50,
  Health 31 of 56, Women & Child Development 72 of 206.
- `sync` never makes tags (switched off on purpose in `curate.py`), and it
  skips any table whose input file has not changed, so an untagged table
  stays untagged however often `sync` runs.

The user wants tagging to be part of the workflow: it starts automatically
the first time data is processed, with no one having to remember to trigger
it.

## Goals

- Every way data enters (`add` of any file shape, `sync` of a new or changed
  file) fills in missing tags automatically.
- Tables already in storage with blank tags get them on the next ordinary
  `sync` of their department, with no re-`add` and no special flag.
- A tag, once set, is kept on every later run (the existing carry-forward).

## Non-goals

- *Which* tag a column gets. That is the 2026-12-10 field tag dictionary
  design. This design calls whatever tagger exists (AI model when
  `ANTHROPIC_API_KEY`/`TAG_GENERATION_CLI` is set, otherwise the shared
  rules) and is unchanged when that design swaps in a better no-AI tagger.
- The column classification attribute (left as `extension.classification`;
  user, 2026-12-11: no renaming).
- Irrigation's field-dictionary parser, which already suggests `auto_tag()`
  for blank cells at parse time. It keeps doing that.
- The website and `apps/api`.

## Anti-goals

- Overwriting a tag a column already has (submitted, previous, or hand-set).
- `sync` stops being a no-op on a second run (re-processing the same table
  every time because some column can never be tagged).
- Tagging anything outside the approved vocabulary (`KNOWN_TAGS`).

## Approaches considered

1. `add` only, every file shape. Simplest, but files already in storage stay
   untagged until someone re-adds each one.
2. `sync` only, on first processing. Catches everything already stored, but
   files sit untagged in storage until the next sync.
3. **Both (chosen by the user).** `add` tags every new file; `sync` fills any
   column still blank as a safety net. Neither path can leave a column blank
   that the tagger can fill.

## Design

1. **One shared tagger call.** `add.py`'s `_tags_for_missing_columns` moves
   to a new module `src/schema_registry/tagging.py` as
   `fill_missing_tags(columns, submitted, previous) -> dict[str, str]`, with
   the same behaviour (validate given tags, model if configured, then the
   privacy and naming rules, warn about anything left blank). `add.py` and
   `pipeline.py` both call it. Imported inside functions, because
   `ai_metadata` already imports `pipeline`.

2. **`add`: Labour field dictionaries are tagged** like every other field
   dictionary (`_field_dictionary_with_tags`), so the stored input file
   carries the tags.

3. **`sync` (pipeline.run): fill blanks after the merge.** After the previous
   snapshot and the submitted metadata are merged, every column whose tag is
   still blank goes to the tagger. Generated tags are written into the new
   curated snapshot, so the next run carries them forward like any other
   answer. The log says how many were generated and names the columns left
   blank. The department's input file is not rewritten by `sync`.

4. **`sync` re-processes an unchanged table that the tagger can now fill.**
   The change check (`_table_needs_ingest`, and the field-dictionary check)
   gains one more reason: "the latest curated snapshot has blank tags that
   the rules can fill". The check uses the rules only (no model call, no
   network), so it is cheap and deterministic. After that run the rules have
   nothing left to fill, so a second `sync` is still a no-op. `--dry-run`
   shows the reason ("N untagged columns can be tagged").

5. **Nothing else changes.** `--reclassify` keeps its meaning; publishing is
   untouched; columns nothing can tag stay blank and are named in the log.

## Calls I made (check these)

- `sync` tags blanks in the curated snapshot only, not in the department's
  input file. Rewriting stored inputs from `sync` would change what `add`
  archived as the submission.
- The "can fill now" check uses rules only, even when a model is
  configured. A model-only fill would need a model call on every `sync`
  just to decide whether to re-process.
- With a model configured, a `sync` that re-processes a table calls it once
  for that table's blank columns. Without one, rules only (as `add` does).

## Testing

- `add` of a Labour field dictionary with no `tag` column stores a file
  with tags filled.
- `pipeline.run` fills a blank tag, keeps an existing one, and leaves an
  untaggable column blank.
- `sync` re-processes an unchanged table whose snapshot has a rule-fillable
  blank tag, and a second `sync` reports it unchanged.
- Live check on local storage: one `sync --department` for a department
  with blank tags, then read back from local OpenMetadata.

## Left for later

- PWD and other teams' departments get tags the next time their owners
  sync; we do not sync them.
- On Dev, the first `sync` of each of our departments after merge fills
  their blanks.
