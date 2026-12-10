"""Draft column descriptions and tags with a model, for a person to review.

    python3 -m src.schema_registry.ai_metadata samples/pwd_vishwakarma_full_raw_columns.txt

- Writes  <raw file>_metadata.csv  next to the raw file: name, business_description, tag.
  Review it, then load it with:  add <raw file> ... --metadata <that csv>
- Prints a suggested dataset description and classification. Nothing is
  written for them: copy them into catalog.yaml yourself once the dataset is there.
- PII and Sensitive tags are enforced by rules from the MeitY Model Data Sharing
  Framework (s5.1); shared registry rules fill other blank tags as reviewable
  suggestions. Any PII or Sensitive column forces the table to CAT-3 at minimum.
  A dataset's category is the HIGHEST across its tables, so take the maximum
  yourself when you enter it in catalog.yaml.

Only field names and types are sent to a model, never records. The API key is
preferred; when it is absent, TAG_GENERATION_CLI may name a JSON-array command
that reads the prompt on stdin and writes a JSON response to stdout.
`add` uses this provider order to fill missing tags. If neither provider is
configured, the shared deterministic tag rules still run.
"""

import argparse
import csv
import json
import os
import re
import subprocess
import sys
from pathlib import Path

from dotenv import load_dotenv

from src.schema_registry.add import guess_format
from src.schema_registry.curate import (
    KNOWN_TAGS as CURATED_KNOWN_TAGS,
    auto_tag,
    normalize_field_name,
    validate_tag,
)
from src.schema_registry.pipeline import parse_source
from src.utils.logger import get_logger

logger = get_logger(__name__)

MODEL = "claude-sonnet-5-5"
DEFAULT_DEFINITIONS = Path(__file__).resolve().parents[2] / "samples" / "cat_definitions.txt"
KNOWN_TAGS = tuple(CURATED_KNOWN_TAGS)
CATEGORY_ORDER = ["CAT-1", "CAT-2", "CAT-3", "CAT-4"]

