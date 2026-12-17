"""Turn the Animal Husbandry Department's field templates into Field Dictionary CSVs.

The department describes two portals, Pashudhan and Goashray, with two
workbooks each:

* ``<Portal>_Field_Template.xlsx`` -- one row per column: ``Dataset Name``,
  ``Table Name``, ``Name``, ``Description``, ``Data Format``,
  ``Maximum Size``, ``Mandatory``, ... (Goashray also has
  ``Contains Personal Data`` and ``Access Level Classification``).
* ``<Portal>_Database.xlsx`` -- one row per dataset (``dataset_name``,
  ``category``, ``owner``, ``frequency``, ``dataset_description``, ...).

Every dataset row names exactly one table. Each dataset is written as one CSV
in the shape the shared ``field_dictionary_parser`` reads (``Dataset Name`` is
that parser's table key, so it carries the department's ``Table Name``).

What is changed on the way, and why:

* **Column names** are the department's prose labels ("Serial No",
  "Layer >90,000 - Units"). They become stable snake_case ids
  (``serial_no``, ``layer_above_90000_units``); a table with two labels that
  map to the same id is refused rather than silently merged.
* **Hindi labels.** Pashudhan writes each column's Hindi screen label inside
  its description, as ``<label> (screen label: <Hindi>)``. It is moved to
  ``name_hindi`` (OpenMetadata shows it as the column's display name). A
  ``Label Hindi`` column, when filled, wins.
* **Descriptions.** What is left of a Pashudhan description after the screen
  label is only the English label, which says nothing a reader can use. A
  description that is blank or just repeats the label is taken from a
  reviewed descriptions CSV (``table,field,description``), drafted from
  metadata only -- never from records. A real department description always
  wins.
* **Personal data.** ``Contains Personal Data = Yes`` is the department's own
  answer and becomes the column's classification ``PII``. A separate
  workbook (an earlier copy of the same template that still has the column)
  can supply the answers when the current template has dropped it.
* **Every other column's level** comes from ``REVIEWED_CLASSIFICATION``, a
  hand-reviewed level per column id, not from the shared name rules (which
  misread this delivery: see the comment on the list).
* **Format** is rebuilt from ``Data Format`` + ``Maximum Size``
  (``Varchar`` + 200 -> ``Varchar(200)``); ``DateTime ...`` becomes
  ``Timestamp`` so the date-and-time columns are not stored as plain dates.

Dropped on purpose: ``Example/Illustration`` (sample values copied from the
department's live reports: real places and, for some columns, people),
``Validations``, ``Values``, ``Default Value``, ``Remarks/Comments`` and
``Access Level Classification`` (a dataset-level category, which comes from
the Database workbook instead).

Every description, table name and field id is checked by ``text_quality``
before it is written; ``strict_descriptions`` refuses a dataset with errors.
"""

from __future__ import annotations

import argparse
import csv
import json
import re
from pathlib import Path
from typing import NamedTuple

import openpyxl

from src.schema_registry.curate import CLASSIFICATION_LEVELS, auto_classify
from src.schema_registry.registry.lookups import slugify
from src.schema_registry.text_quality import ERROR, Issue, lint_identifier, lint_text
from src.utils.logger import get_logger

logger = get_logger(__name__)

DEPARTMENT_ID = "animal_husbandry_department"
# The OpenMetadata Group that owns every dataset. The department's sheet
# writes "Department of Animal Husbandry"; the catalogue uses the same
# "<Name> Department" form as every other department team.
DEPARTMENT_OWNER = "Animal Husbandry Department"

# Exactly what field_dictionary_parser reads; anything else is dropped.
OUTPUT_HEADERS = (
    "Dataset Name",
    "Dataset Field",
    "Data Description",
    "Format",
    "Mandatory (Y/N)",
    "Personal Data (Y/N)",
    "name_hindi",
    "tag",
    "Classification",
)

_TEMPLATE_REQUIRED = ("Dataset Name", "Table Name", "Name", "Description", "Data Format")
_DETAILS_REQUIRED = ("dataset_name", "category", "dataset_description")

# Misspellings in the department's labels, corrected in the column id only
# (the label itself is not published).
_ID_SPELLING = {"lattitude": "latitude"}

