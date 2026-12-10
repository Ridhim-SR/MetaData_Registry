"""Turn the Labour Department's Field Level Schema workbooks into Field Dictionary CSVs.

Three workbooks make up the 2026-12 delivery, one per dataset:

* ``Notice_of_Occupation_Field_Level_Schema.xlsx``
* ``Form_1_Factory_Rooms_Field_Level_Schema.xlsx``
* ``Field_Level_Schema_UP_Shops_Act.xlsx``

Each is ONE worksheet whose rows are the fields of that dataset. There is no
table-name column, no blank separator row and no section heading.

**One table per workbook, named after the dataset (department team, 2026-12-09).**
Each workbook is its own dataset holding a single table whose id is the dataset
id (``notice_of_occupation.notice_of_occupation``, ...). The schemas were
extracted from public sources. The revised workbooks (``Datasets/Labour-new``)
drop the four repeated parent-key rows (``application_id`` x3,
``form_submission_id`` x1) the first delivery had, so every field name is
unique within its sheet and nothing has to be renamed. This replaces the
one-table-per-entity split of 2026-12-08. ``DATASETS`` pins each workbook's
first field and field count; a workbook that no longer matches -- or that
repeats a field name -- is refused rather than published half-right. No field
is dropped, renamed or reordered.

**Classification is generated, not copied (our decision, 2026-12-07).**
The workbook answers ``Availability (Public/Internal)`` per field. That column is
preserved in the CSV for traceability but is deliberately NOT turned into a
sensitivity label: the department's answer was given for a different question
than the one our catalogue asks, and mapping it would publish a judgement nobody
made. This is a documented exception to "a department's own answer wins".

``REVIEWED_CLASSIFICATION`` below carries a human-reviewed level for every field
whose name the automatic rules get wrong or cannot decide. It exists because the
name-based rules are not good enough here in either direction: they mark business
names and pincodes as PII, and they leave ~45% of this delivery blank ("not
classified yet"). All 108 fields are now decided: 73 come from the reviewed table,
the rest from ``curate.auto_classify()``. Reviewed 2026-12-07; see README,
"Labour Department delivery — 2026-12".

**Sample values are preserved, not published.** ``Sample Value/Example`` holds
production-looking records (names, a masked Aadhaar, mobile numbers, addresses);
the department confirmed on 2026-12-10 that they are made up, not real. The CSV is the source of truth and keeps the column, so the values stay available
in storage; the catalogue never shows it, because the shared field-dictionary
parser does not read that header. ``Allowed Code sets/Values``, ``Length``,
``Field Label (English)`` and ``Availability (Public/Internal)`` are kept for the
same reason: source fidelity in storage, invisible downstream.
"""

from __future__ import annotations

import argparse
import csv
import re
from pathlib import Path
from typing import NamedTuple

from src.schema_registry.curate import CLASSIFICATION_LEVELS
from src.schema_registry.parsers.field_dictionary_parser import parse_format_full
from src.schema_registry.text_quality import ERROR, Issue, lint_identifier, lint_text
from src.utils.logger import get_logger

logger = get_logger(__name__)

# Source header -> the header the shared field-dictionary parser reads. Every
# other source column is copied under its own name, unchanged: the parser
# ignores headers it does not know, so nothing has to be deleted to keep a
# column out of the catalogue.
_RENAMED_HEADERS = {
    "Dataset Field / Variable/Column": "Dataset Field",
    "Field Label (Hindi/Regional Language)": "name_hindi",
    "Data/Field/Column Description": "Data Description",
    "Format/Data Type": "Format",
}

# Source columns that must exist for the workbook to be this layout at all.
_FIELD_HEADER = "Dataset Field / Variable/Column"
_DESCRIPTION_HEADER = "Data/Field/Column Description"
_FORMAT_HEADER = "Format/Data Type"
_MANDATORY_HEADER = "Mandatory (Y/N)"

# Written first, then the source columns in their original order.
_EXTRA_HEADERS = ("Dataset Name", "Classification")