# Framework s5.1 direct identifiers and quasi-identifiers -> PII.
# `ration` is anchored ((^|_)ration): as a bare alternative it matched the
# "ration" inside "regiSTRATION", so registration_id and
# vendor_registration_id were being tagged PII for a substring reason rather
# than because they identify anyone. Anchored, it still catches ration_card
# / rashan_card (and only those), and registration_no stays covered by its
# own alternative. `mobile_verified` is deliberately not excluded here --
# NOT_PII below handles it, because "mobile" is a match anywhere.
# These patterns are intentionally based on field meaning, not department
# names, so they also cover newly added schemas from other departments:
#   * a person's name in any role -- child, mother, husband, applicant,
#     account holder, teacher, officer or family head. The role word must sit
#     immediately before "name", so place and organisation names (district_name,
#     school_name, bank_name, village_name) stay out of it.
#   * identity and benefit documents -- a certificate, proof, receipt,
#     marksheet, card scan or passbook copy is the same disclosure as the
#     passport/Aadhaar it reproduces.
#   * the beneficiary chain's own identifiers -- parivar (household) id,
#     PFMS id, Aadhaar enrolment (eid) number, alternate id, school
#     enrolment number, health id -- each identifies one person exactly as
#     registration_no already did.
#   * the dwelling's street/house line, which is the residential address
#     s5.1 names, written one level finer.
#   * a scanned signature or thumb impression, a biometric under s5.1.
#   * uploaded documents and audit actor fields, which can carry a person's
#     identity even when a new schema uses an unfamiliar department prefix.
# A checklist flag (chk_bank_passbook) and a proof *type*
# (beneficiary_id_proof_type) are not the uploaded document or the number:
# document prefixes and file suffixes identify actual uploads, while ID rules
# name the exact column rather than matching every "beneficiary_id" field.
DIRECT_ID = re.compile(
    r"(^name$|farmer_name|father_name|vendor_name|hindi_(name|father_name|address)|"
    r"mobile|email|aadh?a{1,2}r|adhar|pan_?(no|number)|passport|voter|licen[cs]e|"
    r"account_no|account_number|registration_no|rashan|(^|_)ration|"
    r"application_(no|number|id)|(^|_)address$|date_of_birth|(^|_)dob$|^image$|photo|"
    r"(^|_)(first|middle|last|full|child|mother|parent|guardian|husband|wife|"
    r"beneficiary|applicant|student|candidate|patient|holder|account_holder|"
    r"bride|groom|teacher|employee|official|officer|principal|head|user|operator|"
    r"asha|anm|supervisor|hof|hos)_name($|_)|"
    r"parivar_id|pfms_beneficiary_id|(^|_)eid_(no|number)$|alt_id_no|enroll?ment_no|health_id|"
    r"street_house_no|house_building|passbook_(pdf_)?file|"
    r"_(cert|proof|receipt|card|marksheet|id|pdf)_file$|"
    r"(^|_)(epic_no|hrn_no|doc_ref_no|bpl_card_no|job_card_no)$|"
    r"(^|_)sign_thumb|"
    r"(^|_)(student|teacher)_(national_)?code$|(^|_)admission_number$|"
    r"(^|_)doc_(?!id($|_)|name($|_))[a-z0-9_]+|"
    r"(^|_)(attached_file|upload_document|bill_upload)$|"
    r"(^|_)(created|modified|updated|deleted|assigned|approved|reviewed|"
    r"verified|uploaded|rejected|cancelled|processed|entered)_by$|"
    r"(^|_)assign(ed)?_(by|to)$|"
    r"(^|_)(biometric|fingerprint|iris)($|_))",
    re.I,
)
NOT_PII = re.compile(
    r"mobile_verified|caste_application_(no|number|id)",
    re.I,
)  # verification flag / caste-record reference, not a direct identifier
# Sensitive attributes include demographic, health, justice, education and
# welfare information found across department schemas. Social-group labels
# match aggregate workforce/household measures, not unrelated SC/ST tokens.
SENSITIVE = re.compile(
    r"(caste|religion|disab|health|criminal|migrat|gender|(^|_)sex($|_)|"
    r"immuni[sz]|vaccin|pregnan|(^|_)dose(_|$)|(^|_)lmp(_|$)|blood_?group|"
    r"social_category|caste_category|caste_desc|category_desc|living_status|"
    r"marital_status|cwsn|minority|(^|_)bpl($|_)|(^|_)token($|_)|"
    r"(^|_)(academic_record|exam_score|marks_obtained|attendance_record)($|_)|"
    r"(^|_)(sc|st|sts|others|women)(_|$).*"
    r"(workers?|jobcards?|accounts?|beneficiaries|registered|active|cumul)|"
    r"(?=.*(^|_)(sc|st|sts|others|women)(_|$))"
    r"(^|_)(workers?|jobcards?|accounts?|beneficiaries|registered|active|cumul)(_|$)|"
    r"(^|_)(join_acc_women|total_acc_women)$)",
    re.I,
)


def _prompt(columns: list[dict], definitions: str | None) -> str:
    fields = "\n".join(f"- {c['name']} ({c['data_type']})" for c in columns)
    category = (
        f'"category": the one dataset classification that fits, chosen only from these definitions:\n{definitions}'
        if definitions else '"category": "" (no definitions were given)'
    )
    return f"""You are documenting a government department's database table for a data catalogue.
From the field names and types only, return JSON with:
- "columns": a list with one object per field: {{"name": <exactly as given>, "business_description": <one plain sentence>, "tag": <short label or "">}}.
  Use only these approved tags: {", ".join(KNOWN_TAGS)}. Use Identifier for non-personal IDs, Administrative-Unit for administrative geography, Quantity for counts, and Remarks for notes. Leave tag "" if none fits. If a name is unclear, say so in the description rather than guessing.
  Write in plain Indian English (metre, organisation, programme, centre) and never mix in the US spelling of the same word. Write "up to", not "upto", and "to date", not "todate". Do not repeat a word within a sentence, do not copy citation markers such as [cite: 139], and do not reuse the field label as the description.
  Use PII for a direct person/account identifier, including names in person roles, national/student/teacher IDs,
  government identity or benefit-document numbers, uploaded identity documents, biometric data, contact details,
  residential addresses, dates of birth, bank account numbers, and application numbers. Place and organization
  names (such as district_name and school_name) are not personal names. registration_id /
  vendor_registration_id are internal keys, not identifiers, and a verification flag such as mobile_verified
  is not the number it refers to -- neither is PII. A field such as created_by
  or uploaded_by can itself identify an operator and is treated as PII.
  Use Sensitive for caste, religion, gender, health, disability, criminal record, migration status, and
  similarly sensitive demographic, welfare, or individual education attributes.
  PII and Sensitive are re-applied from the MDSF s5.1 rules after you answer. Other blank tags are filled
  from the shared registry's extensible name rules; an explicit approved tag is preserved.
- "dataset": {{"description": <one or two sentences on what the table holds>, {category}, "reason": <one line>}}
Return only the JSON.

Fields:
{fields}"""


