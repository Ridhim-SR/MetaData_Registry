import csv
import io
import re

from src.utils.logger import get_logger

logger = get_logger(__name__)

# canonical field -> normalized (lowercase, underscored) header aliases.
# "required"-style columns are deliberately not aliased to "nullable" here --
# they're the inverse (required=true means nullable=false), so guessing
# would silently flip the meaning instead of just being imprecise.
COLUMN_ALIASES: dict[str, list[str]] = {
    "name": ["name", "field_name", "column_name", "column", "field"],
    "data_type": ["data_type", "type", "datatype", "field_type"],
    "length": ["length", "max_length", "size"],
    "nullable": ["nullable", "is_nullable", "allow_null"],
    "default": ["default", "default_value"],
    # A column's Hindi name (written as `name_Hindi` in the source CSV). It is
    # an attribute of the column, not a column of the table: the parser keeps
    # it beside `name` so publish can set OpenMetadata's Column.displayName,
    # instead of the label being appended to the description.
    "name_hindi": ["name_hindi", "hindi_name"],
}

REQUIRED_FIELDS = ["name", "data_type"]

_FALSE_VALUES = {"n", "no", "false", "0"}


def _normalize_header(header: str) -> str:
    return re.sub(r"[^\w]+", "_", header.strip().lower()).strip("_")


def _to_bool(value: str | None, default: bool = True) -> bool:
    value = (value or "").strip().lower()
    return default if not value else value not in _FALSE_VALUES


def _build_header_map(headers: list[str]) -> dict[str, str]:
    """Map each canonical field to whichever actual CSV header matches one
    of its known aliases, regardless of the source department's naming."""

    normalized = {_normalize_header(h): h for h in headers}
    header_map = {}

    for canonical, aliases in COLUMN_ALIASES.items():
        match = next((normalized[a] for a in aliases if a in normalized), None)
        if match:
            header_map[canonical] = match

    missing = [f for f in REQUIRED_FIELDS if f not in header_map]
    if missing:
        logger.error(f"csv_schema_parser: missing required field(s) {missing}. Headers found: {headers}")
        raise ValueError(f"CSV is missing required field(s) {missing}. Headers found: {headers}")

    unmapped = [f for f in COLUMN_ALIASES if f not in header_map]
    if unmapped:
        logger.info(f"csv_schema_parser: no header matched for optional field(s) {unmapped} -- will default")

    return header_map


def parse_csv_text(text: str, label: str = "<text>") -> list[dict]:
    """Parse department-submitted column definitions (CSV text) into the
    same canonical shape as ddl_parser.parse_postgres_columns, regardless
    of that department's own header names or column order."""

    reader = csv.DictReader(io.StringIO(text))
    header_map = _build_header_map(reader.fieldnames or [])

    columns = []
    for row in reader:
        length = (row.get(header_map.get("length", ""), "") or "").strip()
        name_hindi = (row.get(header_map.get("name_hindi", ""), "") or "").strip()

        column = {
            "name": row[header_map["name"]].strip(),
            "data_type": row[header_map["data_type"]].strip(),
            "length": int(length) if length.isdigit() else None,
            # `scale` stays None for a submitted CSV: it is a storage-side
            # detail (numeric(p,s) of a DDL dump, written to Wasabi with
            # the snapshot), never part of what a column CSV carries to
            # OpenMetadata.
            "scale": None,
            "nullable": _to_bool(row.get(header_map.get("nullable", ""))),
            "default": (row.get(header_map.get("default", ""), "") or "").strip() or None,
        }
        # Only present when the source answered it: a CSV without the column
        # keeps producing exactly the same shape it always did.
        if name_hindi:
            column["name_hindi"] = name_hindi
        columns.append(column)

    logger.info(f"csv_schema_parser: parsed {len(columns)} column(s) from {label}")
    return columns



def parse_field_dictionary_columns_text(text: str, label: str = "<text>") -> list[dict]:
    """The columns CSV that field_dictionary_ingest writes for each table:
    the same shape as a submitted CSV, plus the field's decimal `scale`
    (from a Format such as "Decimal (12,3)"), which only a Field Dictionary
    carries. A submitted schema CSV still goes through parse_csv_text(),
    which keeps scale None (see there)."""

    columns = parse_csv_text(text, label)
    scales = [(row.get("scale") or "").strip() for row in csv.DictReader(io.StringIO(text))]
    for column, scale in zip(columns, scales):
        column["scale"] = int(scale) if scale.isdigit() else None
    return columns