# "<label> as recorded in the <Table> dataset" -- a placeholder that only
# repeats the label, treated like a label-only description.
_PLACEHOLDER_RE = re.compile(r"\s+as recorded in the .* dataset\.?$", re.IGNORECASE)

_SCREEN_LABEL_RE = re.compile(r"\s*\(screen label:\s*(?P<hindi>.*?)\)\s*$", re.IGNORECASE)
_CATEGORY_RE = re.compile(r"^\s*cat(?:egory)?[\s-]*([1-4])\s*$", re.IGNORECASE)


class DatasetDetails(NamedTuple):
    dataset: str  # catalogue id (slug of dataset_name)
    name: str  # department's dataset name
    category: str  # CAT-1 .. CAT-4, or "" when not given
    api_available: str
    owner: str
    steward: str
    frequency: str
    timeline: str
    description: str
    dataset_type: str
    schema_source: str


def _text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return re.sub(r"\s+", " ", str(value)).strip()


def _rows(path: str | Path, required: tuple[str, ...]) -> list[dict[str, str]]:
    """First worksheet as dicts; blank rows skipped; headers checked."""

    workbook = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        sheet = workbook.worksheets[0]
        rows = [row for row in sheet.iter_rows(values_only=True) if any(c is not None for c in row)]
    finally:
        workbook.close()
    if not rows:
        raise ValueError(f"{Path(path).name}: the first sheet is empty")
    header = [_text(h) for h in rows[0]]
    missing = [h for h in required if h not in header]
    if missing:
        raise ValueError(f"{Path(path).name}: missing column(s) {missing}. Headers found: {header}")
    return [{h: _text(v) for h, v in zip(header, row) if h} for row in rows[1:]]


def field_id(label: str) -> str:
    """Stable snake_case id for a department's prose column label.

    ``>`` is kept as a word, so "Layer >90,000" and "Layer 90,000" stay
    different columns; thousands separators inside numbers are removed.
    """

    text = re.sub(r"(?<=[a-z])(?=[A-Z][a-z])", " ", label.strip())  # AppointmentType -> Appointment Type
    text = text.lower()
    text = re.sub(r"(?<=\d),(?=\d{3}\b)", "", text)
    text = text.replace(">=", " min ").replace(">", " above ").replace("<", " below ")
    text = text.replace("%", " pct ").replace("&", " and ").replace("'s", "s")
    text = re.sub(r"\bno\.", "no", text)
    text = re.sub(r"[^a-z0-9]+", "_", text).strip("_")
    text = "_".join(_ID_SPELLING.get(word, word) for word in text.split("_"))
    if not text:
        raise ValueError(f"Column label {label!r} has no letters or digits to make an id from")
    if text[0].isdigit():
        text = f"n_{text}"
    return text


def split_screen_label(description: str) -> tuple[str, str]:
    """``"Serial No (screen label: क्रमांक)"`` -> ``("Serial No", "क्रमांक")``."""

    match = _SCREEN_LABEL_RE.search(description)
    if not match:
        return description.strip(), ""
    return description[: match.start()].strip(), match.group("hindi").strip()


def format_text(data_format: str, size: str) -> str:
    """Department ``Data Format`` + ``Maximum Size`` -> a Format cell the
    shared parser reads. Raises on a format it does not know."""

    fmt = data_format.strip().lower()
    size = size.strip()
    if fmt.startswith(("datetime", "date time", "date-time", "timestamp")):
        return "Timestamp"
    if fmt.startswith("date"):
        return "Date"
    if fmt.startswith("time"):
        return "Time"
    if fmt.startswith("integer"):
        return "Integer"
    if fmt.startswith(("decimal", "numeric", "number")):
        return "Decimal"
    if fmt.startswith(("varchar", "text", "string")):
        return f"Varchar({size})" if size.isdigit() else "Varchar"
    if fmt.startswith("char"):
        return f"Char({size})" if size.isdigit() else "Char"
    raise ValueError(f"Unknown Data Format {data_format!r} -- add it to animal_husbandry_xlsx.format_text")


def _is_just_label(description: str, label: str) -> bool:
    def norm(text: str) -> str:
        return re.sub(r"[^a-z0-9]+", "", text.lower())

    description = _PLACEHOLDER_RE.sub("", description)
    return not description or norm(description) == norm(label)


