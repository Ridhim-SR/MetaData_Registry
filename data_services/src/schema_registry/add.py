"""Archive and add a department's file in one step.

    # a table (format guessed from the extension: .csv -> csv, else postgres_ddl)
    python3 -m src.schema_registry.add samples/pwd_vishwakarma.txt \\
        --department pwd --dataset vishwakarma --table vishwakarma_T

    # first file of a new department: also give its full name
    python3 -m src.schema_registry.add samples/x.csv --department samaj_kalyan \\
        --department-name "Department of Social Welfare" --dataset cmsvy --table applications

    # one Field Dictionary file describing several tables of a dataset
    python3 -m src.schema_registry.add samples/dict.csv --department samaj_kalyan \\
        --dataset cmsvy --field-dictionary

Before validation, each submission is archived byte-for-byte under
intake/add/<department>/<dataset>/<submission-id>/. After validation, the
raw archive is copied to the configured secondary backup. Validated files
also go to inputs/<department>/<dataset>/<file name> in the configured
storage.
For production, run the same command on the production branch; existing
catalog entries are updated with the validated upload.

Then commit catalog.yaml (open a PR) and run sync.
"""

import argparse
import csv
import io
import json
import sys
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from uuid import uuid4

from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap

from src.schema_registry import inputs
from src.schema_registry.catalog import parse_catalog
from src.schema_registry.curate import validate_schema
from src.schema_registry.parsers.csv_schema_parser import _normalize_header
from src.schema_registry.pipeline import parse_source
from src.schema_registry.tagging import fill_missing_tags
from src.schema_registry.registry import lookups, paths
from src.storage.base import ObjectStorage
from src.utils.logger import get_logger

logger = get_logger(__name__)

DEFAULT_CATALOG = Path(__file__).resolve().parents[2] / "catalog.yaml"
_DATASET_FIELD_KEYS = ("category", "dataset_type", "schema_source", "owner", "steward", "frequency", "timeline", "api_available", "description")


def input_key(department: str, dataset: str, file_name: str) -> str:
    return f"inputs/{department}/{lookups.slugify(dataset)}/{file_name}"


def _archive_submission(
    storage: ObjectStorage,
    department: str,
    dataset: str,
    source_path: Path,
    source_bytes: bytes,
    metadata_path: Path | None,
    metadata_bytes: bytes | None,
) -> list[str]:
    archive_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ") + f"_{uuid4().hex[:8]}"
    dataset_slug = lookups.slugify(dataset)
    prefix = paths.add_submission_prefix(department, dataset_slug, archive_id)
    source_key = f"{prefix}/source{source_path.suffix}"
    source_digest = inputs.archive(storage, source_key, source_bytes)
    manifest = {
        "department": department,
        "dataset": dataset,
        "source": {"filename": source_path.name, "key": source_key, "sha256": source_digest},
        "metadata": None,
    }
    logger.info(f"Archived add source -> {source_key} (sha256 {source_digest[:12]}...)")
    changes = [
        f"uploaded raw archive source {source_path.name} -> {source_key} "
        f"(sha256 {source_digest[:12]}...)"
    ]

    if metadata_path is not None:
        metadata_manifest = {"filename": metadata_path.name, "available": metadata_bytes is not None}
        if metadata_bytes is not None:
            metadata_key = f"{prefix}/metadata{metadata_path.suffix}"
            metadata_digest = inputs.archive(storage, metadata_key, metadata_bytes)
            logger.info(f"Archived add metadata -> {metadata_key} (sha256 {metadata_digest[:12]}...)")
            changes.append(
                f"uploaded raw archive metadata {metadata_path.name} -> {metadata_key} "
                f"(sha256 {metadata_digest[:12]}...)"
            )
            metadata_manifest.update({"key": metadata_key, "sha256": metadata_digest})
        manifest["metadata"] = metadata_manifest

    manifest_key = f"{prefix}/manifest.json"
    manifest_bytes = json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")
    digest = inputs.archive(storage, manifest_key, manifest_bytes)
    logger.info(f"Archived add manifest -> {manifest_key} (sha256 {digest[:12]}...)")
    changes.append(f"uploaded raw archive manifest -> {manifest_key} (sha256 {digest[:12]}...)")
    return changes


def guess_format(path: str) -> str:
    return "csv" if path.lower().endswith(".csv") else "postgres_ddl"