def _tag_prompt(columns: list[dict]) -> str:
    fields = "\n".join(f"- {c['name']} ({c.get('data_type', 'unknown')})" for c in columns)
    return f"""Classify these database fields using only their names and data types.
Return JSON with a "columns" list containing one object per field:
{{"name": <exact field name>, "tag": <approved tag or "">}}.
Use only these tags: {", ".join(KNOWN_TAGS)}. Do not invent new tags.
Use PII for direct person/account identifiers and Sensitive for sensitive
personal attributes. Leave the tag empty when none fits. Do not include
sample records or infer values from data.

Fields:
{fields}"""


class ModelProviderUnavailable(RuntimeError):
    """Neither an API key nor a configured CLI model is available."""


def has_model_provider() -> bool:
    return bool(
        os.environ.get("ANTHROPIC_API_KEY", "").strip()
        or os.environ.get("TAG_GENERATION_CLI", "").strip()
    )


def _model_text(prompt: str, max_tokens: int = 16000) -> str:
    api_key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if api_key:
        import anthropic  # not needed by the rest of the pipeline

        reply = anthropic.Anthropic(api_key=api_key).messages.create(
            model=MODEL, max_tokens=max_tokens, messages=[{"role": "user", "content": prompt}]
        )
        if reply.stop_reason == "max_tokens":
            raise RuntimeError("Response was cut off; split the table into smaller files or raise max_tokens")
        return reply.content[0].text

    raw_command = os.environ.get("TAG_GENERATION_CLI", "").strip()
    if not raw_command:
        raise ModelProviderUnavailable(
            "Tag generation needs ANTHROPIC_API_KEY or TAG_GENERATION_CLI; "
            "rule-based tags can still be applied."
        )
    try:
        command = json.loads(raw_command)
    except json.JSONDecodeError as exc:
        raise ValueError("TAG_GENERATION_CLI must be a JSON array of executable and arguments") from exc
    if not isinstance(command, list) or not command or not all(isinstance(part, str) and part for part in command):
        raise ValueError("TAG_GENERATION_CLI must be a non-empty JSON array of non-empty strings")

    uses_prompt_argument = any("{prompt}" in part for part in command)
    command = [part.replace("{prompt}", prompt) for part in command]
    result = subprocess.run(
        command,
        input=None if uses_prompt_argument else prompt,
        text=True,
        encoding="utf-8",
        capture_output=True,
        timeout=180,
        check=False,
    )
    if result.returncode:
        raise RuntimeError(f"TAG_GENERATION_CLI exited with status {result.returncode}")
    return result.stdout


def _response_json(text: str) -> dict:
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < start:
        raise ValueError("Model response did not contain a JSON object")
    return json.loads(text[start:end + 1])


def draft(columns: list[dict], definitions: str | None) -> dict:
    return _response_json(_model_text(_prompt(columns, definitions)))


def draft_tags(columns: list[dict]) -> list[dict]:
    result = _response_json(_model_text(_tag_prompt(columns), max_tokens=4000))
    drafted = result.get("columns")
    if not isinstance(drafted, list):
        raise ValueError('Model response must contain a "columns" list')
    if any(
        not isinstance(item, dict)
        or not isinstance(item.get("name"), str)
        or not isinstance(item.get("tag", ""), str)
        for item in drafted
    ):
        raise ValueError('Each model column result must contain a string "name" and optional string "tag"')
    return drafted