def normalise_category(value: str) -> str:
    """"Cat 3" / "CAT-3" / "CAT 3" -> "CAT-3"; blank stays blank."""

    if not value.strip():
        return ""
    match = _CATEGORY_RE.match(value)
    if not match:
        raise ValueError(f"Category {value!r} is not CAT-1..CAT-4")
    return f"CAT-{match.group(1)}"


def load_dataset_details(path: str | Path) -> dict[str, DatasetDetails]:
    """Database workbook -> department dataset name -> details. The owner is
    always DEPARTMENT_OWNER (the OpenMetadata Group's exact name)."""

    details: dict[str, DatasetDetails] = {}
    for row in _rows(path, _DETAILS_REQUIRED):
        name = row.get("dataset_name", "")
        if not name:
            continue
        if name in details:
            raise ValueError(f"{Path(path).name}: dataset {name!r} is listed twice")
        details[name] = DatasetDetails(
            dataset=slugify(name),
            name=name,
            category=normalise_category(row.get("category", "")),
            api_available=row.get("api_available", ""),
            owner=DEPARTMENT_OWNER,
            steward=row.get("steward", ""),
            frequency=row.get("frequency", ""),
            timeline=row.get("timeline", ""),
            description=row.get("dataset_description", ""),
            dataset_type=row.get("dataset_type", ""),
            schema_source=row.get("schema_source", ""),
        )
    return details


def load_personal_data(path: str | Path) -> dict[tuple[str, str], str]:
    """(table, field label) -> "Yes"/"No" from a template that has the
    ``Contains Personal Data`` column."""

    answers: dict[tuple[str, str], str] = {}
    for row in _rows(path, ("Table Name", "Name", "Contains Personal Data")):
        answer = row.get("Contains Personal Data", "")
        if row.get("Table Name") and row.get("Name") and answer:
            answers[(row["Table Name"], row["Name"])] = answer
    return answers


def load_descriptions(path: str | Path) -> dict[tuple[str, str], str]:
    """Reviewed (table, field label) -> English description. Blank cells are
    not stored, so they never replace anything."""

    descriptions: dict[tuple[str, str], str] = {}
    with Path(path).open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            table = (row.get("table") or "").strip()
            field = (row.get("field") or "").strip()
            description = (row.get("description") or "").strip()
            if table and field and description:
                descriptions[(table, field)] = description
    return descriptions


def _yes(value: str) -> bool:
    return value.strip().lower() in {"yes", "y"}