def _current_metadata_ref(catalog_path: Path, department: str, dataset: str, table: str) -> str | None:
    if not catalog_path.is_file():
        return None
    for dept in parse_catalog(catalog_path.read_text(encoding="utf-8")):
        if dept.id != department:
            continue
        for ds in dept.datasets:
            if ds.name == dataset:
                return next((entry.metadata for entry in ds.tables if entry.name == table), None)
    return None


def _current_field_dictionary_ref(catalog_path: Path, department: str, dataset: str) -> str | None:
    if not catalog_path.is_file():
        return None
    for dept in parse_catalog(catalog_path.read_text(encoding="utf-8")):
        if dept.id == department:
            return next(
                (entry.field_dictionary for entry in dept.datasets if entry.name == dataset),
                None,
            )
    return None


def _previous_tags(storage: ObjectStorage, department: str, dataset: str, table: str) -> dict[str, str]:
    try:
        snapshot = lookups.latest_curated_snapshot_path(
            storage, department, lookups.slugify(dataset), lookups.slugify(table)
        )
    except FileNotFoundError:
        return {}
    return {
        row["name"]: (row.get("tag") or "").strip()
        for row in storage.read_csv(snapshot)
        if row.get("name")
    }


def _metadata_tags(metadata_bytes: bytes) -> dict[str, str]:
    reader = csv.DictReader(io.StringIO(inputs.decode(metadata_bytes)))
    headers = reader.fieldnames or []
    header_by_name = {_normalize_header(header): header for header in headers}
    name_header, tag_header = header_by_name.get("name"), header_by_name.get("tag")
    if not name_header or not tag_header:
        return {}
    tags: dict[str, str] = {}
    seen_names: set[str] = set()
    for row in reader:
        name = (row.get(name_header) or "").strip()
        tag = (row.get(tag_header) or "").strip()
        if name:
            if name in seen_names:
                raise ValueError(f"Metadata CSV contains more than one row for field {name!r}")
            seen_names.add(name)
        if name and tag:
            tags[name] = tag
    return tags


def _catalog_bytes_from_ref(storage: ObjectStorage, ref: str, kind: str) -> tuple[bytes, str | None]:
    if ref.startswith(inputs.STORAGE_SCHEME):
        key = ref[len(inputs.STORAGE_SCHEME):].lstrip("/")
        if not storage.exists(key):
            raise FileNotFoundError(
                f"Catalog {kind} '{key}' is missing from storage; restore it before adding this file."
            )
        return storage.read_bytes(key), key
    path = Path(ref)
    if not path.is_file():
        raise FileNotFoundError(f"Catalog {kind} file does not exist: {ref}")
    return path.read_bytes(), None


def _nothing_stored_for_dataset(storage: ObjectStorage, department: str, dataset: str) -> bool:
    """True when this environment holds no input file and no pipeline output
    for the dataset. The add archive (intake/) does not count: add writes it
    before reading the catalog's current file."""

    slug = lookups.slugify(dataset)
    return not storage.list(input_key(department, dataset, "")) and not storage.list(
        paths.table_prefix(department, slug, "")
    )


def _existing_catalog_bytes(
    storage: ObjectStorage, ref: str, kind: str, department: str, dataset: str,
) -> tuple[bytes | None, str | None]:
    """The catalog's current file for this dataset, read to keep its tags.

    (None, None) for a first upload: catalog.yaml can reach main (PR merged)
    before the dataset's first upload to an environment, so it names a key
    that does not exist there yet. Nothing was ever stored for the dataset,
    so there are no tags to keep. If anything is stored for it, the missing
    file is lost rather than new, and this still refuses: its tags may exist
    nowhere else, so restore it first."""

    if ref.startswith(inputs.STORAGE_SCHEME):
        key = ref[len(inputs.STORAGE_SCHEME):].lstrip("/")
        if not storage.exists(key) and _nothing_stored_for_dataset(storage, department, dataset):
            logger.info(
                f"Catalog {kind} '{key}' is not in storage and nothing is stored for "
                f"{department}/{dataset} yet: first upload to this environment"
            )
            return None, None
    return _catalog_bytes_from_ref(storage, ref, kind)