def apply_rules(columns: list[dict], drafted: list[dict]) -> tuple[list[dict], list[str]]:
    """Privacy rules override the model; shared tag rules fill only blank tags.

    Also adds an entry for any field the model skipped, so the rules still cover it.
    Returns (drafted, names whose tag the rules changed) so the changes can be reviewed.
    """

    by_name = {d.get("name"): d for d in drafted}
    changed: list[str] = []
    for c in columns:
        d = by_name.setdefault(c["name"], {"name": c["name"], "business_description": "", "tag": ""})
        name = c["name"]
        normalized_name = normalize_field_name(name)
        if DIRECT_ID.search(normalized_name) and not NOT_PII.search(normalized_name):
            new = "PII"
        elif SENSITIVE.search(normalized_name):
            new = "Sensitive"
        else:
            new = d.get("tag") or auto_tag(name) or ""

        old = d.get("tag") or ""
        if old != new:
            changed.append(f"{name}: '{old}' -> {new}")
        d["tag"] = new
        if new and not validate_tag(new):
            raise ValueError(
                f"{name}: unknown tag {new!r} -- allowed tags are "
                f"{', '.join(KNOWN_TAGS)}."
            )
    return list(by_name.values()), changed


def category_floor(drafted: list[dict], model_category: str | None) -> str:
    """Never accept a category lower than the data allows: any PII or Sensitive column means CAT-3."""

    floor = "CAT-3" if any(d.get("tag") in ("PII", "Sensitive") for d in drafted) else "CAT-1"
    if model_category not in CATEGORY_ORDER:
        return floor
    return max(model_category, floor, key=CATEGORY_ORDER.index)


def write_csv(path: Path, columns: list[dict], drafted: list[dict]) -> int:
    """One row per raw field, in the raw file's order; a field Claude skipped is left blank."""

    by_name = {d.get("name"): d for d in drafted}
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["name", "business_description", "tag"])
        for c in columns:
            d = by_name.get(c["name"], {})
            writer.writerow([c["name"], d.get("business_description", ""), d.get("tag", "")])
    return sum(1 for c in columns if not by_name.get(c["name"], {}).get("business_description"))


def _main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="python3 -m src.schema_registry.ai_metadata", description=__doc__.split("\n\n")[0])
    parser.add_argument("raw_file")
    parser.add_argument("--cat-definitions", default=str(DEFAULT_DEFINITIONS),
                        help="text file describing CAT-1 to CAT-4 (default: samples/cat_definitions.txt)")
    args = parser.parse_args(argv)

    load_dotenv()
    raw = Path(args.raw_file)
    if not raw.is_file():
        raise FileNotFoundError(f"No such file: {raw} -- check the path")
    columns = parse_source("", raw.stem, guess_format(raw.name), raw.read_text(encoding="utf-8-sig"))
    definitions_file = Path(args.cat_definitions)
    definitions = definitions_file.read_text(encoding="utf-8") if definitions_file.is_file() else None

    logger.info(f"Asking the configured model about {len(columns)} field(s) (names and types only)...")
    result = draft(columns, definitions)

    drafted, changed = apply_rules(columns, result.get("columns", []))
    out = raw.with_name(f"{raw.stem}_metadata.csv")
    undescribed = write_csv(out, columns, drafted)
    print(f"\nColumn descriptions and tags -> {out}  ({len(columns) - undescribed} of {len(columns)} described)")
    print("Review it, then:  add <raw file> ... --metadata", out)
    if changed:
        print(f"\nTags set or changed by the framework rules ({len(changed)}), please review:")
        for line in changed:
            print(f"  {line}")

    ds = result.get("dataset", {})
    category = category_floor(drafted, ds.get("category"))
    print("\nDataset (enter these in catalog.yaml yourself):")
    print(f"  description: {ds.get('description', '')}")
    print(f"  category:    {category}  (model said: {ds.get('category') or 'none'})")
    print(f"  why:         {ds.get('reason', '')}")
    print("  note:        a dataset's category is the highest across all its tables")
    return 0


if __name__ == "__main__":
    from src.utils.cli import run_cli

    sys.exit(run_cli("ai_metadata", _main, sys.argv[1:]))