# Column sensitivity levels, reviewed by hand for every column of the 2026-12
# delivery (2026-12-17), keyed by column id. Why not just curate.auto_classify():
# its name rules read every "*_name" as a person (goashray_name, item_name,
# vaccination_name -> PII) and animal treatment as human "Health", and leave
# half the columns blank. The department's own "Contains Personal Data = Yes"
# always wins over this list (48 columns, PII). A column missing from the list
# falls back to auto_classify() with a warning, so a new field in a later
# delivery is visible rather than silently guessed.
#
#   PII          person-identifying (department's answers, plus farm_name:
#                a poultry farm's name usually carries its owner's name, the
#                same cross-department rule as business names elsewhere)
#   Financial    money amounts, rates, honorarium, the shelter's bank name
#   Confidential free-text remarks written about a beneficiary
#   Public       place names, location of public shelters, fixed list values
#   Internal     everything else: counts, targets, dates, statuses, ids, and
#                animal records -- animal treatment is not personal health data
_REVIEWED_LEVELS: dict[str, tuple[str, ...]] = {
    "PII": ("farm_name",),
    "Confidential": ("remarks",),
    "Financial": tuple(
        """
        rate_quintal payment_other remaining_balance_in_account gp_requested_amount
        cvo_approved_amount directorate_approved_amount bdo_vt_requested_amount care_taker_mandeya
        bank_name rate_kg_ltr total_amount_rs poshan_mission_last_instalment_amount_rs
        poshan_mission_cumulative_amount_rs sahbhagita_last_instalment_amount_rs
        sahbhagita_cumulative_amount_rs amount_released_rs_lakh expenditure_rs_lakh
        """.split()
    ),
    "Public": tuple(
        """
        district tehsil division block development_block vikaskhand vikashkhand vikas_khand_name
        nagar_nigam_nagar_palika_nagar_panchayat goashray_district rural_urban address_type
        village_name latitude longitude pin_code goashray_name gaushala gochar_land_name
        governing_body_name goashray_type shelter_type unit_type_capacity crop_type fodder
        fodder_planted_name item_name vaccination_name inventory_type shifting_type appointment_type
        working_shift settlement_type inspected_by_role_name financial_year
        """.split()
    ),
    "Internal": tuple(
        """
        tag_number castration_date quantity_kg gender death_date death_time certification_date
        certification_place death_cause created_at age in_milk tag_status shifting_date
        consumption_date consumption_time daily_consumption_kg_ltr is_verified start_date end_date
        total_days total_govansh request_date cvo_cdo_approved_date request_status_at_cvo
        fund_status status_remark sr_no appointment_date duty_time duty_hours is_lock
        govansh_capacity gaushala_area_in_hectare total_inspection_count total_area_in_hectare
        plot_no_khashra_no fodder_planted_area_in_hectare fodder_planted_date modified_at
        sickness_date symptom diagnosis key_prescription operation_procedure treatment_result
        recovered recovery_date vaccination_date interval max_dosage_count next_dose inspection_date
        sufficient_availability_of_feed_and_fodder general_health_conditions_of_govansh
        availability_of_shed_drinking_water_cleanliness_and_hygiene_condition_for_govansh_according_to_their_population
        availability_of_protection_from_heat_cold_rain_weather
        availability_and_records_maintenance_of_stock_register invoice_no inventory_date
        weight_kg_ltr view_download cvo_approved cvo_cdo_report_status batch_id beneficiary_status
        serial_no provisional_target provisional_cumulative_target cattle_ai_month
        cattle_ai_cumulative buffalo_ai_month buffalo_ai_cumulative total_ai_month
        total_ai_cumulative bharat_pashudhan_app_ai_month bharat_pashudhan_app_ai_cumulative
        handover_date poshan_mission_cattle_handed_over poshan_mission_handover_date
        poshan_mission_last_instalment_date sahbhagita_cattle_handed_over sahbhagita_handover_date
        sahbhagita_last_instalment_date district_target site_address executing_agency work_started
        work_start_date expected_completion_date construction_progress_pct cattle_sheltered
        centre_status functional_if_complete utilisation_certificate
        broiler_parent_above_30000_units broiler_parent_above_30000_bird_capacity
        broiler_parent_above_30000_chicks_in_month broiler_parent_30000_units
        broiler_parent_30000_chicks_in_month broiler_parent_20000_units
        broiler_parent_20000_chicks_in_month broiler_parent_10000_units
        broiler_parent_10000_chicks_in_month assisted_units_total assisted_birds_total
        assisted_chicks_month assisted_chicks_cumulative unassisted_units unassisted_birds
        unassisted_chicks_month unassisted_chicks_cumulative all_units all_chicks_month
        all_chicks_cumulative annual_target cumulative_target layer_above_90000_units
        layer_above_90000_bird_capacity layer_above_90000_eggs_in_month layer_90000_units
        layer_90000_eggs_in_month layer_80000_units layer_80000_eggs_in_month layer_70000_units
        layer_70000_eggs_in_month layer_60000_units layer_60000_eggs_in_month layer_50000_units
        layer_50000_eggs_in_month layer_40000_units layer_40000_eggs_in_month layer_30000_units
        layer_30000_eggs_in_month layer_20000_units layer_20000_eggs_in_month layer_10000_units
        layer_10000_eggs_in_month assisted_eggs_month assisted_eggs_cumulative unassisted_eggs_month
        unassisted_eggs_cumulative all_eggs_month all_eggs_cumulative target temporary_shelter_count
        temporary_shelter_cattle_sheltered temporary_shelter_cattle_handed_over kanha_gaushala_count
        kanha_gaushala_cattle_sheltered kanha_gaushala_cattle_handed_over kanji_house_count
        kanji_house_cattle_sheltered kanji_house_cattle_handed_over large_protection_centre_count
        large_protection_centre_cattle_sheltered large_protection_centre_cattle_handed_over
        total_shelters total_cattle_sheltered deaths_month deaths_cumulative
        current_cattle_after_deaths total_handed_over handed_over_died_released_month
        handed_over_died_released_cumulative cattle_with_keepers
        cattle_in_shelters_after_deaths_and_handover registered_gaushala_count
        registered_gaushala_cattle unregistered_gaushala_count unregistered_gaushala_cattle
        all_gaushalas_count all_gaushalas_cattle grand_total_cattle_protected
        cattle_remaining_to_be_protected ear_tagging_count ear_tagging_cattle castration_month
        castration_cumulative ai_of_females_month ai_of_females_cumulative shelter_capacity
        cattle_against_capacity cattle_vaccinated shelters_with_grant_demand_sent
        shelters_with_grant_received sahbhagita_handover_month sahbhagita_handover_cumulative
        shelters_with_other_funding_csr_local_body fmd_target fmd_month fmd_cumulative fmd_reason
        hs_target hs_month hs_cumulative hs_reason ppr_target ppr_month ppr_cumulative ppr_reason
        brucellosis_target brucellosis_month brucellosis_cumulative brucellosis_reason other_target
        other_month other_cumulative other_reason total_target total_month total_cumulative
        """.split()
    ),
}
REVIEWED_CLASSIFICATION: dict[str, str] = {
    column: level for level, columns in _REVIEWED_LEVELS.items() for column in columns
}
if len(REVIEWED_CLASSIFICATION) != sum(len(c) for c in _REVIEWED_LEVELS.values()):
    raise RuntimeError("animal_husbandry_xlsx: a column is listed under two levels")