def _metadata_with_tags(
    columns: list[dict],
    metadata_bytes: bytes | None,
    previous_tags: dict[str, str],
) -> bytes | None:
    """Fill only absent tags while keeping every existing metadata value."""

    if metadata_bytes is None:
        headers = ["name", "tag"]
        rows: list[dict[str, str]] = []
        name_header, tag_header = "name", "tag"
    else:
        text = inputs.decode(metadata_bytes)
        reader = csv.DictReader(io.StringIO(text))
        headers = reader.fieldnames or []
        normalized = [_normalize_header(header) for header in headers]
        if len(set(normalized)) != len(normalized):
            raise ValueError("Metadata CSV has duplicate headers after normalization")
        header_by_name = dict(zip(normalized, headers))
        name_header = header_by_name.get("name")
        if not name_header:
            raise ValueError("Metadata CSV must include a 'name' column to generate field tags")
        tag_header = header_by_name.get("tag")
        rows = list(reader)
        if any(None in row and row[None] for row in rows):
            raise ValueError("Metadata CSV has rows with more values than headers")
        for row in rows:
            row.setdefault(name_header, "")
            if tag_header:
                row.setdefault(tag_header, "")

    rows_by_name: dict[str, dict[str, str]] = {}
    for row in rows:
        name = (row.get(name_header) or "").strip()
        if not name:
            continue
        if name in rows_by_name:
            raise ValueError(f"Metadata CSV contains more than one row for field {name!r}")
        rows_by_name[name] = row

    submitted_tags = {
        name: (row.get(tag_header) or "").strip()
        for name, row in rows_by_name.items()
    } if tag_header else {}
    generated = fill_missing_tags(columns, submitted_tags, previous_tags)
    retained = {
        column["name"]: previous_tags[column["name"]]
        for column in columns
        if not submitted_tags.get(column["name"], "").strip()
        and previous_tags.get(column["name"], "").strip()
    }
    tags_to_write = {**retained, **generated}
    if not tags_to_write:
        return metadata_bytes
    if generated:
        logger.info(f"Generated {len(generated)} missing field tag(s)")

    if not tag_header:
        tag_header = "tag"
        headers.append(tag_header)
    for column in columns:
        name = column["name"]
        tag = tags_to_write.get(name)
        if not tag:
            continue
        row = rows_by_name.get(name)
        if row is None:
            row = {header: "" for header in headers}
            row[name_header] = name
            rows.append(row)
            rows_by_name[name] = row
        row[tag_header] = tag

    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=headers, extrasaction="raise")
    writer.writeheader()
    writer.writerows(rows)
    return output.getvalue().encode("utf-8")


def _field_dictionary_with_tags(
    storage: ObjectStorage,
    department: str,
    dataset: str,
    text: str,
    original_bytes: bytes,
    existing_tags: dict[str, dict[str, str]],
) -> bytes:
    from src.schema_registry.parsers.field_dictionary_parser import parse_field_dictionary_text

    parsed = parse_field_dictionary_text(text, require_mandatory_header=True)
    reader = csv.DictReader(io.StringIO(text))
    headers = reader.fieldnames or []
    rows = list(reader)
    normalized = [_normalize_header(header) for header in headers]
    tag_header = dict(zip(normalized, headers)).get("tag")
    generated_by_table: dict[str, dict[str, str]] = {}

    for table_name, details in parsed.items():
        metadata = details["business_metadata"]
        submitted_tags = {
            name: (values.get("tag") or "").strip()
            for name, values in metadata.items()
        }
        generated = fill_missing_tags(
            details["columns"],
            submitted_tags,
            {
                **_previous_tags(storage, department, dataset, table_name),
                **existing_tags.get(table_name, {}),
            },
        )
        if generated:
            generated_by_table[table_name] = generated

    generated_count = sum(len(tags) for tags in generated_by_table.values())
    # Carry existing curated tags into a replacement dictionary as well, so
    # a new blank cell cannot erase them before the next sync.
    for table_name, details in parsed.items():
        previous = {
            **_previous_tags(storage, department, dataset, table_name),
            **existing_tags.get(table_name, {}),
        }
        # Only real tags: a snapshot stored before tags were generated has
        # every tag blank, and carrying those blanks over would wipe the tags
        # just generated for the same columns.
        retained = {
            name: tag.strip() for name, tag in previous.items()
            if (tag or "").strip()
            and not (details["business_metadata"].get(name, {}).get("tag") or "").strip()
        }
        if retained:
            generated_by_table.setdefault(table_name, {}).update(retained)
    if not generated_by_table:
        return original_bytes
    if generated_count:
        logger.info(
            f"Generated {generated_count} missing field tag(s) for the field dictionary"
        )
    if not tag_header:
        tag_header = "tag"
        headers.append(tag_header)

    for row in rows:
        table_name = (row.get("Dataset Name") or "").strip()
        field_name = (row.get("Dataset Field") or "").strip()
        tag = generated_by_table.get(table_name, {}).get(field_name)
        if tag and not (row.get(tag_header) or "").strip():
            row[tag_header] = tag

    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=headers, extrasaction="raise")
    writer.writeheader()
    writer.writerows(rows)
    return output.getvalue().encode("utf-8")


