import pytest

from src.schema_registry.parsers.csv_schema_parser import parse_csv_text


def parse_csv_columns(path):
    with open(path, newline="", encoding="utf-8-sig") as f:
        return parse_csv_text(f.read(), label=str(path))


def _write(tmp_path, name, content):
    path = tmp_path / name
    path.write_text(content, encoding="utf-8")
    return str(path)


def test_verbose_headers_get_normalized(tmp_path):
    path = _write(
        tmp_path,
        "dept_a.csv",
        "Field Name,Data Type,Max Length,Is Nullable,Default Value\n"
        "budget_id,integer,,No,\n"
        "project_name,varchar,255,Yes,\n",
    )
    cols = parse_csv_columns(path)
    assert cols[0] == {
        "name": "budget_id",
        "data_type": "integer",
        "length": None,
        "scale": None,
        "nullable": False,
        "default": None,
    }
    assert cols[1]["length"] == 255
    assert cols[1]["nullable"] is True


def test_minimal_headers_default_sensibly(tmp_path):
    path = _write(tmp_path, "dept_b.csv", "column,type\nregion_code,varchar\namount,numeric\n")
    cols = parse_csv_columns(path)
    assert cols == [
        {"name": "region_code", "data_type": "varchar", "length": None, "scale": None, "nullable": True, "default": None},
        {"name": "amount", "data_type": "numeric", "length": None, "scale": None, "nullable": True, "default": None},
    ]


def test_missing_required_fields_raises(tmp_path):
    path = _write(tmp_path, "dept_c_bad.csv", "Description,Category\nsome text,finance\n")
    with pytest.raises(ValueError, match="missing required field"):
        parse_csv_columns(path)


def test_required_column_is_not_silently_aliased_to_nullable(tmp_path):
    """`required` is the inverse of `nullable` -- must not be auto-mapped,
    since a wrong guess here would flip meaning, not just be imprecise."""

    path = _write(tmp_path, "dept_d.csv", "Column,Type,Required\npatient_id,integer,Yes\n")
    cols = parse_csv_columns(path)
    assert cols[0]["nullable"] is True


def test_scale_column_present_is_still_carried_as_none(tmp_path):
    """The CSV schema parser always emits scale=None (see csv_schema_parser):
    only a Field Dictionary carries a field's scale, so a `scale`/`Decimal
    Scale` column in a plain schema CSV is ignored rather than guessed at."""
    path = _write(
        tmp_path,
        "dept_scale.csv",
        "name,data_type,length,scale,nullable\ncost,numeric,18,2,No\n",
    )
    assert parse_csv_columns(path)[0]["scale"] is None


def test_scale_column_alias_is_still_carried_as_none(tmp_path):
    path = _write(
        tmp_path,
        "dept_scale_alias.csv",
        "Field,Type,Decimal Scale\namount,numeric,4\n",
    )
    assert parse_csv_columns(path)[0]["scale"] is None


def test_missing_scale_column_defaults_to_none(tmp_path):
    path = _write(tmp_path, "dept_no_scale.csv", "name,data_type\namount,numeric\n")
    assert parse_csv_columns(path)[0]["scale"] is None


def test_non_numeric_scale_value_defaults_to_none(tmp_path):
    path = _write(
        tmp_path,
        "dept_bad_scale.csv",
        "name,data_type,scale\namount,numeric,two\n",
    )
    assert parse_csv_columns(path)[0]["scale"] is None


def test_name_hindi_is_carried_beside_the_column_name(tmp_path):
    """`name_Hindi` is a column attribute (the Hindi label), not a column of
    the table -- it must not disturb the column list."""

    path = _write(
        tmp_path,
        "dept_hindi.csv",
        "name,name_Hindi,data_type\nserial_number,क्रमसं०,integer\namount,आवंटित धनराशि,numeric\n",
    )
    cols = parse_csv_columns(path)

    assert [col["name"] for col in cols] == ["serial_number", "amount"]
    assert [col["name_hindi"] for col in cols] == ["क्रमसं०", "आवंटित धनराशि"]
    assert cols[0]["data_type"] == "integer"


def test_a_csv_without_name_hindi_keeps_its_old_shape(tmp_path):
    """Existing departments' files must parse exactly as before: the key is
    only added when the source answered it."""

    path = _write(tmp_path, "dept_plain.csv", "name,data_type\namount,numeric\n")
    assert parse_csv_columns(path) == [
        {"name": "amount", "data_type": "numeric", "length": None, "scale": None, "nullable": True, "default": None},
    ]


def test_field_dictionary_columns_csv_carries_the_scale():
    """Only field_dictionary_ingest's own columns CSV carries a scale; a
    submitted schema CSV still keeps it None (tests above)."""
    from src.schema_registry.parsers.csv_schema_parser import parse_field_dictionary_columns_text

    columns = parse_field_dictionary_columns_text(
        "name,data_type,length,scale,nullable\narea,numeric,12,3,False\nname,character varying,50,,False\n"
    )
    assert [(c["name"], c["length"], c["scale"]) for c in columns] == [("area", 12, 3), ("name", 50, None)]
    assert parse_csv_text("name,data_type,length,scale\narea,numeric,12,3\n")[0]["scale"] is None
