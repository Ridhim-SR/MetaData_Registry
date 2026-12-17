import csv
import json
from pathlib import Path

import pytest

openpyxl = pytest.importorskip("openpyxl")

from src.schema_registry.curate import CLASSIFICATION_LEVELS, auto_classify
from src.schema_registry.parsers.animal_husbandry_xlsx import (
    DEPARTMENT_OWNER,
    REVIEWED_CLASSIFICATION,
    column_level,
    convert,
    field_id,
    format_text,
    load_descriptions,
    load_personal_data,
    normalise_category,
    split_screen_label,
)
from src.schema_registry.parsers.field_dictionary_parser import (
    parse_field_dictionary,
    parse_format_full,
)

DELIVERY = Path(__file__).resolve().parents[2] / "Datasets" / "Animal Husbandry"
PORTALS = ("Pashudhan", "Goashray")
REAL = pytest.mark.skipif(
    not all((DELIVERY / f"{p}_{k}.xlsx").exists() for p in PORTALS for k in ("Field_Template", "Database")),
    reason=f"{DELIVERY} is gitignored or incomplete",
)

TEMPLATE_HEADER = [
    "Dataset Name", "Table Name", "Name", "Description", "Label Hindi", "Data Format",
    "Maximum Size", "Mandatory", "Validations", "Values", "Default Value",
    "Example/Illustration", "Tags", "Remarks/Comments",
]
DETAILS_HEADER = [
    "dataset_name", "category", "api_available", "owner", "steward", "frequency",
    "timeline", "dataset_description", "dataset_type", "schema_source",
]


def _workbook(path: Path, header: list[str], rows: list[list]) -> Path:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(header)
    for row in rows:
        ws.append(row)
    wb.save(path)
    return path


def _template_row(name, description, fmt="Integer", size=10, mandatory="Yes", example=None,
                  dataset="Egg Entrepreneurs", table="egg_entrepreneur", hindi=None):
    return [dataset, table, name, description, hindi, fmt, size, mandatory, "rule", None, None,
            example, None, None]


def _details(path: Path, rows=None) -> Path:
    rows = rows or [["Egg Entrepreneurs", "Cat 3", "yes", "Department of Animal Husbandry", None,
                     "Monthly", None, "Layer units", "Citizen Centric", "Department Provided"]]
    return _workbook(path, DETAILS_HEADER, rows)


def _read(path: Path) -> list[dict]:
    with path.open(encoding="utf-8") as f:
        return list(csv.DictReader(f))


# ---------------------------------------------------------------- small helpers

@pytest.mark.parametrize(
    "label, expected",
    [
        ("Serial No", "serial_no"),
        ("Layer >90,000 - Units", "layer_above_90000_units"),
        ("Layer 90,000 - Units", "layer_90000_units"),
        ("Construction Progress (%)", "construction_progress_pct"),
        ("Pradhan/ Incharge Mobile No.", "pradhan_incharge_mobile_no"),
        ("Supplier's Name", "suppliers_name"),
        ("AppointmentType", "appointment_type"),
        ("Lattitude", "latitude"),
        ("Availability & records", "availability_and_records"),
    ],
)
def test_field_id(label, expected):
    assert field_id(label) == expected


def test_screen_label_is_split_off():
    assert split_screen_label("Serial No (screen label: क्रमांक)") == ("Serial No", "क्रमांक")
    assert split_screen_label("Name of the district") == ("Name of the district", "")


@pytest.mark.parametrize(
    "fmt, size, expected, data_type",
    [
        ("Varchar", 200, "Varchar(200)", "character varying"),
        ("Character", 11, "Char(11)", "character"),
        ("Integer", 10, "Integer", "integer"),
        ("Decimal", 18, "Decimal", "numeric"),
        ("Date (DD-MM-YYYY)", 10, "Date", "date"),
        ("DateTime (DD-MM-YYYY HH:MM)", None, "Timestamp", "timestamp without time zone"),
        ("Time (HH:MM:SS)", None, "Time", "time"),
    ],
)
def test_format_text_round_trips_through_the_shared_parser(fmt, size, expected, data_type):
    text = format_text(fmt, "" if size is None else str(size))
    assert text == expected
    assert parse_format_full(text).data_type == data_type


def test_unknown_format_is_refused():
    with pytest.raises(ValueError, match="Unknown Data Format"):
        format_text("Blob", "")


def test_category_is_normalised():
    assert normalise_category("Cat 3") == "CAT-3"
    assert normalise_category("CAT-4") == "CAT-4"
    assert normalise_category("") == ""
    with pytest.raises(ValueError):
        normalise_category("Secret")