class DatasetConfig(NamedTuple):
    """One workbook = one dataset = one table, whose id is ``dataset``.

    ``first_field`` and ``field_count`` pin the revised 2026-12-09 workbook:
    they are facts about this delivery, not something the file can prove, so a
    reshaped sheet fails loudly instead of being published half-right.
    """

    dataset: str
    name: str
    workbook: str
    first_field: str
    field_count: int


# Verified against the revised workbooks in Datasets/Labour-new (2026-12-09),
# which dropped the repeated parent keys: 44 / 28 / 36 fields, every name
# unique within its sheet. A department that adds or removes a field changes a
# count, and the reader refuses.
DATASETS: tuple[DatasetConfig, ...] = (
    DatasetConfig(
        dataset="notice_of_occupation",
        name="Notice of Occupation",
        workbook="Notice_of_Occupation_Field_Level_Schema.xlsx",
        first_field="application_id",
        field_count=44,
    ),
    DatasetConfig(
        dataset="rooms_in_factory",
        name="Rooms in Factory",
        workbook="Form_1_Factory_Rooms_Field_Level_Schema.xlsx",
        first_field="form_submission_id",
        field_count=28,
    ),
    DatasetConfig(
        dataset="shops_and_commercial_establishment_registration",
        name="Shops and Commercial Establishment Registration",
        workbook="Field_Level_Schema_UP_Shops_Act.xlsx",
        first_field="application_id",
        field_count=36,
    ),
)

