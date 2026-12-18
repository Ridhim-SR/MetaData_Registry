from pathlib import Path

import pytest

from src.schema_registry.catalog import CatalogError, load_catalog, parse_catalog

_VALID = """
departments:
  pwd:
    name: Public Works Department
    description: Department overview.
    datasets:
      vishwakarma:
        display_name: "Chanakya - Site Master"
        frontend_display_name: "Chanakya Site Master"
        category: CAT-3
        owner: PWD IT Cell
        tables:
          vishwakarma_T:
            source: storage:inputs/pwd/v.txt
          works:
            display_name: Works
            source: storage:inputs/pwd/works.csv
            format: csv
            schema: ops
            metadata: storage:inputs/pwd/works_meta.csv
"""


def test_valid_catalog_parses():
    (dept,) = parse_catalog(_VALID)
    assert (dept.id, dept.name) == ("pwd", "Public Works Department")
    assert dept.description == "Department overview."
    (ds,) = dept.datasets
    assert ds.fields["category"] == "CAT-3" and ds.fields["owner"] == "PWD IT Cell"
    assert ds.fields["display_name"] == "Chanakya - Site Master"
    assert ds.fields["frontend_display_name"] == "Chanakya Site Master"
    assert ds.fields["frequency"] == ""
    assert ds.fields["dataset_type"] == ""
    assert ds.fields["schema_source"] == ""
    v, works = ds.tables
    assert (v.format, v.schema, v.metadata) == ("postgres_ddl", "public", None)
    assert (works.format, works.schema, works.metadata) == ("csv", "ops", "storage:inputs/pwd/works_meta.csv")
    assert works.display_name == "Works"


def test_every_dataset_in_the_catalog_has_a_frontend_display_name():
    catalog = load_catalog(Path(__file__).resolve().parents[1] / "catalog.yaml")
    missing = [
        f"{department.id}.{dataset.name}"
        for department in catalog
        for dataset in department.datasets
        if not dataset.fields["frontend_display_name"]
    ]
    assert missing == []


def test_dataset_type_values_parse():
    for value in ("Citizen Centric", "Administrative"):
        (dept,) = parse_catalog(_VALID.replace("owner: PWD IT Cell", f"dataset_type: {value}"))
        assert dept.datasets[0].fields["dataset_type"] == value


def test_schema_source_values_parse():
    for value in ("Department Provided", "Public Extraction"):
        (dept,) = parse_catalog(_VALID.replace("owner: PWD IT Cell", f"schema_source: {value}"))
        assert dept.datasets[0].fields["schema_source"] == value


def test_pwd_catalog_groups_application_systems_as_datasets_and_inventory_names_as_tables():
    catalog = load_catalog(Path(__file__).resolve().parents[1] / "catalog.yaml")
    pwd = next(department for department in catalog if department.id == "pwd")
    datasets = {dataset.name: dataset for dataset in pwd.datasets}

    assert datasets["chanakya"].fields["display_name"] == "Chanakya"
    assert datasets["chanakya"].fields["frequency"] == "Varies by table"
    assert datasets["chanakya"].fields["timeline"] == "Since 01-Sep-19"
    assert {table.display_name for table in datasets["chanakya"].tables} == {
        "Site Master", "Organisation Details", "Application Master", "Bill Summary",
    }
    assert datasets["prahari"].fields["display_name"] == "Prahari"
    assert datasets["prahari"].fields["frequency"] == "Varies by table"
    assert datasets["prahari"].fields["timeline"] == "Since 01-Mar-21"
    assert {table.display_name for table in datasets["prahari"].tables} == {
        "Planned Works", "Technical Bid Details",
    }
    assert datasets["vishwakarma"].fields["display_name"] == "Vishwakarma"