# ---------------------------------------------------------------- convert

def test_convert_writes_the_shared_parser_shape(tmp_path):
    template = _workbook(tmp_path / "t.xlsx", TEMPLATE_HEADER, [
        _template_row("Serial No", "Serial No (screen label: क्रमांक)"),
        _template_row("Beneficiary Name", "Name of the farm owner", fmt="Varchar", size=200,
                      example="Ram Kumar", hindi="लाभार्थी का नाम"),
        _template_row("Mobile Number", "Mobile Number as recorded in the Egg Entrepreneurs dataset",
                      fmt="Varchar", size=10, mandatory="No", example="9999999999"),
    ])
    drafts = tmp_path / "d.csv"
    drafts.write_text(
        "table,field,description\n"
        "egg_entrepreneur,Serial No,Serial number of the row.\n"
        "egg_entrepreneur,Mobile Number,Mobile number of the entrepreneur.\n"
        "egg_entrepreneur,Beneficiary Name,A draft that must not replace the department's text.\n",
        encoding="utf-8",
    )
    written = convert(template, _details(tmp_path / "x.xlsx"), tmp_path / "out",
                      descriptions=load_descriptions(drafts), require_descriptions=True,
                      strict_descriptions=True)

    path, table = written["egg_entrepreneurs"]
    assert table == "egg_entrepreneur"
    rows = _read(path)
    assert [r["Dataset Field"] for r in rows] == ["serial_no", "beneficiary_name", "mobile_number"]
    assert {r["Dataset Name"] for r in rows} == {"egg_entrepreneur"}
    by = {r["Dataset Field"]: r for r in rows}
    # Hindi screen label moves to name_hindi; a label-only description is drafted.
    assert by["serial_no"]["name_hindi"] == "क्रमांक"
    assert by["serial_no"]["Data Description"] == "Serial number of the row."
    # A real department description wins over a draft; Label Hindi is used.
    assert by["beneficiary_name"]["Data Description"] == "Name of the farm owner"
    assert by["beneficiary_name"]["name_hindi"] == "लाभार्थी का नाम"
    # The "... as recorded in the ... dataset" placeholder counts as label-only.
    assert by["mobile_number"]["Data Description"] == "Mobile number of the entrepreneur."
    assert by["mobile_number"]["Mandatory (Y/N)"] == "N"
    assert by["beneficiary_name"]["Format"] == "Varchar(200)"
    # Sample values never reach the output.
    text = path.read_text(encoding="utf-8")
    assert "Ram Kumar" not in text and "9999999999" not in text

    # The shared parser reads the file as one table with the Hindi names.
    parsed = parse_field_dictionary(str(path))
    assert list(parsed) == ["egg_entrepreneur"]
    assert parsed["egg_entrepreneur"]["columns"][0]["name_hindi"] == "क्रमांक"

    details = json.loads((tmp_path / "out" / "datasets.json").read_text(encoding="utf-8"))
    assert details[0]["category"] == "CAT-3"
    assert details[0]["owner"] == DEPARTMENT_OWNER
    assert details[0]["columns"] == 3


def test_personal_data_answer_becomes_pii(tmp_path):
    template = _workbook(tmp_path / "t.xlsx", TEMPLATE_HEADER, [
        _template_row("Beneficiary Name", "Name of the farm owner", fmt="Varchar", size=200),
        _template_row("Farm Name", "Name of the farm", fmt="Varchar", size=200),
    ])
    older = _workbook(tmp_path / "older.xlsx", ["Table Name", "Name", "Contains Personal Data"], [
        ["egg_entrepreneur", "Beneficiary Name", "Yes"],
        ["egg_entrepreneur", "Farm Name", "No"],
    ])
    path, _ = convert(template, _details(tmp_path / "x.xlsx"), tmp_path / "out",
                      personal_data=load_personal_data(older))["egg_entrepreneurs"]
    by = {r["Dataset Field"]: r for r in _read(path)}
    assert by["beneficiary_name"]["Classification"] == "PII"
    assert by["beneficiary_name"]["Personal Data (Y/N)"] == "Y"
    # farm_name is PII from the reviewed list, not from the department's answer.
    assert by["farm_name"]["Classification"] == "PII"
    assert by["farm_name"]["Personal Data (Y/N)"] == "N"