def _tagged_field_dictionary(
    storage: ObjectStorage, catalog_path: Path, department: str, dataset: str, source_bytes: bytes,
) -> bytes:
    """The field dictionary to upload: missing tags filled, every tag the
    catalog's current dictionary or the stored snapshots already have kept."""

    existing_tags = {}
    existing_ref = _current_field_dictionary_ref(catalog_path, department, dataset)
    if existing_ref:
        existing_bytes, _ = _existing_catalog_bytes(
            storage, existing_ref, "field dictionary", department, dataset
        )
        if existing_bytes is not None:
            existing_tags = _field_dictionary_tags(inputs.decode(existing_bytes))
    return _field_dictionary_with_tags(
        storage, department, dataset, inputs.decode(source_bytes), source_bytes, existing_tags,
    )


def _irrigation_rows(text: str) -> tuple[list[str], list[dict[str, str]]]:
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    return list(reader.fieldnames or []), list(reader)


def _irrigation_key(row: dict, dataset: str) -> tuple[str, str]:
    """(table name, field name) exactly as parse_irrigation_field_dictionary
    groups a row: Table Name when given, otherwise the dataset id."""

    from src.schema_registry.parsers.irrigation_parser import _NAME_HEADERS, _cell

    return _cell(row, "Table Name") or dataset, _cell(row, *_NAME_HEADERS)


def _tagged_irrigation_dictionary(
    storage: ObjectStorage, catalog_path: Path, department: str, dataset: str, source_bytes: bytes,
) -> bytes:
    """Irrigation's own field-dictionary layout with every blank `Tags` cell
    filled: kept from the catalog's current dictionary or the stored
    snapshots when one exists there, otherwise generated. Given tags are
    never changed, and every other cell is written back untouched."""

    headers, rows = _irrigation_rows(inputs.decode(source_bytes))
    tag_header = "Tags" if "Tags" in headers else "Tag" if "Tag" in headers else None

    existing: dict[tuple[str, str], str] = {}
    existing_ref = _current_field_dictionary_ref(catalog_path, department, dataset)
    existing_bytes = None
    if existing_ref:
        existing_bytes, _ = _existing_catalog_bytes(
            storage, existing_ref, "field dictionary", department, dataset
        )
    if existing_bytes is not None:
        old_headers, old_rows = _irrigation_rows(inputs.decode(existing_bytes))
        old_tag_header = "Tags" if "Tags" in old_headers else "Tag" if "Tag" in old_headers else None
        if old_tag_header:
            for row in old_rows:
                if (row.get(old_tag_header) or "").strip():
                    existing[_irrigation_key(row, dataset)] = row[old_tag_header].strip()

    by_table: dict[str, list[dict]] = {}
    for row in rows:
        table_name, field_name = _irrigation_key(row, dataset)
        submitted = (row.get(tag_header) or "").strip() if tag_header else ""
        by_table.setdefault(table_name, []).append({"name": field_name, "tag": submitted})

    tags_to_write: dict[tuple[str, str], str] = {}
    for table_name, columns in by_table.items():
        previous = {
            **_previous_tags(storage, department, dataset, table_name),
            **{name: tag for (table, name), tag in existing.items() if table == table_name},
        }
        submitted = {column["name"]: column["tag"] for column in columns if column["tag"]}
        generated = fill_missing_tags(columns, submitted, previous)
        for column in columns:
            name = column["name"]
            if column["tag"]:
                continue
            tag = generated.get(name) or (previous.get(name) or "").strip()
            if tag:
                tags_to_write[(table_name, name)] = tag

    if not tags_to_write:
        return source_bytes
    if not tag_header:
        tag_header = "Tags"
        headers.append(tag_header)
    for row in rows:
        tag = tags_to_write.get(_irrigation_key(row, dataset))
        if tag:
            row[tag_header] = tag
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=headers, extrasaction="raise")
    writer.writeheader()
    writer.writerows(rows)
    return output.getvalue().encode("utf-8")


