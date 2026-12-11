"""Field tags we generate ourselves -- made by `add`, and only by `add`.

Departments do not send tags, so `add` fills every missing tag in the file it
stores, for every file shape (single tables, field dictionaries, Labour's and
Irrigation's dictionaries). `sync` never makes tags: it publishes what the
stored file and the previous snapshot say (user decision, 2026-12-11 -- the
slow tagging work stays in `add`).

A tag a column already has is never replaced. The AI model is used when
ANTHROPIC_API_KEY or TAG_GENERATION_CLI is set; the shared privacy and naming
rules (ai_metadata.apply_rules) always run after it and fill whatever it left,
and an unusable or failed model answer falls back to them. Columns nothing
can tag stay blank and are named in a warning.

`ai_metadata` imports `pipeline`, so it is imported inside the functions.
"""

from __future__ import annotations

from src.schema_registry.curate import validate_tag
from src.utils.logger import get_logger

logger = get_logger(__name__)


def _usable_model_answer(drafted: list[dict], asked: set[str]) -> list[dict]:
    """The model's answers we can trust; the rest is dropped with a warning
    and left to the rules, so one bad answer never fails an `add`."""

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
    still run, so a network outage costs tag quality, not the whole add."""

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