# Every field whose level a human has decided, keyed dataset -> the
# department's own field name. Reviewed by the team on 2026-12-07 against the
# seven MDSF levels in curate.CLASSIFICATION_LEVELS; on 2026-12-08 four
# name-rule false positives were also corrected
# (``effluent_approving_authority_name``, ``principal_product_name``,
# ``factory_registration_no``, ``room_name``). Flattened from
# dataset -> table -> field on 2026-12-09 when each workbook became a single
# table; no level changed. Business names and addresses
# (``factory_name``, ``establishment_address``, ...) are deliberately left to
# the rules (PII): whether a firm's name is personal is a policy call made for
# every department in curate.py, not per delivery.
#
# Why this list exists at all, when curate.auto_classify() is the normal route:
#
#   * the name rules mark business names and pincodes as PII
#     (``factory_name``, ``establishment_pincode``, ``principal_product_name``);
#   * they return "" -- "not classified yet" -- for 50 of these 108 fields,
#     because a factory room's dimensions and an application's fee challan
#     match no rule anywhere else in the catalogue.
#
# A blank is not a safe default here: it publishes a CAT-3, PII-bearing dataset
# with nearly half its columns unlabelled. So the levels are stated below and
# everything not listed still falls through to auto_classify().
#
# Individual notes, where the choice is not obvious from the description:
#   * ``mfg_process_*``: the factory's actual production method -- commercially
#     sensitive, not personal, hence Confidential rather than Internal.
#   * ``factory_police_station``: a location descriptor, the same family as
#     ``factory_district_code`` / ``factory_tehsil_code``, which the rules
#     already mark Public.
#   * ``remarks`` (rooms): free text written by an inspector, which can hold
#     anything including personal observations, so it is held at Confidential.
#   * ``owner_title``: a salutation ("Shri"/"Smt"), i.e. part of a person's name.
#   * ``treasury_challan_*`` and ``annual_production_value_rs``: payment and
#     turnover figures, so Financial.
REVIEWED_CLASSIFICATION: dict[str, dict[str, str]] = {
    "notice_of_occupation": {
        # personal data -- signatures identify a person as directly as a name
        "occupier_signature_file": "PII",
        "manager_signature_file": "PII",
        "owner_signature_file": "PII",
        # reviewed 2026-12-07
        "application_type": "Public",
        "factory_licence_number": "Internal",
        "factory_police_station": "Public",
        "mfg_process_last_12_months": "Confidential",
        "mfg_process_next_12_months": "Confidential",
        "max_workers_proposed_any_day": "Internal",
        "max_workers_employed_last_12m": "Internal",
        "workers_to_be_employed_ordinarily": "Internal",
        "power_nature_and_installed_hp": "Internal",
        "max_power_proposed_to_use_hp": "Internal",
        "is_constructed_or_extended_post_rule": "Internal",
        "effluent_disposal_approval_date": "Internal",
        "is_section_93_covered": "Internal",
        "manager_assumed_charge_date": "Internal",
        "occupier_occupation_date": "Internal",
        "treasury_challan_number": "Financial",
        "treasury_challan_document": "Financial",
        "declaration_date": "Internal",
        # corrected 2026-12-08: the name rule read these as people
        "effluent_approving_authority_name": "Public",  # a government body (UPPCB)
        # principal products
        "annual_production_value_rs": "Financial",
        "principal_product_name": "Internal",  # corrected 2026-12-08: a product, not a person
        # stakeholders -- personal data
        "full_name": "PII",
        "father_or_husband_name": "PII",
        "residential_address": "PII",
        "is_minor_flag": "PII",
        "minor_guardian_details": "PII",
        "stakeholder_role_category": "Internal",
    },
    "rooms_in_factory": {
        # personal data
        "occupier_name": "PII",
        "manager_name": "PII",
        "occupier_signature_file": "PII",
        "manager_signature_file": "PII",
        # reviewed 2026-12-07
        "submission_date": "Internal",
        # corrected 2026-12-08: a factory id, same level as
        # notice_of_occupation.factory_licence_number
        "factory_registration_no": "Internal",
        # rooms
        "room_name": "Internal",  # corrected 2026-12-08: a room, not a person
        "room_length_ft": "Internal",
        "room_breadth_ft": "Internal",
        "room_height_max_ft": "Internal",
        "room_height_min_ft": "Internal",
        "room_height_avg_ft": "Internal",
        "total_floor_area_sqft": "Internal",
        "machinery_occupied_area_sqft": "Internal",
        "breathing_space_cuft": "Internal",
        "total_air_volume_cuft": "Internal",
        "doors_count_and_size": "Internal",
        "window_openings_count_size": "Internal",
        "skylight_openings_count_size": "Internal",
        "ventilation_total_area_sqft": "Internal",
        "max_room_capacity_persons": "Internal",
        "max_intended_persons_employed": "Internal",
        "room_usage_type": "Internal",
        "date_of_construction": "Internal",
        "remarks": "Confidential",
    },
    "shops_and_commercial_establishment_registration": {
        # personal data
        "owner_name": "PII",
        "owner_guardian_name": "PII",
        "owner_address": "PII",
        "owner_aadhaar_no": "PII",
        "owner_mobile_no": "PII",
        "owner_email": "PII",
        # reviewed 2026-12-07
        "registration_years": "Internal",
        "owner_title": "PII",
        "is_family_member_employed": "Internal",
        "is_manager_employed": "Internal",
        "male_adult_employee_count": "Internal",
        "female_adult_employee_count": "Internal",
        "young_employee_count": "Internal",
        "total_employee_count": "Internal",
        "business_start_date": "Internal",
        "is_open_seven_days_opt_in": "Internal",
        "declaration_accepted": "Internal",
        "employee_name": "PII",
    },
}

# Hindi labels the department confirmed are wrong in their workbook, keyed
# dataset -> field -> (label as written, label to publish). Only the exact
# wrong text is replaced, so a revised workbook with a new label wins.
#   * Shops ``application_id``: written "applicant name / application number",
#     but it holds only the application number; the department confirmed
#     (2026-12-10) it is the same field as Notice of Occupation's, "आवेदन संख्या".
REVIEWED_HINDI_LABELS: dict[str, dict[str, tuple[str, str]]] = {
    "shops_and_commercial_establishment_registration": {
        "application_id": ("आवेदक का नाम / आवेदन संख्या", "आवेदन संख्या"),
    },
}

_SCALE_TEXT = re.compile(r"^\d+\s*,\s*\d+$")


def _reviewed_hindi_label(dataset: str, field_name: str, label: str) -> str:
    wrong, right = REVIEWED_HINDI_LABELS.get(dataset, {}).get(field_name, ("", ""))
    return right if wrong and label == wrong else label