def _field_dictionary_tags(text: str) -> dict[str, dict[str, str]]:
    from src.schema_registry.parsers.field_dictionary_parser import parse_field_dictionary_text

    parsed = parse_field_dictionary_text(text, require_mandatory_header=True)
    return {
        table_name: {
            name: (values.get("tag") or "").strip()
            for name, values in details["business_metadata"].items()
            if (values.get("tag") or "").strip()
        }
        for table_name, details in parsed.items()
    }


def _yaml() -> YAML:
    y = YAML()
    y.preserve_quotes = True
    y.indent(mapping=2, sequence=4, offset=2)
    y.width = 4096  # never wrap a long storage: path onto a second line
    return y


def update_catalog_text(
    text: str,
    department: str,
    dataset: str,
    source_ref: str,
    department_name: str | None = None,
    table: str | None = None,
    file_format: str | None = None,
    schema: str | None = None,
    metadata_ref: str | None = None,
) -> tuple[str, list[str]]:
    """Return catalog.yaml text with the entry added or updated, plus a
    list of what changed (empty = already up to date). Comments and the
    order of everything else are kept. table=None means `source_ref` is the
    dataset's field dictionary."""

    y = _yaml()
    data = y.load(text)
    if data is None:  # only comments so far -- load them with an empty list so they're kept
        data = y.load(text.rstrip() + "\n\ndepartments:\n")
    changes: list[str] = []

    departments = data.setdefault("departments", CommentedMap())
    if departments is None:
        departments = data["departments"] = CommentedMap()
    dept = departments.get(department)
    if dept is None:
        if not department_name:
            raise ValueError(
                f"Department '{department}' isn't in catalog.yaml yet -- add --department-name \"<full name>\" "
                f"the first time."
            )
        dept = departments[department] = CommentedMap(name=department_name, datasets=CommentedMap())
        changes.append(f"added department {department} ({department_name})")
    elif department_name and dept.get("name") != department_name:
        dept["name"] = department_name
        changes.append(f"renamed department {department} to '{department_name}'")

    datasets = dept.get("datasets")
    if datasets is None:
        datasets = dept["datasets"] = CommentedMap()
    ds = datasets.get(dataset)
    if ds is None:
        ds = datasets[dataset] = CommentedMap((key, None) for key in _DATASET_FIELD_KEYS)
        changes.append(f"added dataset {department}/{dataset} (fill in category, owner, steward, ... when known)")

    if table is None:
        if ds.get("field_dictionary") != source_ref:
            ds["field_dictionary"] = source_ref
            changes.append(f"set field dictionary of {department}/{dataset} to {source_ref}")
    else:
        tables = ds.get("tables")
        if tables is None:
            tables = ds["tables"] = CommentedMap()
        wanted = {"source": source_ref, "format": file_format or guess_format(source_ref)}
        if schema:
            wanted["schema"] = schema
        if metadata_ref:
            wanted["metadata"] = metadata_ref
        entry = tables.get(table)
        if entry is None:
            tables[table] = CommentedMap(wanted)
            changes.append(f"added table {department}/{dataset}/{table}")
        else:
            for key, value in wanted.items():
                if entry.get(key) != value:
                    entry[key] = value
                    changes.append(f"set {key} of {department}/{dataset}/{table} to {value}")

    out = io.StringIO()
    y.dump(data, out)
    new_text = out.getvalue()
    parse_catalog(new_text)  # never write a catalog that sync would reject
    return new_text, changes


