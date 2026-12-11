"""Field tags we generate ourselves: the one place `add` and `sync` fill them.

Departments do not send tags, so every column's tag is made here the first
time its data is processed:

  * `add` writes the generated tags into the stored input file;
  * `sync` (pipeline.run) fills any tag still blank after the previous
    snapshot and the submitted metadata are merged, and stores it in the
    curated snapshot, from where every later run carries it forward.

A tag a column already has is never replaced. The AI model is used when
ANTHROPIC_API_KEY or TAG_GENERATION_CLI is set; the shared privacy and naming
rules (ai_metadata.apply_rules) always run after it and fill whatever it left.
Columns nothing can tag stay blank and are named in a warning.

`ai_metadata` imports `pipeline`, so it is imported inside the functions.
"""

from __future__ import annotations

from src.schema_registry.curate import validate_tag
from src.utils.logger import get_logger

logger = get_logger(__name__)


def rule_tags(columns: list[dict]) -> dict[str, str]:
    """The tag the shared rules give each column, without any model call.

    Only columns the rules can tag are in the result. `sync` uses this to
    decide whether an unchanged table is worth re-processing."""

    from src.schema_registry import ai_metadata

    resolved, _ = ai_metadata.apply_rules(columns, [])
    return {column["name"]: column["tag"] for column in resolved if column.get("tag")}


def _usable_model_answer(drafted: list[dict], asked: set[str]) -> list[dict]:
    """The model's answers we can trust; the rest is dropped with a warning
    and left to the rules. A model answer must never fail the run: `sync`
    would then fail the same table, and call the model again, every time."""

    seen: dict[str, int] = {}
    for item in drafted:
        seen[item.get("name")] = seen.get(item.get("name"), 0) + 1
    usable, dropped = [], []
    for item in drafted:
        name, tag = item.get("name"), (item.get("tag") or "").strip()
        if name not in asked or seen[name] > 1 or (tag and not validate_tag(tag)):
            dropped.append(f"{name}={tag!r}")
        else:
            usable.append(item)
    if dropped:
        logger.warning(
            "Tag model gave unusable answer(s), using the shared rules for them instead: "
            + ", ".join(dropped)
        )
    return usable


def fill_missing_tags(
    columns: list[dict],
    submitted: dict[str, str],
    previous: dict[str, str],
) -> dict[str, str]:
    """Tags for the columns that have neither a submitted nor a previous tag.

    Given tags are validated (an unknown one raises ValueError) and never
    returned or changed. If the model is configured but fails, the rules
    still run, so a network outage costs tag quality, not the whole run."""

    from src.schema_registry import ai_metadata

    missing = []
    for column in columns:
        name = column["name"]
        given = (submitted.get(name) or "").strip()
        earlier = (previous.get(name) or "").strip()
        if given:
            if not validate_tag(given):
                raise ValueError(f"{name}: unknown tag {given!r}")
        elif earlier:
            if not validate_tag(earlier):
                raise ValueError(f"{name}: existing tag {earlier!r} is not in the approved vocabulary")
        else:
            missing.append(column)

    if not missing:
        return {}

    model_available = ai_metadata.has_model_provider()
    drafted: list[dict] = []
    if model_available:
        try:
            drafted = ai_metadata.draft_tags(missing)
        except Exception as exc:  # noqa: BLE001 -- fall back to the rules, keep going
            logger.warning(f"Tag model failed ({exc}); using the shared rules only")
    drafted = _usable_model_answer(drafted, {column["name"] for column in missing})
    resolved, _ = ai_metadata.apply_rules(missing, drafted)
    tags = {column["name"]: column["tag"] for column in resolved if column.get("tag")}
    untagged = [column["name"] for column in missing if column["name"] not in tags]
    if untagged:
        if drafted:
            logger.warning(f"Tag model left these fields untagged; review manually: {', '.join(untagged)}")
        elif not model_available:
            logger.warning(
                "No tag model configured; rule-based tagging left these fields untagged: "
                f"{', '.join(untagged)}. Set ANTHROPIC_API_KEY or TAG_GENERATION_CLI."
            )
        else:
            logger.warning(f"Rule-based tagging left these fields untagged: {', '.join(untagged)}")
    return tags