@pytest.mark.parametrize(
    "bad, message",
    [
        (_VALID.replace("owner:", "ownr:"), r"unknown key\(s\) \['ownr'\]"),
        (_VALID.replace("CAT-3", "cat3"), "must be CAT-1, CAT-2, CAT-3 or CAT-4"),
        (_VALID.replace("owner: PWD IT Cell", "dataset_type: citizen"), "dataset_type: 'citizen' must be 'Citizen Centric' or 'Administrative'"),
        (_VALID.replace("owner: PWD IT Cell", "schema_source: Extracted"), "schema_source: 'Extracted' must be 'Department Provided' or 'Public Extraction'"),
        (_VALID.replace("format: csv", "format: excel"), "format: 'excel' must be one of"),
        (_VALID.replace("          works:", "          Vishwakarma-T:"), "same table id 'vishwakarma_t'"),
        (_VALID.replace("source: storage:inputs/pwd/v.txt", "schema: public"), r"missing required key\(s\) \['source'\]"),
        (_VALID.replace("  pwd:\n", "  PWD Dept:\n"), "lowercase letters, digits and _"),
        ("departments:\n  pwd:\n    name: P\n    datasets:\n      d: {}\n", "needs `tables` or `field_dictionary`"),
    ],
)
def test_mistakes_fail_with_the_place_to_fix(bad, message):
    with pytest.raises(CatalogError, match=message):
        parse_catalog(bad)


def test_load_catalog_reads_a_utf8_description(tmp_path):
    """Windows' locale codec is cp1252: a Hindi description must still load."""

    from src.schema_registry.catalog import load_catalog

    path = tmp_path / "catalog.yaml"
    path.write_text(
        _VALID.replace(
            "owner: PWD IT Cell",
            "owner: PWD IT Cell\n"
            "        description: >-\n"
            "          विधान मण्डल क्षेत्र विकास निधि योजना",
        ),
        encoding="utf-8",
    )

    (dept,) = load_catalog(path)
    assert "विधान मण्डल क्षेत्र विकास निधि योजना" in dept.datasets[0].fields["dataset_description"]