def add(
    storage: ObjectStorage,
    catalog_path: str | Path,
    file: str,
    department: str,
    dataset: str,
    table: str | None = None,
    department_name: str | None = None,
    file_format: str | None = None,
    schema: str | None = None,
    metadata_file: str | None = None,
) -> list[str]:
    """Keep the original submission, validate it, then upload it and update catalog.yaml.

    A rejected submission remains in the `intake/add/` archive;
    rejected files never replace the catalog-referenced `inputs/` objects.
    Secondary backup runs only after input and catalog validation succeeds.
    """

    if lookups.slugify(department) != department:
        raise ValueError(f"--department must be lowercase letters, digits and _ (try '{lookups.slugify(department)}')")
    source_path = Path(file)
    if not source_path.is_file():
        raise FileNotFoundError(f"No such file: {file} -- check the path and file name (run the command from data_services/)")
    source_bytes = source_path.read_bytes()
    metadata_path = Path(metadata_file) if metadata_file else None
    metadata_bytes = metadata_path.read_bytes() if metadata_path and metadata_path.is_file() else None
    archived_changes = _archive_submission(
        storage, department, dataset, source_path, source_bytes, metadata_path, metadata_bytes,
    )
    if metadata_path and metadata_bytes is None:
        raise FileNotFoundError(f"No such metadata file: {metadata_file}")
    if metadata_path and metadata_path.name == source_path.name:
        raise ValueError("Source and metadata files must have different file names; they share one storage folder.")

    catalog_path = Path(catalog_path)
    source_upload_bytes = source_bytes
    metadata_upload_path = metadata_path
    metadata_upload_bytes = metadata_bytes
    metadata_key = None
    metadata_ref = None

    if table:
        # Same parse + check sync runs, so a bad file is refused here and
        # never replaces the good one already in inputs/.
        text = inputs.decode(source_bytes)
        columns = parse_source(department, table, file_format or guess_format(file), text)
        validate_schema(f"{department}.{dataset}.{table}", columns)

        existing_ref = _current_metadata_ref(catalog_path, department, dataset, table)
        existing_key = None
        existing_metadata = None
        if existing_ref:
            existing_metadata, existing_key = _existing_catalog_bytes(
                storage, existing_ref, "metadata", department, dataset
            )
        base_metadata = metadata_bytes if metadata_path else existing_metadata
        previous_tags = _previous_tags(storage, department, dataset, table)
        if metadata_path and existing_metadata is not None:
            previous_tags.update(_metadata_tags(existing_metadata))

        enriched_metadata = _metadata_with_tags(
            columns,
            base_metadata,
            previous_tags,
        )
        if metadata_path:
            metadata_upload_bytes = enriched_metadata if enriched_metadata is not None else metadata_bytes
            metadata_key = input_key(department, dataset, metadata_path.name)
            metadata_ref = f"{inputs.STORAGE_SCHEME}{metadata_key}"
        elif existing_ref and existing_key:
            metadata_ref = existing_ref
            if enriched_metadata != base_metadata:
                existing_path = PurePosixPath(existing_key)
                new_name = f"{existing_path.stem}_tagged_{uuid4().hex[:8]}{existing_path.suffix or '.csv'}"
                metadata_upload_path = Path(new_name)
                metadata_upload_bytes = enriched_metadata
                metadata_key = input_key(department, dataset, new_name)
                metadata_ref = f"{inputs.STORAGE_SCHEME}{metadata_key}"
        elif existing_ref:
            metadata_ref = existing_ref
            if enriched_metadata != base_metadata:
                metadata_upload_path = Path(PurePosixPath(existing_ref).name)
                metadata_upload_bytes = enriched_metadata
                metadata_key = input_key(department, dataset, metadata_upload_path.name)
                metadata_ref = f"{inputs.STORAGE_SCHEME}{metadata_key}"
        elif enriched_metadata is not None:
            metadata_upload_path = Path(f"{source_path.stem}_metadata.csv")
            metadata_upload_bytes = enriched_metadata
            metadata_key = input_key(department, dataset, metadata_upload_path.name)
            metadata_ref = f"{inputs.STORAGE_SCHEME}{metadata_key}"
    elif department == "irrigation_dept":
        # This export has no Table Name column values, so validate every
        # group against the reviewed table id (the dataset id here).
        from src.schema_registry.parsers.irrigation_parser import parse_irrigation_field_dictionary

        text = inputs.decode(source_bytes)
        parsed = parse_irrigation_field_dictionary(
            text,
            label=file,
            default_table_name=dataset,
        )
        for parsed_name, details in parsed.items():
            validate_schema(
                f"{department}.{dataset}.{lookups.slugify(parsed_name)}",
                details["columns"],
            )
        source_upload_bytes = _tagged_irrigation_dictionary(storage, catalog_path, department, dataset, source_bytes)
    elif department == "labour_department":
        # One Field Dictionary CSV per dataset, converted from the department's
        # workbook by parsers/labour_xlsx.py. Same header check as every other
        # field dictionary below, plus each table's columns are validated
        # before upload (the shared parser groups by Dataset Name).
        from src.schema_registry.parsers.field_dictionary_parser import parse_field_dictionary_text

        parsed = parse_field_dictionary_text(
            inputs.decode(source_bytes),
            label=file,
            require_mandatory_header=True,
        )
        for parsed_name, details in parsed.items():
            validate_schema(
                f"{department}.{dataset}.{lookups.slugify(parsed_name)}",
                details["columns"],
            )
        source_upload_bytes = _tagged_field_dictionary(storage, catalog_path, department, dataset, source_bytes)
    elif not table:
        from src.schema_registry.parsers.field_dictionary_parser import parse_field_dictionary_text

        parse_field_dictionary_text(inputs.decode(source_bytes), label=file, require_mandatory_header=True)
        source_upload_bytes = _tagged_field_dictionary(storage, catalog_path, department, dataset, source_bytes)

    source_key = input_key(department, dataset, Path(file).name)
    if metadata_key and metadata_key == source_key:
        raise ValueError("Source and metadata files must have different file names; they share one storage folder.")
    new_text, changes = update_catalog_text(
        catalog_path.read_text(encoding="utf-8") if catalog_path.exists() else "",
        department, dataset, f"{inputs.STORAGE_SCHEME}{source_key}",
        department_name=department_name, table=table,
        file_format=file_format or (guess_format(file) if table else None), schema=schema,
        metadata_ref=metadata_ref,
    )
    changes = archived_changes + changes

    from src.storage.backup import backup_after_run

    if not backup_after_run(storage):
        raise RuntimeError(
            "The raw submission is archived in primary storage, but its secondary backup failed. "
            "Validation passed, but catalog/input updates were stopped; run "
            "`python3 -m src.storage.backup copy`, then retry the add."
        )

    uploads = [(source_path, source_key, source_upload_bytes)]
    if metadata_upload_path and metadata_key and metadata_upload_bytes is not None:
        uploads.append((metadata_upload_path, metadata_key, metadata_upload_bytes))
    for local, key, data in uploads:
        storage.write_bytes(key, data)
        changes.insert(0, f"uploaded {local} -> {key} (sha256 {inputs.sha256(data)[:12]}...)")

    if new_text != (catalog_path.read_text(encoding="utf-8") if catalog_path.exists() else ""):
        catalog_path.write_text(new_text, encoding="utf-8")
    return changes