if not set(_REVIEWED_LEVELS) <= set(CLASSIFICATION_LEVELS):
    raise RuntimeError("animal_husbandry_xlsx: unknown level in _REVIEWED_LEVELS")


def column_level(column: str, personal_data_answer: str) -> str:
    """The column's classification: the department's personal-data Yes wins,
    then the reviewed list, then the shared name rules."""

    if _yes(personal_data_answer):
        return "PII"
    return REVIEWED_CLASSIFICATION.get(column) or auto_classify(column)


def convert(
    template_path: str | Path,
    details_path: str | Path,
    out_dir: str | Path,
    descriptions: dict[tuple[str, str], str] | None = None,
    personal_data: dict[tuple[str, str], str] | None = None,
    require_descriptions: bool = False,
    strict_descriptions: bool = False,
) -> dict[str, tuple[Path, str]]:
    """Write one Field Dictionary CSV per dataset.

    Returns dataset id -> (csv path, table id). Writes ``datasets.json`` (the
    dataset details for catalog.yaml) next to the CSVs.
    """

    descriptions = descriptions or {}
    personal_data = personal_data or {}
    details = load_dataset_details(details_path)
    rows = _rows(template_path, _TEMPLATE_REQUIRED)

    by_dataset: dict[str, list[dict[str, str]]] = {}
    for row in rows:
        if not row.get("Name"):
            continue
        if row.get("Dataset Name") not in details:
            raise ValueError(
                f"{Path(template_path).name}: dataset {row.get('Dataset Name')!r} is not in "
                f"{Path(details_path).name}"
            )
        by_dataset.setdefault(row["Dataset Name"], []).append(row)
    unused = sorted(set(details) - set(by_dataset))
    if unused:
        raise ValueError(f"{Path(details_path).name}: dataset(s) with no columns in the template: {unused}")

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    written: dict[str, tuple[Path, str]] = {}
    used_descriptions: set[tuple[str, str]] = set()
    summary: list[dict] = []

    for name, field_rows in by_dataset.items():
        info = details[name]
        tables = {r["Table Name"] for r in field_rows}
        if len(tables) != 1 or not next(iter(tables)):
            raise ValueError(f"Dataset {name!r} must name exactly one table; found {sorted(tables)}")
        table = next(iter(tables))

        records: list[dict[str, str]] = []
        ids: dict[str, str] = {}
        missing: list[str] = []
        unreviewed: list[str] = []
        problems: dict[tuple[str, str], Issue] = {}
        for row in field_rows:
            label = row["Name"]
            column = field_id(label)
            if column in ids:
                raise ValueError(
                    f"Table {table!r}: columns {ids[column]!r} and {label!r} both become {column!r}"
                )
            ids[column] = label

            description, hindi = split_screen_label(row.get("Description", ""))
            hindi = row.get("Label Hindi") or hindi
            if _is_just_label(description, label):
                drafted = descriptions.get((table, label), "")
                if drafted:
                    used_descriptions.add((table, label))
                description = drafted
            if not description:
                missing.append(label)

            answer = row.get("Contains Personal Data") or personal_data.get((table, label), "")
            if not _yes(answer) and column not in REVIEWED_CLASSIFICATION:
                unreviewed.append(column)
            records.append(
                {
                    "Dataset Name": table,
                    "Dataset Field": column,
                    "Data Description": description,
                    "Format": format_text(row.get("Data Format", ""), row.get("Maximum Size", "")),
                    "Mandatory (Y/N)": "Y" if _yes(row.get("Mandatory", "")) else "N",
                    "Personal Data (Y/N)": "Y" if _yes(answer) else ("N" if answer else ""),
                    "name_hindi": hindi,
                    "tag": row.get("Tags", ""),
                    "Classification": column_level(column, answer),
                }
            )
            for location, issues in (
                (f"field '{column}'", lint_identifier(column)),
                (f"field '{column}' description", lint_text(description, label=label)),
            ):
                for issue in issues:
                    problems.setdefault((location, f"{issue.kind}:{issue.text}"), issue)

        if unreviewed:
            logger.warning(
                f"animal_husbandry_xlsx: {table}: no reviewed level for {unreviewed}; "
                "used the shared name rules -- add them to _REVIEWED_LEVELS"
            )
        if require_descriptions and missing:
            raise ValueError(f"Table {table!r}: {len(missing)} column(s) without a description: {missing}")
        for issue in lint_identifier(table):
            problems.setdefault((f"table '{table}'", f"{issue.kind}:{issue.text}"), issue)
        for (location, _), issue in problems.items():
            logger.warning(f"animal_husbandry_xlsx: {table}: {location}: {issue}")
        errors = [issue for issue in problems.values() if issue.severity == ERROR]
        if strict_descriptions and errors:
            sample = "; ".join(str(issue) for issue in errors[:5])
            raise ValueError(f"Table {table!r} has {len(errors)} text-quality error(s): {sample}")

        path = out_dir / f"{table}_field_dictionary.csv"
        with path.open("w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=OUTPUT_HEADERS)
            writer.writeheader()
            writer.writerows(records)
        written[info.dataset] = (path, table)
        summary.append({**info._asdict(), "table": table, "file": path.name, "columns": len(records)})
        logger.info(f"animal_husbandry_xlsx: {name} -> {path.name} ({len(records)} column(s))")

    unmatched = sorted(set(descriptions) - used_descriptions)
    if unmatched:
        logger.warning(
            f"animal_husbandry_xlsx: {len(unmatched)} drafted description(s) were not needed "
            f"(the department supplied one, or the column is gone): {unmatched[:5]}"
        )
    (out_dir / "datasets.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return written


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--template", required=True, help="<Portal>_Field_Template.xlsx")
    parser.add_argument("--details", required=True, help="<Portal>_Database.xlsx")
    parser.add_argument("--out-dir", required=True, help="folder for the per-dataset CSVs and datasets.json")
    parser.add_argument("--descriptions", help="reviewed CSV (table,field,description) for label-only descriptions")
    parser.add_argument(
        "--personal-data",
        help="a template with 'Contains Personal Data' answers, when --template has dropped that column",
    )
    parser.add_argument("--require-descriptions", action="store_true", help="refuse a table with a column lacking a description")
    parser.add_argument("--strict-descriptions", action="store_true", help="refuse a table with text-quality errors")
    args = parser.parse_args(argv)

    for dataset, (path, table) in convert(
        args.template,
        args.details,
        args.out_dir,
        descriptions=load_descriptions(args.descriptions) if args.descriptions else None,
        personal_data=load_personal_data(args.personal_data) if args.personal_data else None,
        require_descriptions=args.require_descriptions,
        strict_descriptions=args.strict_descriptions,
    ).items():
        print(f"{dataset} ({table}) -> {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
