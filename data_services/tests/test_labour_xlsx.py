import csv
from pathlib import Path

import pytest

openpyxl = pytest.importorskip("openpyxl")

from src.schema_registry.curate import curate_schema, validate_schema
from src.schema_registry.parsers import labour_xlsx
from src.schema_registry.parsers.field_dictionary_parser import parse_field_dictionary_text

# The revised delivery (2026-12-09): one table per workbook, repeated parent
# keys removed by the department.
DATASETS_ROOT = Path(__file__).resolve().parents[2] / "Datasets" / "Labour-new" / "Labour"

# The three real workbooks are gitignored department submissions; the roster
# tests skip rather than fail when they are not on this machine.
REAL = pytest.mark.skipif(
    not DATASETS_ROOT.exists(), reason=f"{DATASETS_ROOT} is gitignored and not present"
)

HEADERS = [
    "Dataset Field / Variable/Column",
    "Field Label (Hindi/Regional Language)",
    "Field Label (English)",
    "Data/Field/Column Description",
    "Format/Data Type",
    "Length",
    "Allowed Code sets/Values",
    "Mandatory (Y/N)",
    "Availability (Public/Internal)",
    "Sample Value/Example",
]


def _row(
    name,
    format_type="Varchar",
    length="",
    description="A field.",
    mandatory="Y",
    availability="Internal",
    hindi="क्षेत्र",
    sample="sample value",
    allowed="",
):
    return [
        name,
        hindi,
        "English Label",
        description,
        format_type,
        length,
        allowed,
        mandatory,
        availability,
        sample,
    ]


def _write_workbook(tmp_path, rows, headers=None, name="book.xlsx", sheet="Field_Level_Schema"):
    workbook = openpyxl.Workbook()
    worksheet = workbook.active
    worksheet.title = sheet
    for column, header in enumerate(headers if headers is not None else HEADERS, start=1):
        worksheet.cell(1, column, header)
    for offset, row in enumerate(rows, start=2):
        for column, value in enumerate(row, start=1):
            worksheet.cell(offset, column, value)
    path = tmp_path / name
    workbook.save(path)
    workbook.close()
    return path


SYNTHETIC = labour_xlsx.DatasetConfig(
    dataset="synthetic",
    name="Synthetic",
    workbook="book.xlsx",
    first_field="application_id",
    field_count=3,
)


def _synthetic_rows():
    return [
        _row("application_id", length="20"),
        _row("factory_name", length="255", availability="Public"),
        _row("child_id", format_type="BigInt", length="20"),
    ]


def test_the_whole_sheet_becomes_one_table_named_after_the_dataset(tmp_path):
    path = _write_workbook(tmp_path, _synthetic_rows())

    columns = labour_xlsx._rows_for_dataset(
        labour_xlsx._load_workbook(path), SYNTHETIC
    )

    assert [(column["Dataset Name"], column["Dataset Field"]) for column in columns] == [
        ("synthetic", "application_id"),
        ("synthetic", "factory_name"),
        ("synthetic", "child_id"),
    ]


def test_the_csv_round_trips_through_the_shared_field_dictionary_parser(tmp_path):
    path = _write_workbook(tmp_path, _synthetic_rows())
    csv_path, _ = labour_xlsx.write_dataset_csv(path, tmp_path / "out", SYNTHETIC)

    tables = parse_field_dictionary_text(csv_path.read_text(encoding="utf-8"), label=str(csv_path))

    assert list(tables) == ["synthetic"], "one table, with the dataset's own id"
    columns = tables["synthetic"]["columns"]
    validate_schema("synthetic.synthetic", columns)
    assert [c["name"] for c in columns] == ["application_id", "factory_name", "child_id"]
    # Length is folded back into the format so the published dataLength survives.
    assert columns[0]["data_type"] == "character varying"
    assert columns[0]["length"] == 20
    assert columns[2]["data_type"] == "bigint"