def test_reviewed_levels_replace_the_name_rules():
    # The name rules call these PII / Health / blank; the reviewed list does not.
    assert column_level("goashray_name", "") == "Public"
    assert column_level("vaccination_name", "") == "Public"
    assert column_level("diagnosis", "") == "Internal"
    assert column_level("layer_above_90000_units", "") == "Internal"
    assert column_level("care_taker_mandeya", "") == "Financial"
    assert column_level("remarks", "") == "Confidential"
    # The department's personal-data Yes beats the reviewed list.
    assert column_level("gender", "") == "Internal"
    assert column_level("gender", "Yes") == "PII"
    assert set(REVIEWED_CLASSIFICATION.values()) <= set(CLASSIFICATION_LEVELS)


def test_unreviewed_column_falls_back_to_the_name_rules_with_a_warning(tmp_path, caplog):
    template = _workbook(tmp_path / "t.xlsx", TEMPLATE_HEADER, [
        _template_row("Applicant Email", "Email address of the applicant", fmt="Varchar", size=100),
    ])
    with caplog.at_level("WARNING"):
        path, _ = convert(template, _details(tmp_path / "x.xlsx"), tmp_path / "out")["egg_entrepreneurs"]
    assert _read(path)[0]["Classification"] == auto_classify("applicant_email")
    assert "no reviewed level for ['applicant_email']" in caplog.text


def test_two_labels_with_the_same_id_are_refused(tmp_path):
    template = _workbook(tmp_path / "t.xlsx", TEMPLATE_HEADER, [
        _template_row("Mobile No.", "Mobile"),
        _template_row("Mobile No", "Mobile again"),
    ])
    with pytest.raises(ValueError, match="both become 'mobile_no'"):
        convert(template, _details(tmp_path / "x.xlsx"), tmp_path / "out")


def test_missing_description_is_refused_when_required(tmp_path):
    template = _workbook(tmp_path / "t.xlsx", TEMPLATE_HEADER, [
        _template_row("Serial No", "Serial No (screen label: क्रमांक)"),
    ])
    with pytest.raises(ValueError, match="without a description"):
        convert(template, _details(tmp_path / "x.xlsx"), tmp_path / "out", require_descriptions=True)


def test_dataset_missing_from_details_is_refused(tmp_path):
    template = _workbook(tmp_path / "t.xlsx", TEMPLATE_HEADER, [
        _template_row("Serial No", "Serial number", dataset="Unknown", table="unknown"),
    ])
    with pytest.raises(ValueError, match="not in"):
        convert(template, _details(tmp_path / "x.xlsx"), tmp_path / "out")


# ---------------------------------------------------------------- the real delivery

# Columns per table, counted from each portal's own Field Template.
EXPECTED = {
    "Pashudhan": {
        "beneficiary_handover": 23, "brihad_kendra": 18, "shelter_cattle_monthly": 41,
        "shelter_details_monthly": 13, "ai_monthly": 13, "vaccination_monthly": 26,
        "egg_production_monthly": 36, "egg_entrepreneur": 10, "chick_entrepreneur": 10,
        "chick_production_monthly": 23,
    },
    "Goashray": {
        "goashray_list": 24, "gaushala_care_taker": 22, "cow_list": 12, "govansh_vaccination": 12,
        "govansh_treatment": 11, "castration": 4, "cow_death": 16, "cow_shifting": 8,
        "fodder_consumption": 11, "inventory": 16, "inspection_checklist": 13, "gochar_land": 15,
        "contracted_farmers": 11, "fund_request": 15, "sahbhagita_beneficiary": 13,
        "sahbhagi_fund_request": 18,
    },
}


@REAL
@pytest.mark.parametrize("portal", PORTALS)
def test_real_delivery_converts_every_table(portal, tmp_path):
    # Pashudhan's cleaned template dropped "Contains Personal Data"; its older
    # copy still has the department's answers (Goashray's template has its own).
    older = DELIVERY / "Raw Files" / "Processed" / f"{portal}_Field_Template.xlsx"
    personal = load_personal_data(older) if portal == "Pashudhan" else None
    written = convert(DELIVERY / f"{portal}_Field_Template.xlsx", DELIVERY / f"{portal}_Database.xlsx",
                      tmp_path, personal_data=personal)
    counts = {table: len(_read(path)) for path, table in written.values()}
    assert counts == EXPECTED[portal]
    # Every column has a level: the department's PII answer or a reviewed one.
    for path, table in written.values():
        for row in _read(path):
            assert row["Personal Data (Y/N)"] == "Y" or row["Dataset Field"] in REVIEWED_CLASSIFICATION, (
                table, row["Dataset Field"])
            assert row["Classification"] in CLASSIFICATION_LEVELS
    for path, table in written.values():
        assert list(parse_field_dictionary(str(path))) == [table]