def _main(argv: list[str]) -> int:
    from src.storage import storage_from_env
    from src.storage.backup import backup_after_run
    from src.utils.cli import confirm_changes
    from src.utils.config import load_env

    parser = argparse.ArgumentParser(prog="python3 -m src.schema_registry.add", description=__doc__.split("\n\n")[0])
    parser.add_argument("file", help="the department's file on this machine")
    parser.add_argument("--department", required=True, help="department id, e.g. pwd")
    parser.add_argument("--department-name", help="full name -- needed the first time a department is added")
    parser.add_argument("--dataset", required=True)
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--table", help="table this file describes")
    target.add_argument(
        "--field-dictionary",
        action="store_true",
        help="the file contains field definitions for one or more dataset tables",
    )
    parser.add_argument("--format", choices=["postgres_ddl", "csv"], help="default: .csv -> csv, otherwise postgres_ddl")
    parser.add_argument("--schema", help="database schema name (default public)")
    parser.add_argument("--metadata", help="a business-metadata CSV for the table (descriptions, tags, ...)")
    parser.add_argument("--catalog", default=str(DEFAULT_CATALOG))
    args = parser.parse_args(argv)

    load_env()
    storage = storage_from_env()
    confirm_changes(f"upload {args.file} for {args.department}/{args.dataset} and update catalog.yaml")
    changes = add(
        storage, args.catalog, args.file, args.department, args.dataset,
        table=args.table, department_name=args.department_name, file_format=args.format,
        schema=args.schema, metadata_file=args.metadata,
    )
    print("\n".join(f"  - {c}" for c in changes))
    if any(not c.startswith("uploaded") for c in changes):
        print("\ncatalog.yaml changed -- commit it and open a PR, then run: python3 -m src.schema_registry.sync")
    else:
        print("\ncatalog.yaml already up to date -- just run: python3 -m src.schema_registry.sync")
    return 0 if backup_after_run(storage) else 1


if __name__ == "__main__":
    from src.utils.cli import run_cli

    sys.exit(run_cli("add", _main, sys.argv[1:]))