def test_a_repeated_field_is_refused(tmp_path):
    """The first delivery repeated the parent key in each child block; one table can't hold that."""

    path = _write_workbook(tmp_path, _synthetic_rows() + [_row("application_id", length="20")])

    with pytest.raises(ValueError, match="appears twice"):
        labour_xlsx._rows_for_dataset(
            labour_xlsx._load_workbook(path), SYNTHETIC._replace(field_count=4)
        )


def test_source_columns_are_preserved_even_though_they_are_not_published(tmp_path):
    path = _write_workbook(tmp_path, _synthetic_rows())
    csv_path, _ = labour_xlsx.write_dataset_csv(path, tmp_path / "out", SYNTHETIC)

    with csv_path.open(encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        row = next(reader)

    assert "Sample Value/Example" in reader.fieldnames
    assert "Availability (Public/Internal)" in reader.fieldnames
    assert "Allowed Code sets/Values" in reader.fieldnames
    assert "Field Label (English)" in reader.fieldnames
    assert "Length" in reader.fieldnames
    assert row["Sample Value/Example"] == "sample value"
    assert row["name_hindi"] == "क्षेत्र"


def test_availability_does_not_become_a_classification(tmp_path):
    """The department answers Availability, but we generate classification."""

    path = _write_workbook(
        tmp_path,
        [_row("application_id", availability="Public"), _row("child_id", availability="Internal")],
        headers=HEADERS,
    )
    config = SYNTHETIC._replace(field_count=2)

    _, records = labour_xlsx.write_dataset_csv(path, tmp_path / "out", config)

    assert [record["Classification"] for record in records] == ["", ""]


def test_reviewed_classification_is_applied_and_the_rest_is_left_for_auto_classification(tmp_path):
    rows = [_row(name) for name in ("full_name", "owner_signature_file", "fee_amount_rs")]
    config = labour_xlsx.DatasetConfig(
        dataset="notice_of_occupation",
        name="Notice of Occupation",
        workbook="book.xlsx",
        first_field="full_name",
        field_count=3,
    )
    path = _write_workbook(tmp_path, rows)

    csv_path, _ = labour_xlsx.write_dataset_csv(path, tmp_path / "out", config)
    tables = parse_field_dictionary_text(csv_path.read_text(encoding="utf-8"), label=str(csv_path))
    by_name = {}
    for payload in tables.values():
        for column in curate_schema(payload["columns"], payload["business_metadata"]):
            by_name[column["name"]] = column["classification"]

    assert by_name["full_name"] == "PII"
    assert by_name["owner_signature_file"] == "PII"
    # Not in the reviewed table -> curate's own rule decides.
    assert by_name["fee_amount_rs"] == "Financial"


def test_a_reviewed_level_that_is_not_a_real_level_is_refused(tmp_path):
    """A typo must fail here, not create an unknown tag in OpenMetadata."""

    rows = [_row("full_name")]
    config = SYNTHETIC._replace(first_field="full_name", field_count=1)
    path = _write_workbook(tmp_path, rows)

    original = labour_xlsx.REVIEWED_CLASSIFICATION.get("synthetic")
    labour_xlsx.REVIEWED_CLASSIFICATION["synthetic"] = {"full_name": "Internel"}
    try:
        with pytest.raises(ValueError, match="is not one of"):
            labour_xlsx.write_dataset_csv(path, tmp_path / "out", config)
    finally:
        if original is None:
            labour_xlsx.REVIEWED_CLASSIFICATION.pop("synthetic", None)
        else:
            labour_xlsx.REVIEWED_CLASSIFICATION["synthetic"] = original


@REAL
@pytest.mark.parametrize("config", labour_xlsx.DATASETS, ids=[c.dataset for c in labour_xlsx.DATASETS])
def test_every_reviewed_field_name_exists_in_the_real_workbook(config):
    """A typo in REVIEWED_CLASSIFICATION would silently label nothing."""

    workbook_path = labour_xlsx.find_workbook(DATASETS_ROOT, config.workbook)
    records = labour_xlsx._rows_for_dataset(labour_xlsx._load_workbook(workbook_path), config)
    actual = {record["Dataset Field"] for record in records}

    reviewed = set(labour_xlsx.REVIEWED_CLASSIFICATION.get(config.dataset, {}))
    unknown = sorted(reviewed - actual)
    assert not unknown, f"{config.dataset}: reviewed but not in the workbook: {unknown}"


@REAL
@pytest.mark.parametrize("config", labour_xlsx.DATASETS, ids=[c.dataset for c in labour_xlsx.DATASETS])
def test_every_real_field_ends_up_with_a_classification(tmp_path, config):
    """The whole delivery is labelled: reviewed table + auto rules, no blanks."""

    workbook_path = labour_xlsx.find_workbook(DATASETS_ROOT, config.workbook)
    csv_path, _ = labour_xlsx.write_dataset_csv(workbook_path, tmp_path, config)
    tables = parse_field_dictionary_text(csv_path.read_text(encoding="utf-8"), label=str(csv_path))
    for table, payload in tables.items():
        curated = curate_schema(payload["columns"], payload["business_metadata"])

        unclassified = [c["name"] for c in curated if not (c["classification"] or "").strip()]
        assert not unclassified, f"{config.dataset}.{table}: still unclassified: {unclassified}"
        for column in curated:
            assert column["classification"] in labour_xlsx.CLASSIFICATION_LEVELS


def test_a_separate_length_cell_is_folded_into_the_format():
    assert labour_xlsx._format_with_length("Varchar", "255") == "Varchar(255)"
    assert labour_xlsx._format_with_length("Decimal", "12,2") == "Decimal(12,2)"
    assert labour_xlsx._format_with_length("Enum", "20") == "Enum(20)"
    assert labour_xlsx._format_with_length("Text", "1000") == "Text(1000)"
    # Already sized, or a length that means nothing for the type.
    assert labour_xlsx._format_with_length("Varchar(150)", "150") == "Varchar(150)"
    assert labour_xlsx._format_with_length("Integer", "6") == "Integer"
    assert labour_xlsx._format_with_length("Boolean", "1") == "Boolean"
    assert labour_xlsx._format_with_length("Date", "10") == "Date"


def test_a_changed_field_count_is_refused_rather_than_shifting_columns(tmp_path):
    path = _write_workbook(tmp_path, _synthetic_rows()[:1])

    with pytest.raises(ValueError, match="the workbook changed"):
        labour_xlsx._rows_for_dataset(labour_xlsx._load_workbook(path), SYNTHETIC)


def test_a_sheet_starting_with_the_wrong_field_is_refused(tmp_path):
    path = _write_workbook(tmp_path, _synthetic_rows())
    wrong = SYNTHETIC._replace(first_field="not_the_first_field")

    with pytest.raises(ValueError, match="expected 'not_the_first_field'"):
        labour_xlsx._rows_for_dataset(labour_xlsx._load_workbook(path), wrong)


def test_a_workbook_without_the_expected_headers_is_refused(tmp_path):
    path = _write_workbook(tmp_path, _synthetic_rows(), headers=["Name", "Type"])

    with pytest.raises(ValueError, match="missing column"):
        labour_xlsx._rows_for_dataset(labour_xlsx._load_workbook(path), SYNTHETIC)


@REAL
@pytest.mark.parametrize(
    "config,expected",
    [(config, config.field_count) for config in labour_xlsx.DATASETS],
    ids=[config.dataset for config in labour_xlsx.DATASETS],
)
def test_real_workbooks_match_the_reviewed_roster(config, expected):
    """The roster has to consume each real sheet exactly -- no leftovers, no gaps."""

    workbook_path = labour_xlsx.find_workbook(DATASETS_ROOT, config.workbook)

    records = labour_xlsx._rows_for_dataset(
        labour_xlsx._load_workbook(workbook_path), config
    )

    assert len(records) == expected
    assert {record["Dataset Name"] for record in records} == {config.dataset}
    assert len({record["Dataset Field"] for record in records}) == expected
    assert all(record["Data Description"] for record in records)


@REAL
def test_real_workbooks_convert_to_tables_the_pipeline_accepts(tmp_path):
    written = labour_xlsx.convert_all(DATASETS_ROOT, tmp_path)

    assert set(written) == {config.dataset for config in labour_xlsx.DATASETS}
    for config in labour_xlsx.DATASETS:
        csv_path = written[config.dataset]
        tables = parse_field_dictionary_text(csv_path.read_text(encoding="utf-8"), label=str(csv_path))
        assert list(tables) == [config.dataset], "one table, named after the dataset"
        columns = tables[config.dataset]["columns"]
        assert len(columns) == config.field_count
        validate_schema(f"{config.dataset}.{config.dataset}", columns)


@pytest.mark.parametrize(
    "dataset,field,level",
    [
        ("notice_of_occupation", "effluent_approving_authority_name", "Public"),
        ("notice_of_occupation", "principal_product_name", "Internal"),
        ("rooms_in_factory", "factory_registration_no", "Internal"),
        ("rooms_in_factory", "room_name", "Internal"),
    ],
)
def test_name_rule_false_positives_are_corrected(dataset, field, level):
    """The `*_name` / `registration_no` rules mark these PII; none is a person."""

    from src.schema_registry.curate import auto_classify

    assert auto_classify(field) == "PII", "if the rule changes, this override may be unnecessary"
    assert labour_xlsx._reviewed_level(dataset, field) == level


def test_licence_and_registration_numbers_get_the_same_level():
    assert labour_xlsx._reviewed_level("rooms_in_factory", "factory_registration_no") == \
        labour_xlsx._reviewed_level("notice_of_occupation", "factory_licence_number")


def test_reviewed_classification_has_no_silently_overwritten_keys():
    """A dict literal keeps only the last of two equal keys -- a second label for
    the same field would win without any error. Read the source to catch it."""

    import ast
    import inspect

    tree = ast.parse(inspect.getsource(labour_xlsx))
    literal = next(
        node.value for node in tree.body
        if isinstance(node, ast.AnnAssign) and getattr(node.target, "id", "") == "REVIEWED_CLASSIFICATION"
    )
    for dataset_key, fields in zip(literal.keys, literal.values):
        names = [key.value for key in fields.keys]
        repeated = sorted({name for name in names if names.count(name) > 1})
        assert not repeated, f"{dataset_key.value}: labelled twice: {repeated}"


SHOPS = labour_xlsx.DatasetConfig(
    dataset="shops_and_commercial_establishment_registration",
    name="Shops",
    workbook="book.xlsx",
    first_field="application_id",
    field_count=1,
)


def test_the_shops_application_id_hindi_label_is_corrected(tmp_path):
    """The Shops workbook labels application_id 'applicant name / application
    number'; the department confirmed (2026-12-10) it is the same field as Notice
    of Occupation's application_id, labelled 'आवेदन संख्या'."""

    path = _write_workbook(tmp_path, [_row("application_id", hindi="आवेदक का नाम / आवेदन संख्या")])

    [record] = labour_xlsx._rows_for_dataset(labour_xlsx._load_workbook(path), SHOPS)

    assert record["name_hindi"] == "आवेदन संख्या"


def test_a_label_the_department_has_since_changed_is_kept(tmp_path):
    """The correction replaces only the exact wrong text: a revised workbook
    carrying a new label is the department's answer and wins."""

    path = _write_workbook(tmp_path, [_row("application_id", hindi="नया लेबल")])

    [record] = labour_xlsx._rows_for_dataset(labour_xlsx._load_workbook(path), SHOPS)

    assert record["name_hindi"] == "नया लेबल"


@REAL
def test_application_id_has_one_hindi_label_across_the_real_workbooks(tmp_path):
    written = labour_xlsx.convert_all(DATASETS_ROOT, tmp_path)

    def label(dataset):
        with written[dataset].open(encoding="utf-8", newline="") as handle:
            return next(r["name_hindi"] for r in csv.DictReader(handle)
                        if r["Dataset Field"] == "application_id")

    assert label("shops_and_commercial_establishment_registration") == \
        label("notice_of_occupation") == "आवेदन संख्या"