def _reviewed_level(dataset: str, field_name: str) -> str:
    """The reviewed level for one field, or "" if it was not reviewed.

    Validated here rather than at publish time: a typo ("Internel") would
    otherwise create a brand-new tag in OpenMetadata under the MDSF
    classification, or be silently dropped, either way after the upload.
    """

    level = REVIEWED_CLASSIFICATION.get(dataset, {}).get(field_name, "")
    if level and level not in CLASSIFICATION_LEVELS:
        raise ValueError(
            f"'{dataset}.{field_name}': reviewed classification {level!r} is not one of "
            f"{', '.join(CLASSIFICATION_LEVELS)} -- fix REVIEWED_CLASSIFICATION in labour_xlsx.py"
        )
    return level


def _load_workbook(path: str | Path):
    try:
        import openpyxl
    except ImportError as exc:  # pragma: no cover - environment guard
        raise RuntimeError("openpyxl is required to read Labour workbooks") from exc
    return openpyxl.load_workbook(str(path), read_only=True, data_only=True)


def _cell(row: tuple, index: int) -> str:
    if index >= len(row) or row[index] is None:
        return ""
    return str(row[index]).strip()


def _format_with_length(format_text: str, length: str) -> str:
    """Put a separate Length cell back into the Format text.

    ``Varchar`` + ``255`` becomes ``Varchar(255)`` and ``Decimal`` + ``12,2``
    becomes ``Decimal(12,2)``, because the shared parser reads the size from the
    Format cell. Numeric scale is carried for fidelity even though OpenMetadata
    has nowhere to show it yet; only character types use it downstream.

    A format that already states its own size is left alone, and so is a length
    that would mean nothing for that type (Integer 6, Boolean 1, Date 10). The
    original Length cell is still written to the CSV.
    """

    if not length:
        return format_text
    try:
        spec = parse_format_full(format_text)
    except ValueError:
        return format_text
    if spec.length is not None or spec.scale is not None:
        return format_text
    if spec.data_type in {"character", "character varying"} and length.isdigit():
        return f"{format_text}({length})"
    if spec.data_type == "numeric" and _SCALE_TEXT.match(length):
        return f"{format_text}({length})"
    return format_text


def _rows_for_dataset(workbook, config: DatasetConfig) -> list[dict[str, str]]:
    """One flat row per source field, all in the single table named after the dataset."""

    if len(workbook.worksheets) != 1:
        raise ValueError(
            f"'{config.workbook}': expected exactly one worksheet, found {workbook.sheetnames}"
        )
    sheet = workbook.worksheets[0]

    rows = list(sheet.iter_rows(values_only=True))
    if not rows:
        raise ValueError(f"'{config.workbook}': sheet is empty")
    header = [_cell(rows[0], i) for i in range(len(rows[0]))]
    for required in (_FIELD_HEADER, _DESCRIPTION_HEADER, _FORMAT_HEADER, _MANDATORY_HEADER):
        if required not in header:
            raise ValueError(
                f"'{config.workbook}': missing column '{required}'. Headers found: {header}"
            )
    index = {name: position for position, name in enumerate(header) if name}

    body = [row for row in rows[1:] if any(_cell(row, i) for i in range(len(header)))]
    if len(body) != config.field_count:
        raise ValueError(
            f"'{config.workbook}': expected {config.field_count} field rows, found {len(body)} "
            "-- the workbook changed, review DATASETS in labour_xlsx.py"
        )
    first = _cell(body[0], index[_FIELD_HEADER])
    if first != config.first_field:
        raise ValueError(
            f"'{config.workbook}': the first field is {first!r}, expected {config.first_field!r} "
            "-- the workbook changed"
        )

    records: list[dict[str, str]] = []
    seen: set[str] = set()
    for row in body:
        name = _cell(row, index[_FIELD_HEADER])
        if name in seen:
            # One table cannot hold two columns of the same name; the revised
            # delivery removed the repeats, so a new one means the file changed.
            raise ValueError(f"'{config.workbook}': field '{name}' appears twice")
        seen.add(name)

        record = {
            # The shared parser's grouping key: the one table, named after the dataset.
            "Dataset Name": config.dataset,
            "Dataset Field": name,
            "name_hindi": _reviewed_hindi_label(
                config.dataset, name,
                _cell(row, index["Field Label (Hindi/Regional Language)"])
                if "Field Label (Hindi/Regional Language)" in index else "",
            ),
            "Data Description": _cell(row, index[_DESCRIPTION_HEADER]),
            "Format": _format_with_length(
                _cell(row, index[_FORMAT_HEADER]),
                _cell(row, index["Length"]) if "Length" in index else "",
            ),
            "Mandatory (Y/N)": _cell(row, index[_MANDATORY_HEADER]),
            "Classification": _reviewed_level(config.dataset, name),
        }
        for source_header in index:
            if source_header in _RENAMED_HEADERS or source_header in record:
                continue
            record[source_header] = _cell(row, index[source_header])
        records.append(record)

    return records