def test_shipped_catalog_is_valid():
    from src.schema_registry.catalog import load_catalog

    departments = load_catalog("catalog.yaml")
    # Every live department, pwd first exactly as main has it. pwd is
    # another team's; commenting it out here would silently disable their
    # data the moment this branch merges into main, so the list is asserted
    # in full rather than by membership.
    assert [d.id for d in departments] == [
        "pwd",
        "agri_dept",
        "rural_development_department",
        "horticulture_department",
        "women_and_child_development_department",
        "non_proprietary_data",
        "irrigation_dept",
        "updasp",
        "sericulture",
        "labour_department",
        "animal_husbandry_department",
    ]

    # Animal Husbandry: 26 single-table field-dictionary datasets (Pashudhan
    # and Goashray portals), all CAT-3, owned by the department's Group team.
    ah = next(d for d in departments if d.id == "animal_husbandry_department")
    assert ah.name == "Animal Husbandry Department"
    assert len(ah.datasets) == 26
    assert {ds.fields["category"] for ds in ah.datasets} == {"CAT-3"}
    assert {ds.fields["owner"] for ds in ah.datasets} == {"Animal Husbandry Department"}
    assert all(ds.field_dictionary.startswith("storage:inputs/animal_husbandry_department/") for ds in ah.datasets)

    # Kanya Sumangala is Women & Child Development, not Agriculture: two
    # citizen-facing datasets, both personal data (CAT-3), each described by
    # one multi-table Field Dictionary in storage.
    wcd = next(d for d in departments if d.id == "women_and_child_development_department")
    assert wcd.name == "Women and Child Development Department"
    assert [ds.name for ds in wcd.datasets] == ["kanya_sumangla_portal", "pm_matru_vandana_yojana"]
    assert all(ds.fields["category"] == "CAT-3" for ds in wcd.datasets)
    assert all(ds.fields["dataset_type"] == "Citizen Centric" for ds in wcd.datasets)
    assert all(ds.field_dictionary and ds.field_dictionary.startswith("storage:inputs/")
               for ds in wcd.datasets)

    irrigation = next(d for d in departments if d.id == "irrigation_dept")
    assert irrigation.name == "Irrigation Department"
    # S17 came with the first delivery; the 2026-11 delivery adds every other
    # tabular dataset the department ships, each described by its own
    # dataset-level Field Dictionary.
    assert [ds.name for ds in irrigation.datasets] == [
        "restoration_and_renovation_works",
        "irrigation_target_and_achievement",
        "chief_minister_reference_cases_tracking",
        "public_representatives_reference_cases_status",
        "jal_shakti_minister_reference_cases_status",
        "tail_end_canal_water_supply_progress",
        "canal_desilting_progress",
        "inspection_buildings",
        "organization_wise_revenue_collection",
        "budget_allocation_major_heads_4700_4701",
        "illegal_activities_fir",
        "ponds_and_water_bodies_development_progress",
        "national_green_tribunal_case_tracking",
        "mgnrega_irrigation_works",
        "inspection_reports",
        "open_access_portals",
        "flood_bulletin",
    ]
    works = irrigation.datasets[0]
    assert works.name == "restoration_and_renovation_works"
    assert all(ds.fields["category"] == "CAT-3" for ds in irrigation.datasets)
    assert all(
        ds.fields["dataset_type"] == "Administrative"
        for ds in irrigation.datasets
        if ds.name not in {"open_access_portals", "flood_bulletin"}
    )
    assert all(
        ds.fields["dataset_type"] == "Citizen Centric"
        for ds in irrigation.datasets
        if ds.name in {"open_access_portals", "flood_bulletin"}
    )
    assert all(ds.fields["owner"] == "Irrigation Department" for ds in irrigation.datasets)
    assert all(
        ds.field_dictionary and ds.field_dictionary.startswith("storage:inputs/irrigation_dept/")
        for ds in irrigation.datasets
    )

    sericulture = next(d for d in departments if d.id == "sericulture")
    assert sericulture.name == "Directorate of Sericulture"
    assert [ds.name for ds in sericulture.datasets] == [
        "monthly_progress_report",
        "mukhyamantri_resham_vikas_yojana",
        "resham_mitra",
    ]
    assert all(
        ds.field_dictionary and ds.field_dictionary.startswith("storage:inputs/sericulture/")
        for ds in sericulture.datasets
    )
    monthly_report = sericulture.datasets[0]
    assert monthly_report.fields["category"] == "CAT-3"
    assert monthly_report.fields["dataset_type"] == "Administrative"
    assert monthly_report.fields["schema_source"] == "Department Provided"
    assert monthly_report.fields["api_available"] == "N"
    assert monthly_report.fields["owner"] == "Directorate of Sericulture"
    assert monthly_report.fields["frequency"] == "Monthly"

    scheme, resham = sericulture.datasets[1:]
    for dataset in (scheme, resham):
        assert dataset.fields["category"] == "CAT-3"
        assert dataset.fields["dataset_type"] == "Citizen Centric"
        assert dataset.fields["schema_source"] == "Department Provided"
        assert dataset.fields["api_available"] == "N"
        assert dataset.fields["owner"] == "Directorate of Sericulture"
        assert dataset.fields["dataset_description"]


def test_table_display_names_are_read_for_a_field_dictionary_dataset():
    [dept] = parse_catalog(
        "departments:\n  welfare:\n    name: Social Welfare\n    datasets:\n      cmsvy:\n"
        "        field_dictionary: storage:inputs/welfare/dict.csv\n"
        "        table_display_names:\n"
        "          cmsvy_bride: Bride Details\n"
    )

    assert dept.datasets[0].table_display_names == {"cmsvy_bride": "Bride Details"}


@pytest.mark.parametrize(
    "extra,message",
    [
        # `tables:` datasets already have a per-table display_name.
        ("        tables:\n          works:\n            source: storage:inputs/w.txt\n"
         "        table_display_names:\n          works: Works\n", "field_dictionary"),
        ("        field_dictionary: storage:inputs/d.csv\n"
         "        table_display_names:\n          Bride Table: Bride\n", "table id"),
        ("        field_dictionary: storage:inputs/d.csv\n"
         "        table_display_names:\n          cmsvy_bride:\n", "blank"),
        ("        field_dictionary: storage:inputs/d.csv\n"
         "        table_display_names: Bride\n", "mapping"),
    ],
    ids=["needs-field-dictionary", "not-a-table-id", "blank-name", "not-a-mapping"],
)
def test_bad_table_display_names_are_refused(extra, message):
    with pytest.raises(CatalogError, match=message):
        parse_catalog("departments:\n  welfare:\n    name: W\n    datasets:\n      cmsvy:\n" + extra)
