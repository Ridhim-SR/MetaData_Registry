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
import io
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap

from src.schema_registry import inputs
from src.schema_registry.catalog import parse_catalog
from src.schema_registry.curate import validate_schema
from src.schema_registry.pipeline import parse_source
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

    if table:
        # Same parse + check sync runs, so a bad file is refused here and
        # never replaces the good one already in inputs/.
        text = inputs.decode(source_bytes)
        validate_schema(f"{department}.{dataset}.{table}", parse_source(department, table, file_format or guess_format(file), text))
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
    elif not table:
        from src.schema_registry.parsers.field_dictionary_parser import parse_field_dictionary_text

        parse_field_dictionary_text(
            inputs.decode(source_bytes),
            label=file,
            require_mandatory_header=True,
        )

    source_key = input_key(department, dataset, Path(file).name)
    metadata_key = input_key(department, dataset, Path(metadata_file).name) if metadata_file else None
    catalog_path = Path(catalog_path)
    new_text, changes = update_catalog_text(
        catalog_path.read_text(encoding="utf-8") if catalog_path.exists() else "",
        department, dataset, f"{inputs.STORAGE_SCHEME}{source_key}",
        department_name=department_name, table=table,
        file_format=file_format or (guess_format(file) if table else None), schema=schema,
        metadata_ref=f"{inputs.STORAGE_SCHEME}{metadata_key}" if metadata_key else None,
    )
    changes = archived_changes + changes

    from src.storage.backup import backup_after_run

    if not backup_after_run(storage):
        raise RuntimeError(
            "The raw submission is archived in primary storage, but its secondary backup failed. "
            "Validation passed, but catalog/input updates were stopped; run "
            "`python3 -m src.storage.backup copy`, then retry the add."
        )

    uploads = [(source_path, source_key, source_bytes)]
    if metadata_path and metadata_key and metadata_bytes is not None:
        uploads.append((metadata_path, metadata_key, metadata_bytes))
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