def _output_headers(records: list[dict[str, str]]) -> list[str]:
    headers = list(_EXTRA_HEADERS)
    for record in records:
        for key in record:
            if key not in headers:
                headers.append(key)
    return headers


def _quality_issues(config: DatasetConfig, records: list[dict[str, str]]) -> list[tuple[str, Issue]]:
    issues: list[tuple[str, Issue]] = []
    for record in records:
        name = record["Dataset Field"]
        for issue in lint_identifier(name):
            issues.append((f"field '{name}'", issue))
        label = f"'{config.dataset}.{name}'"
        for issue in lint_text(record["Data Description"], label=label):
            issues.append((f"description of '{name}'", issue))
    return issues


def write_dataset_csv(
    workbook_path: str | Path,
    out_dir: str | Path,
    config: DatasetConfig,
    strict: bool = False,
) -> tuple[Path, list[dict[str, str]]]:
    """Write one dataset's Field Dictionary CSV; returns (path, records)."""

    workbook = _load_workbook(workbook_path)
    try:
        records = _rows_for_dataset(workbook, config)
    finally:
        workbook.close()

    issues = _quality_issues(config, records)
    errors = [(where, issue) for where, issue in issues if issue.severity == ERROR]
    for where, issue in issues:
        log = logger.error if issue.severity == ERROR else logger.warning
        log(f"labour_xlsx: {config.dataset}: {where}: {issue}")
    if strict and errors:
        raise ValueError(
            f"'{config.dataset}' has {len(errors)} description/identifier problem(s); "
            "see the log, or drop --strict to write anyway"
        )

    out_path = Path(out_dir) / f"{config.dataset}.csv"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=_output_headers(records), restval="")
        writer.writeheader()
        for record in records:
            writer.writerow(record)

    reviewed = sum(1 for record in records if record["Classification"])
    logger.info(
        f"labour_xlsx: {config.dataset}: 1 table, {len(records)} column(s), "
        f"{reviewed} reviewed classification(s) -> {out_path}"
    )
    return out_path, records


def find_workbook(input_dir: str | Path, file_name: str) -> Path:
    matches = sorted(Path(input_dir).rglob(file_name))
    if not matches:
        raise FileNotFoundError(f"No '{file_name}' under {input_dir}")
    if len(matches) > 1:
        raise ValueError(f"More than one '{file_name}' under {input_dir}: {matches}")
    return matches[0]


def convert_all(input_dir: str | Path, out_dir: str | Path, strict: bool = False) -> dict[str, Path]:
    written: dict[str, Path] = {}
    for config in DATASETS:
        workbook_path = find_workbook(input_dir, config.workbook)
        path, _ = write_dataset_csv(workbook_path, out_dir, config, strict=strict)
        written[config.dataset] = path
    return written


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--input-dir", default="Datasets/Labour-new/Labour",
                        help="folder searched (recursively) for the three workbooks")
    parser.add_argument("--out-dir", default="Datasets/Labour-new/Labour/prepared",
                        help="folder the Field Dictionary CSVs are written to")
    parser.add_argument("--strict", action="store_true",
                        help="refuse a dataset whose description/identifier has an error")
    args = parser.parse_args(argv)

    for dataset, path in convert_all(args.input_dir, args.out_dir, strict=args.strict).items():
        print(f"{dataset:<50} {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
