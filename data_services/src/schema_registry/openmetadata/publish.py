import json
import os
import re
import threading
import time
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

import requests
from src.utils.config import load_env
from metadata.generated.schema.api.classification.createClassification import (
    CreateClassificationRequest,
)
from metadata.generated.schema.api.classification.createTag import CreateTagRequest
from metadata.generated.schema.api.data.bulkCreateTable import BulkCreateTable
from metadata.generated.schema.api.data.createDatabase import CreateDatabaseRequest
from metadata.generated.schema.api.data.createDatabaseSchema import (
    CreateDatabaseSchemaRequest,
)
from metadata.generated.schema.api.data.createGlossary import CreateGlossaryRequest
from metadata.generated.schema.api.data.createGlossaryTerm import (
    CreateGlossaryTermRequest,
)
from metadata.generated.schema.api.data.createTable import CreateTableRequest
from metadata.generated.schema.api.services.createDatabaseService import (
    CreateDatabaseServiceRequest,
)
from metadata.generated.schema.entity.classification.classification import (
    Classification,
)
from metadata.generated.schema.entity.classification.tag import Tag
from metadata.generated.schema.entity.data.database import Database
from metadata.generated.schema.entity.data.databaseSchema import DatabaseSchema
from metadata.generated.schema.entity.data.glossary import Glossary
from metadata.generated.schema.entity.data.glossaryTerm import GlossaryTerm
from metadata.generated.schema.entity.data.table import Column, DataType, Table, TableType
from metadata.generated.schema.entity.services.connections.database.customDatabaseConnection import (
    CustomDatabaseConnection,
)
from metadata.generated.schema.entity.services.connections.metadata.openMetadataConnection import (
    AuthProvider,
    OpenMetadataConnection,
)
from metadata.generated.schema.entity.services.databaseService import (
    DatabaseConnection,
    DatabaseService,
    DatabaseServiceType,
)
from metadata.generated.schema.entity.teams.team import Team, TeamType
from metadata.generated.schema.entity.teams.user import User
from metadata.generated.schema.security.client.openMetadataJWTClientConfig import (
    OpenMetadataJWTClientConfig,
)
from metadata.generated.schema.type.entityReference import EntityReference
from metadata.generated.schema.type.tagLabel import LabelType, State, TagLabel, TagSource
from metadata.ingestion.ometa.client import APIError
from metadata.ingestion.ometa.ometa_api import OpenMetadata
from tenacity import retry, retry_if_exception, stop_after_attempt, wait_exponential

from src.schema_registry.curate import (
    CATEGORY_LEVELS,
    CLASSIFICATION_LEVELS,
    KNOWN_TAGS,
    validate_category,
    validate_glossary_term,
    validate_tag,
)
from src.schema_registry.registry import lookups
from src.storage import storage_from_env
from src.storage.base import ObjectStorage
from src.utils.logger import get_logger

logger = get_logger(__name__)

# A shared OpenMetadata parent -- service, database, schema, classification,
# tag, glossary, glossary term -- must be created once. Two publish workers
# racing on the same one can get a duplicate-name/conflict error, so creation
# is serialized per entity. Different entities (and each table's own PUT /
# column patch) still run concurrently. Re-entrant because one ensure helper
# may call another on the same thread.
_entity_locks: dict[str, threading.RLock] = {}
_entity_locks_guard = threading.Lock()


def _entity_lock(key: str) -> threading.RLock:
    with _entity_locks_guard:
        lock = _entity_locks.get(key)
        if lock is None:
            lock = _entity_locks[key] = threading.RLock()
        return lock


def _is_transient_error(exc: BaseException) -> bool:
    """Worth retrying: the server didn't answer at all (connection refused,
    DNS blip, timeout) or answered with a 5xx (its own transient failure).
    Never retry a 4xx (e.g. a genuinely unmapped type, bad request) --
    retrying the same broken request just wastes time before failing the
    same way."""

    if isinstance(exc, (requests.exceptions.ConnectionError, requests.exceptions.Timeout)):
        return True
    if isinstance(exc, APIError):
        return exc.status_code is not None and exc.status_code >= 500
    return False


_retry_transient = retry(
    retry=retry_if_exception(_is_transient_error),
    stop=stop_after_attempt(4),
    wait=wait_exponential(multiplier=1, min=1, max=8),
    reraise=True,
)


@_retry_transient
def _get_by_name(client: OpenMetadata, entity, fqn: str, fields: list[str] | None = None):
    if fields is None:
        return client.get_by_name(entity=entity, fqn=fqn)
    return client.get_by_name(entity=entity, fqn=fqn, fields=fields)


@_retry_transient
def _create_or_update(client: OpenMetadata, request):
    return client.create_or_update(request)


@_retry_transient
def _patch_entity(client: OpenMetadata, rest_suffix: str, entity_id, patch: list[dict]) -> None:
    client.client.patch(path=f"{rest_suffix}/{entity_id}", data=json.dumps(patch))


def _replace_entity_fields(
    client: OpenMetadata, rest_suffix: str, entity_id, fields: dict, op: str = "replace"
) -> None:
    """create_or_update()'s PUT merges array/object fields (tags, extension)
    instead of replacing them -- verified live: clearing a dataset's
    `category`/custom-property value in _lookups/datasets.csv and
    republishing left the old tag/extension values stuck in OpenMetadata.
    A JSON-Patch `replace` on the exact fields that carry this risk is the
    only way a cleared value actually clears here too.

    Every field here must therefore always be sent on the PUT as well
    (non-null, empty list included) -- `replace` needs the path to exist in
    the entity's JSON, and OpenMetadata omits null fields from its responses.

    `op="add"` sets a path whether or not it exists yet (JSON-Patch `add` on
    an existing object member replaces it) -- used for per-column tags,
    where a column with no tags may not carry a `tags` member at all."""

    patch = [{"op": op, "path": f"/{field}", "value": value} for field, value in fields.items()]
    _patch_entity(client, rest_suffix, entity_id, patch)


# Where curate.py's per-column `tag`/`classification`/`glossary_term`
# values land in OpenMetadata -- one fixed Classification for each of the
# first two (their values are a small, code-defined vocabulary: KNOWN_TAGS
# and CLASSIFICATION_LEVELS in curate.py; KNOWN_TAGS is derived from
# AUTO_TAG_RULES but the rules no longer assign anything themselves), one
# fixed Glossary for the third (its values are free text from a department's
# Field Dictionary).
_TAG_CLASSIFICATION = "FieldTag"
_MDSF_CLASSIFICATION = "MDSF"
_SENSITIVITY_CLASSIFICATION = "DataSensitivity"
_GLOSSARY = "BusinessGlossary"

# The MDSF per-field levels, reused verbatim as the OpenMetadata tag
# descriptions so anyone browsing the catalog sees what a level means
# without leaving OpenMetadata.
_MDSF_LEVEL_DESCRIPTIONS = {
    "Public": "No risk of disclosure or re-identification.",
    "Internal": "Internal use only; low sensitivity.",
    "Confidential": "Sensitive; restricted access.",
    "Restricted": "Highly sensitive; need-to-know basis.",
    "PII": "Personally identifiable information.",
    "Financial": "Financial data requiring protection.",
    "Health": "Health or medical data.",
}

# Only the Postgres types curate.py's KNOWN_POSTGRES_TYPES actually allows
# through -- everything else already fails validation before it gets here.
_TYPE_MAP: dict[str, DataType] = {
    "integer": DataType.INT,
    "bigint": DataType.BIGINT,
    "smallint": DataType.SMALLINT,
    "serial": DataType.INT,
    "bigserial": DataType.BIGINT,
    "character varying": DataType.VARCHAR,
    "varchar": DataType.VARCHAR,
    "character": DataType.CHAR,
    "text": DataType.TEXT,
    "double precision": DataType.DOUBLE,
    "real": DataType.FLOAT,
    "numeric": DataType.NUMERIC,
    "decimal": DataType.DECIMAL,
    "boolean": DataType.BOOLEAN,
    "date": DataType.DATE,
    "timestamp without time zone": DataType.TIMESTAMP,
    "timestamp with time zone": DataType.TIMESTAMPZ,
    "time": DataType.TIME,
    "json": DataType.JSON,
    "jsonb": DataType.JSON,
    "uuid": DataType.UUID,
    "bytea": DataType.BYTEA,
}
# OM server rejects these types without an explicit dataLength.
_LENGTH_REQUIRED_TYPES = {DataType.CHAR, DataType.VARCHAR}
_DEFAULT_LENGTH = 256


def get_client(host_port: str, jwt_token: str) -> OpenMetadata:
    # Quick reachability check first: the SDK otherwise retries for ~35 s and
    # floods the screen with its own warnings before failing.
    try:
        requests.get(f"{host_port.rstrip('/')}/v1/system/version", timeout=8)
    except (requests.exceptions.ConnectionError, requests.exceptions.Timeout) as exc:
        raise requests.exceptions.ConnectionError(f"OpenMetadata at {host_port} isn't reachable") from exc
    server_config = OpenMetadataConnection(
        hostPort=host_port,
        authProvider=AuthProvider.openmetadata,
        securityConfig=OpenMetadataJWTClientConfig(jwtToken=jwt_token),
    )
    return OpenMetadata(server_config)


def _unwrap(value):
    """SDK v2 entities wrap scalars in RootModels (e.g. EntityName(root='x'))."""
    root = getattr(value, "root", None)
    return root if root is not None else value


def _fqn(entity) -> str:
    name = getattr(entity, "fullyQualifiedName", None) or getattr(entity, "name", None)
    return str(_unwrap(name))


def _get_or_none(client: OpenMetadata, entity, fqn: str):
    try:
        return _get_by_name(client, entity, fqn)
    except Exception as exc:  # noqa: BLE001
        if "not found" in str(exc).lower() or "404" in str(exc):
            return None
        raise


def _tag_label(tag_fqn: str, source: TagSource) -> TagLabel:
    # Automated/Confirmed: curate.py assigned this, not a human clicking a
    # tag on in the OpenMetadata UI, and we're not hedging it as a mere
    # suggestion -- it's the pipeline's actual answer for this column.
    return TagLabel(tagFQN=tag_fqn, source=source, labelType=LabelType.Automated, state=State.Confirmed)


def _column_tags(row: dict) -> list[TagLabel]:
    """curate.py's `tag`/`classification`/`glossary_term` columns, mapped to
    where publish_table() ensures them to live in OpenMetadata (see
    _ensure_tags_and_terms)."""

    tags = []
    if row.get("tag"):
        tags.append(_tag_label(f"{_TAG_CLASSIFICATION}.{row['tag']}", TagSource.Classification))
    if row.get("classification"):
        tags.append(_tag_label(f"{_MDSF_CLASSIFICATION}.{row['classification']}", TagSource.Classification))
    if row.get("glossary_term"):
        tags.append(_tag_label(f"{_GLOSSARY}.{row['glossary_term']}", TagSource.Glossary))
    return tags


def _columns_for_put(columns: list[Column]) -> list[Column]:
    """Strip the MDSF classification labels from the CreateTableRequest.

    create_or_update()'s PUT merges each column's submitted tags with the
    ones already on the entity (tag_usage rows the table API GET doesn't
    even return), and OpenMetadata 2.x rejects that merged list when it
    holds two labels of the mutuallyExclusive MDSF classification
    (MDSF.PII + MDSF.Public) with HTTP 400. That made a reclassify
    deadlock: the PUT that carries the new level could never land because
    the old one was still stored. Send only the non-MDSF tags (FieldTag /
    glossary terms merge harmlessly) and let _replace_column_fields()'s
    JSON-Patch -- an `add` on the exact `columns/N/tags` member, which
    replaces it -- set the exact list afterwards; that *does* swap the old
    MDSF label for the new one (verified against local OpenMetadata 2.0.2)."""

    put_columns = []
    for column in columns:
        clone = column.model_copy(deep=True)
        clone.tags = [
            tag
            for tag in (column.tags or [])
            if not str(tag.model_dump(mode="json").get("tagFQN", "")).startswith(_MDSF_CLASSIFICATION + ".")
        ]
        put_columns.append(clone)
    return put_columns


def _display_label(row: dict) -> str:
    """The single human-facing type label OpenMetadata should show."""

    return (row.get("readable_type") or "").strip()


def _to_column(row: dict) -> Column:
    raw_type = row["data_type"].strip().lower()
    data_type = _TYPE_MAP.get(raw_type)
    if data_type is None:
        raise ValueError(
            f"No OpenMetadata mapping for Postgres type '{row['data_type']}' "
            f"(column '{row['name']}') -- add one to _TYPE_MAP."
        )

    kwargs = {
        "name": row["name"],
        "dataType": data_type,
        "description": row.get("business_description") or None,
        # The PUT still merges these with whatever tags the column already
        # has -- _replace_column_fields() is what actually makes them exact.
        "tags": _column_tags(row),
    }
    # The Hindi name is a display label for the column, so it goes to
    # OpenMetadata's `displayName` -- keeping `name` as the stable English
    # identifier that queries and lineage use.
    name_hindi = (row.get("name_hindi") or "").strip()
    if name_hindi:
        kwargs["displayName"] = name_hindi
    # A plain-language type ("Numeric", "Text") is what the catalog UI
    # shows instead of the raw Postgres type. Units remain in extraMetadata
    # for machine use and do not alter the type returned to API consumers.
    display = _display_label(row)
    if display:
        kwargs["dataTypeDisplay"] = display
    if data_type in _LENGTH_REQUIRED_TYPES:
        length = row.get("length")
        kwargs["dataLength"] = int(length) if length else _DEFAULT_LENGTH
    return Column(**kwargs)


def _is_denied(exc: Exception) -> bool:
    return getattr(exc, "status_code", None) == 403 or "denied" in str(exc).lower()


def _ensure_service(
    client: OpenMetadata,
    service_name: str,
    display_name: str = "",
    description: str = "",
) -> DatabaseService:
    """Get or create the department's service. `service_name` (the id, e.g.
    pwd) is what identifies it; `display_name` (the full department name) is
    only the label people see. A description is published as the service's
    About text. Setting the display name is best effort: OpenMetadata's
    ingestion bot may not be allowed to edit it, and that must never stop a
    table from being published."""

    with _entity_lock(f"service:{service_name}"):
        return _ensure_service_unlocked(client, service_name, display_name, description)


def _ensure_service_unlocked(
    client: OpenMetadata,
    service_name: str,
    display_name: str,
    description: str,
) -> DatabaseService:
    existing = _get_or_none(client, DatabaseService, service_name)
    if existing:
        current = _unwrap(getattr(existing, "displayName", None)) or ""
        if display_name and current != display_name:
            try:
                _replace_entity_fields(client, "/services/databaseServices", _unwrap(existing.id),
                                       {"displayName": display_name}, op="add")
            except Exception as exc:  # noqa: BLE001
                if not _is_denied(exc):
                    raise
                logger.warning(_display_name_denied("service", service_name, display_name))
        current_description = _unwrap(getattr(existing, "description", None)) or ""
        if description and current_description != description:
            _replace_entity_fields(
                client,
                "/services/databaseServices",
                _unwrap(existing.id),
                {"description": description},
                op="add",
            )
        return existing

    def create(with_display_name: bool):
        return _create_or_update(
            client,
            CreateDatabaseServiceRequest(
                name=service_name,
                displayName=(display_name or None) if with_display_name else None,
                description=description or None,
                serviceType=DatabaseServiceType.CustomDatabase,
                connection=DatabaseConnection(
                    config=CustomDatabaseConnection(type="CustomDatabase", sourcePythonClass="custom")
                ),
            ),
        )

    try:
        return create(with_display_name=True)
    except Exception as exc:  # noqa: BLE001
        if not display_name or not _is_denied(exc):
            raise
        logger.warning(_display_name_denied("service", service_name, display_name))
        return create(with_display_name=False)


def _display_name_denied(entity_type: str, entity_name: str, display_name: str) -> str:
    return (
        f"Couldn't set the display name '{display_name}' on {entity_type} '{entity_name}': "
        "OpenMetadata's ingestion bot isn't allowed to edit display names. Publishing continues. "
        "Set it once in the UI or grant the bot display-name permission."
    )


# Dataset-level fields (_lookups/datasets.csv) that don't map to a built-in
# Database field -- pushed instead as OpenMetadata Custom Properties on the
# Database entity type (one-time setup: see setup_custom_properties.py).
_CUSTOM_PROPERTY_NAMES = {
    "api_available": "apiAvailable",
    "owner": "datasetOwner",
    "steward": "datasetSteward",
    "frequency": "frequency",
    "timeline": "timeline",
    "dataset_type": "datasetType",
    "schema_source": "schemaSource",
}


def _resolve_owner(client: OpenMetadata, owner: str) -> EntityReference | None:
    """Resolve a dataset's free-text `owner` (`_lookups/datasets.csv`) to an
    existing OpenMetadata User or Team, so the Database's built-in Owners
    field gets populated and everything driven by it -- ownership-based
    access rules, "my assets" filters, ownership reports -- actually applies.

    Tries User first, then Team, by fully-qualified name (for a user that
    can be either the username or the email address). Returns None when
    nothing matches: that's a warning, not a failure -- the raw text still
    lands in the `datasetOwner` custom property, and the owner can be
    created in OpenMetadata later and picked up by the next republish."""

    if not owner:
        return None

    candidates = list(dict.fromkeys([owner, owner.split("@", 1)[0]] if "@" in owner else [owner]))
    for candidate in candidates:
        for entity, entity_type in ((User, "user"), (Team, "team")):
            found = _get_or_none(client, entity, candidate)
            if found is None:
                continue
            if entity is Team and getattr(found, "teamType", None) != TeamType.Group:
                logger.warning(
                    f"Dataset owner '{owner}' matches OpenMetadata team '{candidate}' of type "
                    f"{_unwrap(getattr(found, 'teamType', None))}, but only Group teams can own "
                    f"entities -- skipping it. Change the team type to Group (or use a Group team) "
                    f"and republish."
                )
                continue
            name = str(_unwrap(found.name))
            return EntityReference(
                id=str(_unwrap(found.id)),
                type=entity_type,
                name=name,
                fullyQualifiedName=str(_unwrap(getattr(found, "fullyQualifiedName", None) or name)),
                displayName=str(_unwrap(getattr(found, "displayName", None) or name)),
            )

    logger.warning(
        f"Dataset owner '{owner}' matches no OpenMetadata user or team -- the built-in Owners "
        f"field stays unset (the datasetOwner custom property still records the text). "
        f"Create the user/team in OpenMetadata, or fix the owner in _lookups/datasets.csv."
    )
    return None


# One JSON string on each Table (a Custom Property, created by
# setup_custom_properties.py) with what the curated schema holds that has no
# place in OpenMetadata's own fields -- kept in case it's wanted later.
EXTRA_METADATA_PROPERTY = "extraMetadata"

# Each column's MDSF level (curate.py `classification`) -- a string Custom
# Property on OpenMetadata's tableColumn type (setup_custom_properties.py),
# kept apart from the column's FieldTag tags so the two never look alike.
COLUMN_CLASSIFICATION_PROPERTY = "classification"
_PUBLISHED_ELSEWHERE = {"table_id", "name", "business_description", "tag", "classification", "glossary_term",
                        "ingestion_timestamp", "readable_type"}


def _extra_metadata_json(curated_columns: list[dict], curated_path: str) -> str:
    """Every curated column field that isn't shown elsewhere in OpenMetadata,
    blanks left out, as one compact JSON string (same input -> same string,
    so a re-publish with nothing new changes nothing)."""

    columns = []
    for row in curated_columns:
        extra = {k: v for k, v in row.items() if k not in _PUBLISHED_ELSEWHERE and v not in ("", None)}
        columns.append({"name": row["name"], **extra})
    snapshot = curated_columns[0].get("ingestion_timestamp", "") if curated_columns else ""
    return json.dumps({"curated_file": curated_path, "snapshot": snapshot, "columns": columns},
                      separators=(",", ":"), sort_keys=True)


def _ensure_database(
    client: OpenMetadata,
    service_fqn: str,
    database_name: str,
    description: str = "",
    category: str = "",
    custom_properties: dict | None = None,
    owner_ref: EntityReference | None = None,
    display_name: str = "",
) -> Database:
    """Unlike _ensure_service/_ensure_schema, always create-or-update (never
    short-circuits on an existing entity) -- `description`/`category`/
    `custom_properties` are dataset-level fields from _lookups/datasets.csv
    that can be confirmed or changed on a later run, same reasoning as why
    the table itself is always create-or-update rather than get-or-create."""

    with _entity_lock(f"database:{service_fqn}.{database_name}"):
        return _ensure_database_unlocked(
            client,
            service_fqn,
            database_name,
            description,
            category,
            custom_properties,
            owner_ref,
            display_name,
        )


def _ensure_database_unlocked(
    client: OpenMetadata,
    service_fqn: str,
    database_name: str,
    description: str,
    category: str,
    custom_properties: dict | None,
    owner_ref: EntityReference | None,
    display_name: str,
) -> Database:
    tags = [_tag_label(f"{_SENSITIVITY_CLASSIFICATION}.{category}", TagSource.Classification)] if category else []
    # Every custom property name is always included, blank ("") if unset --
    # so the field is visibly present (not yet answered) rather than the
    # whole `extension` silently disappearing when nothing's been set yet.
    custom_properties = custom_properties or {}
    extension = {name: custom_properties.get(field, "") for field, name in _CUSTOM_PROPERTY_NAMES.items()}
    # `owners` is always a list, empty when nothing resolved: _replace_entity_fields()
    # does a JSON-Patch `replace` on it, and `replace` needs the path to exist
    # in the entity OpenMetadata just returned. Sending [] is accepted the same
    # way column `tags: []` is (see _to_column).
    owners = [owner_ref] if owner_ref else []
    database_fqn = f"{service_fqn}.{database_name}"
    existing = _get_or_none(client, Database, database_fqn)
    if existing is not None:
        current_display_name = _unwrap(getattr(existing, "displayName", None)) or ""
        if display_name and current_display_name != display_name:
            try:
                _replace_entity_fields(
                    client,
                    "/databases",
                    _unwrap(existing.id),
                    {"displayName": display_name},
                    op="add",
                )
            except Exception as exc:  # noqa: BLE001
                if not _is_denied(exc):
                    raise
                logger.warning(_display_name_denied("database", database_fqn, display_name))
        request_display_name = None
    else:
        request_display_name = display_name or None

    def create(display_name_value: str | None) -> Database:
        return _create_or_update(
            client,
            CreateDatabaseRequest(
                name=database_name,
                displayName=display_name_value,
                service=service_fqn,
                description=description or None,
                tags=tags,
                extension=extension,
                owners=owners,
            ),
        )

    if existing is None:
        try:
            database = create(request_display_name)
        except Exception as exc:  # noqa: BLE001
            if not display_name or not _is_denied(exc):
                raise
            logger.warning(_display_name_denied("database", database_fqn, display_name))
            database = create(None)
    else:
        database = create(None)

    fields = {
        "description": description or "",
        "tags": [t.model_dump(mode="json", exclude_none=True) for t in tags],
        "extension": extension,
        "owners": [o.model_dump(mode="json", exclude_none=True) for o in owners],
    }
    _replace_entity_fields(client, "/databases", _unwrap(database.id), fields, op="add")
    return database


def _ensure_schema(client: OpenMetadata, database_fqn: str, schema_name: str) -> DatabaseSchema:
    fqn = f"{database_fqn}.{schema_name}"
    with _entity_lock(f"schema:{fqn}"):
        existing = _get_or_none(client, DatabaseSchema, fqn)
        if existing:
            return existing
        return _create_or_update(client, CreateDatabaseSchemaRequest(name=schema_name, database=database_fqn))


def _ensure_classification(client: OpenMetadata, name: str, description: str) -> Classification:
    with _entity_lock(f"classification:{name}"):
        existing = _get_or_none(client, Classification, name)
        if existing:
            return existing
        return _create_or_update(client, CreateClassificationRequest(name=name, description=description))


def _ensure_tag(client: OpenMetadata, classification_name: str, tag_name: str, description: str) -> Tag:
    fqn = f"{classification_name}.{tag_name}"
    with _entity_lock(f"tag:{fqn}"):
        existing = _get_or_none(client, Tag, fqn)
        if existing:
            return existing
        return _create_or_update(
            client, CreateTagRequest(classification=classification_name, name=tag_name, description=description)
        )


def _ensure_glossary(client: OpenMetadata, name: str, description: str) -> Glossary:
    with _entity_lock(f"glossary:{name}"):
        existing = _get_or_none(client, Glossary, name)
        if existing:
            return existing
        return _create_or_update(client, CreateGlossaryRequest(name=name, description=description))


def _ensure_glossary_term(client: OpenMetadata, glossary_name: str, term_name: str, description: str) -> GlossaryTerm:
    fqn = f"{glossary_name}.{term_name}"
    with _entity_lock(f"glossary_term:{fqn}"):
        existing = _get_or_none(client, GlossaryTerm, fqn)
        if existing:
            return existing
        return _create_or_update(
            client, CreateGlossaryTermRequest(glossary=glossary_name, name=term_name, description=description)
        )


def _unique_in_order(values: Iterable[str]) -> list[str]:
    return list(dict.fromkeys(v for v in values if v))


# MDSF (Model Data Sharing Framework, MeitY draft, 31 Aug 2026) section 5.1's
# own category definitions, reused as the OpenMetadata Tag description so
# anyone browsing the catalog sees what a CAT-x label actually means without
# leaving OpenMetadata. The same text lives in samples/cat_definitions.txt,
# which is what ai_metadata feeds the model when it drafts a `category` --
# keep the two in step.
# Keys are the entire allowed vocabulary for a dataset's `category`
# (curate.CATEGORY_LEVELS) -- anything else is rejected instead of being
# published as a new tag next to the real ones.
_CAT_DESCRIPTIONS = {
    "CAT-1": "Open Access -- fully anonymised, aggregated, or non-personal data; no risk of "
             "re-identification. Examples: aggregate statistics, counts, district-level "
             "summaries, reference data. Access: open, no login required.",
    "CAT-2": "Registered Access -- de-identified data useful to researchers, start-ups and "
             "civil society; individual identity not exposed. Examples: anonymised scheme "
             "data, de-identified health datasets, economic statistics. Access: login / KYC "
             "and a purpose declaration.",
    "CAT-3": "Restricted Access -- personal or sensitive data at individual or entity level; "
             "shared only with DPDPA-compliant consent or a specific legal mandate. Examples: "
             "vehicle / DL records, Aadhaar-linked records, individual scheme benefits. "
             "Access: API-based, purpose-bound, annual renewal.",
    "CAT-4": "Non-Shareable -- classified, national-security-sensitive, or legally restricted "
             "data. Examples: intelligence records, Cabinet deliberations, strategic "
             "infrastructure data. Access: not shared externally; internal government "
             "network only.",
}

# The framework's decision rules, carried on the classification itself (one
# description for the whole CAT axis) rather than repeated on every tag.
_CAT_CLASSIFICATION_DESCRIPTION = (
    "Model Data Sharing Framework data classification categories (MeitY draft, 31 Aug 2026, "
    "section 5.1), assigned per dataset in _lookups/datasets.csv: CAT-1 Open Access, "
    "CAT-2 Registered Access, CAT-3 Restricted Access, CAT-4 Non-Shareable. "
    "When in doubt, the higher (more restrictive) category applies. Direct identifiers -- "
    "name, Aadhaar, PAN, mobile, email, passport number, voter ID, driving licence number, "
    "vehicle registration, account number -- make a dataset personal or entity-level, "
    "i.e. CAT-3."
)


_CATEGORY_RE = re.compile(r"^CAT-(\d+)$", re.IGNORECASE)


def _category_level(value: str) -> int | None:
    match = _CATEGORY_RE.match((value or "").strip())
    return int(match.group(1)) if match else None


def _check_category_covers_columns(table_id: str, category: str, curated_columns: list[dict]) -> None:
    """MDSF: when a dataset mixes categories, the highest one applies. So a
    dataset published as CAT-1 (Open) while one of its columns is CAT-3
    (Restricted) would advertise restricted data as open -- refuse that
    before anything is written to OpenMetadata.

    A blank dataset category (not confirmed yet) is only warned about, since
    most datasets are still waiting on their department's answer.

    Only columns whose `classification` is itself a CAT-<n> value take part.
    curate.CLASSIFICATION_LEVELS' 7-level vocabulary (Public, Internal, ...)
    is a different axis, published under the MDSF classification, so those
    columns deliberately don't feed this check."""

    column_levels = {
        row["name"]: level
        for row in curated_columns
        if (level := _category_level(row.get("classification", ""))) is not None
    }
    if not column_levels:
        return
    highest = max(column_levels.values())
    highest_columns = sorted(name for name, level in column_levels.items() if level == highest)

    dataset_level = _category_level(category)
    if dataset_level is None:
        if category:
            raise ValueError(f"{table_id}: dataset category '{category}' isn't a CAT-<n> value.")
        logger.warning(
            f"{table_id}: dataset has no category yet, but column(s) {', '.join(highest_columns)} "
            f"are CAT-{highest}. Set the dataset's CATEGORY to at least CAT-{highest}."
        )
        return
    if dataset_level < highest:
        raise ValueError(
            f"{table_id}: dataset category is {category} but column(s) {', '.join(highest_columns)} "
            f"are CAT-{highest}. Under MDSF the highest category applies -- set the dataset's "
            f"CATEGORY to at least CAT-{highest}, or pass allow_category_below_columns=True if "
            f"those columns are removed/anonymised before sharing."
        )


def _ensure_sensitivity_tag(client: OpenMetadata, category: str) -> None:
    """Dataset-level `category` (publish_table) -- the MDSF CAT-1..CAT-4
    vocabulary attached to the Database entity. Column levels live in
    _ensure_mdsf_levels instead: they are a different axis (per-field
    sensitivity), published under the MDSF classification.

    Validated here as well as in pipeline.run(): publish_table() is also
    called on its own (republish, standalone republish), and `category` may
    still hold a value written before the validation existed."""

    if not validate_category(category):
        raise ValueError(
            f"Unknown category '{category}' -- allowed: {', '.join(CATEGORY_LEVELS)} "
            f"(MDSF CAT levels, exactly as written). Not publishing it as a tag."
        )
    _ensure_classification(
        client,
        _SENSITIVITY_CLASSIFICATION,
        _CAT_CLASSIFICATION_DESCRIPTION,
    )
    _ensure_tag(
        client,
        _SENSITIVITY_CLASSIFICATION,
        category,
        _CAT_DESCRIPTIONS.get(category, f"MDSF data classification category {category}."),
    )


def _ensure_mdsf_levels(client: OpenMetadata) -> None:
    """Create the MDSF tag classification and all of its level tags.

    All of CLASSIFICATION_LEVELS, not just the levels this snapshot uses, so
    a column tagged later (or by another department) always resolves; also
    `mutuallyExclusive` so a column carries at most one level, matching
    curate_schema()'s single-`classification` model.
    """

    existing = _get_or_none(client, Classification, _MDSF_CLASSIFICATION)
    if existing is None:
        _create_or_update(
            client,
            CreateClassificationRequest(
                name=_MDSF_CLASSIFICATION,
                description=(
                    "MDSF per-field data classification levels, ordered from least to "
                    "most restrictive. Applied per column by the schema-registry pipeline."
                ),
                mutuallyExclusive=True,
            ),
        )
    for level in CLASSIFICATION_LEVELS:
        if _get_or_none(client, Tag, f"{_MDSF_CLASSIFICATION}.{level}") is None:
            _ensure_tag(
                client,
                _MDSF_CLASSIFICATION,
                level,
                _MDSF_LEVEL_DESCRIPTIONS.get(level, ""),
            )


_CATEGORY_RE = re.compile(r"^CAT-(\d+)$", re.IGNORECASE)

def _patch_table_fields(
    client: OpenMetadata,
    table,
    columns: list[Column],
    curated_columns: list[dict],
    curated_path: str,
    display_name: str = "",
) -> None:
    """Set the table extension and each column's tags/descriptions.

    Two OpenMetadata 2.0.2 update quirks make the explicit patch necessary:

    * `create_or_update()`'s PUT merges column tags with the ones already
      there, so a column moved from CAT-3 to CAT-1 would carry both labels.
    * The PUT ignores a changed `description` on an existing column (verified
      live: a re-publish left the old text in place), so a department's
      corrected description would never reach the catalogue.
    * The same holds for a column's `displayName` (its Hindi name; verified
      live 2026-12-10: Shops `application_id` kept its old label).

    Match columns by name against the entity the server returned (its order,
    not ours). Tags are always sent, so clearing them really clears them; a
    description is only sent when the curated snapshot has one, because a
    blank cell means "not answered" (the snapshot's carry-forward already
    keeps the previous text). A column display name is sent only when it
    differs from the stored one: Dev's bot policy denies EditDisplayName, and
    a no-op edit would trip it on every re-publish. If the edit is denied, the
    patch is retried without any display name so tags and descriptions still
    land. The extension and column fields share one patch request to avoid an
    extra round trip per table."""

    server_columns = [c for c in (getattr(table, "columns", None) or []) if c is not None]
    server_names = [str(_unwrap(c.name)) for c in server_columns]
    fields = {
        "extension": {
            EXTRA_METADATA_PROPERTY: _extra_metadata_json(curated_columns, curated_path),
        }
    }
    if display_name:
        fields["displayName"] = display_name
    for column in columns:
        name = str(_unwrap(column.name))
        if name not in server_names:
            raise ValueError(f"Column '{name}' missing from {_fqn(table)} after publish -- can't set its fields.")
        index = server_names.index(name)
        fields[f"columns/{index}/tags"] = [t.model_dump(mode="json", exclude_none=True) for t in column.tags or []]
        description = _unwrap(getattr(column, "description", None)) or ""
        if description:
            fields[f"columns/{index}/description"] = description
        column_display = _unwrap(getattr(column, "displayName", None)) or ""
        stored_display = _unwrap(getattr(server_columns[index], "displayName", None)) or ""
        if column_display and column_display != stored_display:
            fields[f"columns/{index}/displayName"] = column_display
    patch = [{"op": "add", "path": f"/{field}", "value": value} for field, value in fields.items()]
    display_fields = [field for field in fields if field.endswith("displayName")]
    try:
        _patch_entity(client, "/tables", _unwrap(table.id), patch)
    except Exception as exc:  # noqa: BLE001
        if not display_fields or not _is_denied(exc):
            raise
        if display_name:
            logger.warning(_display_name_denied("table", _fqn(table), display_name))
        for field in display_fields:
            if field != "displayName":
                column_name = server_names[int(field.split("/")[1])]
                logger.warning(_display_name_denied("column", f"{_fqn(table)}.{column_name}", fields[field]))
            fields.pop(field)
        patch = [{"op": "add", "path": f"/{field}", "value": value} for field, value in fields.items()]
        _patch_entity(client, "/tables", _unwrap(table.id), patch)


def _ensure_tags_and_terms(client: OpenMetadata, curated_columns: list[dict]) -> None:
    """Create-or-reuse every Classification/Tag/Glossary/GlossaryTerm the
    curated columns reference, before the table request tries to attach
    them as TagLabels -- OpenMetadata won't accept a TagLabel pointing at a
    tag/term that doesn't exist yet.

    Also the last line of defence for item 14: curate_schema() already
    rejects unknown tags and "."-containing glossary terms, but publish can
    run against a snapshot curated before that validation existed."""

    tags = _unique_in_order(row.get("tag", "") for row in curated_columns)
    classifications = _unique_in_order(row.get("classification", "") for row in curated_columns)
    glossary_terms = _unique_in_order(row.get("glossary_term", "") for row in curated_columns)

    for tag in tags:
        if not validate_tag(tag):
            raise ValueError(
                f"Unknown tag '{tag}' -- allowed: {', '.join(KNOWN_TAGS)}. "
                f"Add it to KNOWN_TAGS in curate.py if it is a real new tag."
            )
    for term in glossary_terms:
        if not validate_glossary_term(term):
            raise ValueError(f"Glossary term '{term}' contains '.', which breaks OpenMetadata's FQN.")

    if tags:
        _ensure_classification(
            client,
            _TAG_CLASSIFICATION,
            "Column tags supplied by a department's Field Dictionary or an "
            "ai_metadata draft and approved at review. curate.py's KNOWN_TAGS "
            "is the closed list a tag must be in to be published -- tags are no "
            "longer guessed from the column name at ingest time.",
        )
        for tag in tags:
            _ensure_tag(
                client,
                _TAG_CLASSIFICATION,
                tag,
                f"Supplied by a reviewed field dictionary or metadata draft for '{tag}'.",
            )
    if classifications:
        _ensure_mdsf_levels(client)
    if glossary_terms:
        _ensure_glossary(
            client, _GLOSSARY, "Business terms attached to columns via a department's Field Dictionary (business_metadata_file)."
        )
        for term in glossary_terms:
            _ensure_glossary_term(
                client, _GLOSSARY, term, "Business term supplied via a department's Field Dictionary (business_metadata_file)."
            )


@dataclass
class _PreparedTable:
    table_id: str
    expected_fqn: str
    curated_path: str
    curated_columns: list[dict]
    columns: list[Column]
    request: CreateTableRequest
    display_name: str = ""


def _prepare_table(
    client: OpenMetadata,
    storage: ObjectStorage,
    table_id: str,
    service_name: str | None = None,
    allow_category_below_columns: bool = False,
) -> _PreparedTable:
    department_id, dataset_slug, table_slug = table_id.split(".")
    dataset_id = f"{department_id}.{dataset_slug}"

    table_row = lookups.get_table(storage, table_id)
    if table_row is None:
        raise ValueError(f"Unknown table_id '{table_id}' -- not found in {lookups.TABLES_PATH}")
    if table_row.get("deleted"):
        raise ValueError(
            f"{table_id} was soft-deleted on {table_row['deleted']} -- it stays out of "
            "OpenMetadata until it is re-ingested (run() re-registers it and clears the mark)."
        )
    dataset_row = lookups.get_dataset(storage, dataset_id) or {}
    curated_path = lookups.latest_curated_snapshot_path(storage, department_id, dataset_slug, table_slug)
    curated_columns = storage.read_csv(curated_path)
    category = dataset_row.get("category", "")

    if allow_category_below_columns:
        logger.warning(f"{table_id}: dataset-vs-column category check skipped (allow_category_below_columns=True)")
    else:
        _check_category_covers_columns(table_id, category, curated_columns)

    service = _ensure_service(
        client,
        service_name or department_id,
        lookups.department_name(storage, department_id),
        lookups.department_description(storage, department_id),
    )
    if category:
        _ensure_sensitivity_tag(client, category)
    database = _ensure_database(
        client,
        _fqn(service),
        dataset_slug,
        description=dataset_row.get("dataset_description", ""),
        display_name=dataset_row.get("display_name", ""),
        category=category,
        custom_properties={
            "api_available": dataset_row.get("api_available", ""),
            "owner": dataset_row.get("owner", ""),
            "steward": dataset_row.get("steward", ""),
            "frequency": dataset_row.get("frequency", ""),
            "timeline": dataset_row.get("timeline", ""),
            "dataset_type": dataset_row.get("dataset_type", ""),
            "schema_source": dataset_row.get("schema_source", ""),
        },
        owner_ref=_resolve_owner(client, dataset_row.get("owner", "")),
    )
    schema = _ensure_schema(client, _fqn(database), table_row["schema_name"])
    columns = [_to_column(row) for row in curated_columns]
    _ensure_tags_and_terms(client, curated_columns)
    request = CreateTableRequest(
        name=table_row["table_name"],
        displayName=table_row.get("display_name") or None,
        tableType=TableType.Regular,
        databaseSchema=_fqn(schema),
        columns=_columns_for_put(columns),
    )
    return _PreparedTable(
        table_id=table_id,
        expected_fqn=f"{_fqn(schema)}.{table_row['table_name']}",
        curated_path=curated_path,
        curated_columns=curated_columns,
        columns=columns,
        request=request,
        display_name=table_row.get("display_name", ""),
    )


def _finish_table_publish(client: OpenMetadata, prepared: _PreparedTable, table: Table) -> dict:
    _patch_table_fields(
        client,
        table,
        prepared.columns,
        prepared.curated_columns,
        prepared.curated_path,
        prepared.display_name,
    )
    logger.info(
        f"Published {prepared.table_id} -> {_fqn(table)} "
        f"({len(prepared.curated_columns)} column(s)) from {prepared.curated_path}"
    )
    return {
        "table_id": prepared.table_id,
        "fully_qualified_name": _fqn(table),
        "curated_path": prepared.curated_path,
        "column_count": len(prepared.curated_columns),
    }


def _field_value(value, name: str):
    return value.get(name) if isinstance(value, dict) else getattr(value, name, None)


def _reference_text(value) -> str:
    if isinstance(value, dict):
        for key in ("fullyQualifiedName", "fqn", "root", "name"):
            if key in value:
                return _reference_text(value[key])
    return str(_unwrap(value) or "")


def _bulk_response_fqn(response) -> str | None:
    """OpenMetadata 2.0.2's `/tables/bulk` sends two different shapes for
    `request`, confirmed against a live local instance (2026-11-26): a
    successful row's `request` is the persisted table's own fully qualified
    name as a plain string (not JSON, and not an echo of the submitted
    request); a failed row's `request` is the *submitted* CreateTableRequest
    as a plain dict (bare `name` + `databaseSchema` fields, not the JSON
    string the old code expected), so it has to be rebuilt into an fqn."""

    request = _field_value(response, "request")
    if request is None:
        return None
    if isinstance(request, str):
        return request.casefold()
    name = _reference_text(_field_value(request, "name"))
    schema = _reference_text(_field_value(request, "databaseSchema"))
    return f"{schema}.{name}".casefold() if schema and name else None


def _bulk_request_size(prepared: list[_PreparedTable]) -> int:
    payload = [
        row.request.model_dump(mode="json", by_alias=True, exclude_none=True)
        for row in prepared
    ]
    return len(json.dumps(payload).encode("utf-8"))


def _drop_table_display_name(prepared: _PreparedTable) -> None:
    if not prepared.display_name:
        return
    logger.warning(_display_name_denied("table", prepared.expected_fqn, prepared.display_name))
    prepared.request = prepared.request.model_copy(update={"displayName": None})
    prepared.display_name = ""


def _publish_bulk_batch(
    client: OpenMetadata,
    batch: list[_PreparedTable],
    max_workers: int,
) -> dict[str, dict]:
    results: dict[str, dict] = {}
    by_fqn = {row.expected_fqn.casefold(): row for row in batch}
    request_bytes = _bulk_request_size(batch)
    started = time.perf_counter()
    try:
        response = client.bulk_create_or_update_tables(
            BulkCreateTable(tables=[row.request for row in batch])
        )
    except Exception as exc:
        if _is_denied(exc) and any(row.display_name for row in batch):
            for row in batch:
                _drop_table_display_name(row)
            return _publish_bulk_batch(client, batch, max_workers)
        error = f"{type(exc).__name__}: {exc}"
        logger.error(f"OpenMetadata bulk publish failed for {len(batch)} table(s): {error}")
        return {row.table_id: {"status": "failed", "error": error} for row in batch}
    logger.info(
        f"Stage timing: stage=openmetadata_bulk_upsert tables={len(batch)} "
        f"request_bytes={request_bytes} elapsed_ms={(time.perf_counter() - started) * 1000:.1f}"
    )

    entries = [
        (row, False)
        for row in (_field_value(response, "successRequest") or [])
    ] + [
        (row, True)
        for row in (_field_value(response, "failedRequest") or [])
    ]
    for entry, failed in entries:
        key = _bulk_response_fqn(entry)
        prepared = by_fqn.get(key or "")
        if prepared is None:
            logger.error("OpenMetadata bulk response contained an uncorrelated table result")
            continue
        status = _field_value(entry, "status")
        message = _field_value(entry, "message")
        try:
            status_code = int(status) if status is not None else None
        except (TypeError, ValueError):
            status_code = None
        if failed or (status_code is not None and status_code >= 400):
            results[prepared.table_id] = {
                "status": "failed",
                "error": message or f"OpenMetadata returned status {status_code or 'failure'}",
            }
        else:
            results[prepared.table_id] = {"status": "upserted"}

    for row in batch:
        results.setdefault(
            row.table_id,
            {"status": "failed", "error": "OpenMetadata bulk response omitted this table's result"},
        )
    retry_without_display_name = []
    for row in batch:
        result = results[row.table_id]
        if result["status"] == "failed" and row.display_name and _is_denied(Exception(result["error"])):
            _drop_table_display_name(row)
            retry_without_display_name.append(row)
    successful = [row for row in batch if results[row.table_id]["status"] == "upserted"]

    def finish(row: _PreparedTable) -> tuple[str, dict]:
        try:
            table = _get_by_name(client, Table, row.expected_fqn, fields=["columns"])
            if table is None:
                raise ValueError(f"OpenMetadata did not return the table after bulk upsert: {row.expected_fqn}")
            return row.table_id, {
                "status": "published",
                **_finish_table_publish(client, row, table),
            }
        except Exception as exc:  # noqa: BLE001 -- preserve per-table results
            return row.table_id, {"status": "failed", "error": f"{type(exc).__name__}: {exc}"}

    finalize_started = time.perf_counter()
    with ThreadPoolExecutor(max_workers=min(max_workers, len(successful) or 1)) as executor:
        results.update(executor.map(finish, successful))
    logger.info(
        f"Stage timing: stage=openmetadata_finalize tables={len(successful)} "
        f"elapsed_ms={(time.perf_counter() - finalize_started) * 1000:.1f}"
    )
    if retry_without_display_name:
        results.update(_publish_bulk_batch(client, retry_without_display_name, max_workers))
    return results


def publish_tables(
    client: OpenMetadata,
    storage: ObjectStorage,
    tables: Iterable[tuple[str, bool]],
    max_workers: int = 4,
    max_batch_tables: int = 25,
    max_batch_bytes: int = 4 * 1024 * 1024,
) -> dict[str, dict]:
    """Synchronously publish bounded table batches with independent results.

    Each input is `(table_id, allow_category_below_columns)`. Successful bulk
    upserts are read back so the existing exact extension, tag, and
    description patches are preserved.
    """

    if max_workers < 1:
        raise ValueError("max_workers must be a positive integer")
    if max_batch_tables < 1:
        raise ValueError("max_batch_tables must be a positive integer")
    if max_batch_bytes < 1:
        raise ValueError("max_batch_bytes must be a positive integer")

    results: dict[str, dict] = {}
    iterator = iter(tables)
    total_started = time.perf_counter()
    with ThreadPoolExecutor(max_workers=min(max_workers, max_batch_tables)) as executor:
        while True:
            jobs = []
            for _ in range(max_batch_tables):
                try:
                    jobs.append(next(iterator))
                except StopIteration:
                    break
            if not jobs:
                break

            prepare_started = time.perf_counter()

            def prepare(job: tuple[str, bool]) -> tuple[str, _PreparedTable | None, str | None]:
                table_id, allow_category = job
                try:
                    return table_id, _prepare_table(
                        client,
                        storage,
                        table_id,
                        allow_category_below_columns=allow_category,
                    ), None
                except Exception as exc:  # noqa: BLE001 -- keep independent tables moving
                    return table_id, None, f"{type(exc).__name__}: {exc}"

            prepared_results = list(executor.map(prepare, jobs))
            logger.info(
                f"Stage timing: stage=openmetadata_prepare tables={len(jobs)} "
                f"elapsed_ms={(time.perf_counter() - prepare_started) * 1000:.1f}"
            )

            batches: list[list[_PreparedTable]] = []
            current: list[_PreparedTable] = []
            for table_id, prepared, error in prepared_results:
                if error is not None:
                    results[table_id] = {"status": "failed", "error": error}
                    continue
                if prepared is None:
                    results[table_id] = {"status": "failed", "error": "Table preparation returned no request"}
                    continue
                if _bulk_request_size([prepared]) > max_batch_bytes:
                    results[table_id] = {
                        "status": "failed",
                        "error": f"Table request exceeds the configured bulk limit of {max_batch_bytes} bytes",
                    }
                    continue
                candidate = [*current, prepared]
                if current and _bulk_request_size(candidate) > max_batch_bytes:
                    batches.append(current)
                    current = [prepared]
                else:
                    current = candidate
            if current:
                batches.append(current)

            for batch in batches:
                results.update(_publish_bulk_batch(client, batch, max_workers))

    logger.info(
        f"Stage timing: stage=openmetadata_publish tables={len(results)} "
        f"elapsed_ms={(time.perf_counter() - total_started) * 1000:.1f}"
    )
    return results


def publish_table(
    client: OpenMetadata,
    storage: ObjectStorage,
    table_id: str,
    service_name: str | None = None,
    allow_category_below_columns: bool = False,
) -> dict:
    """Publish one table's latest curated schema snapshot into OpenMetadata
    as a Table entity (Service -> Database -> Schema -> Table -> Columns).

    This is the one function every publish path (CLI below, or a future
    batch loop over all registered tables) should call, so the create-or-
    update logic for the whole entity chain lives in exactly one place.
    `table_id` is the same hierarchical id used throughout this pipeline
    ("pwd.vishwakarma.<table>"); service defaults to the department so each
    department gets its own OpenMetadata database service.

    Refuses to publish a dataset whose `category` is below its most
    sensitive column's `classification` (see _check_category_covers_columns)
    unless `allow_category_below_columns=True`.

"""

    started = time.perf_counter()
    try:
        prepared = _prepare_table(
            client,
            storage,
            table_id,
            service_name,
            allow_category_below_columns,
        )
        try:
            table = _create_or_update(client, prepared.request)
        except Exception as exc:  # noqa: BLE001
            if not prepared.display_name or not _is_denied(exc):
                raise
            _drop_table_display_name(prepared)
            table = _create_or_update(client, prepared.request)
        return _finish_table_publish(client, prepared, table)
    finally:
        logger.info(
            f"Stage timing: stage=openmetadata_publish table_id={table_id} "
            f"elapsed_ms={(time.perf_counter() - started) * 1000:.1f}"
        )


# A recreated table is a new entity: everything that lived on the old one and
# is not rebuilt by publish_table() is copied back from this captured JSON.
_RECREATE_BACKUP_PREFIX = "_lookups/om_recreate_backups"
_RESTORED_TABLE_FIELDS = (
    "description",
    "owners",
    "tags",
    "tableType",
    "retentionPeriod",
    "sourceUrl",
)


def _stale_display_columns(table: Table, curated: list[dict]) -> list[str]:
    """Column names whose stored `dataTypeDisplay` does not match curate's
    readable label. Columns OpenMetadata has never seen are skipped: the next
    publish adds them, and a new column keeps its display."""

    stored = {}
    for column in table.columns or []:
        if column is not None:
            stored[str(_unwrap(column.name))] = str(_unwrap(column.dataTypeDisplay) or "")
    stale = []
    for row in curated:
        expected = _display_label(row)
        name = str(_unwrap(row.get("name")))
        if not expected or name not in stored:
            continue
        # OpenMetadata lower-cases dataTypeDisplay on write.
        if stored[name].strip().lower() != expected.strip().lower():
            stale.append(name)
    return stale


def _restore_table_fields(client: OpenMetadata, fqn: str, before: dict) -> list[str]:
    """Copy the old table's user-owned fields onto the recreated entity."""

    after = _get_or_none(client, Table, fqn)
    if after is None:
        return []
    after_json = after.model_dump(mode="json")
    fields = {
        field: before[field]
        for field in _RESTORED_TABLE_FIELDS
        if before.get(field) and before.get(field) != after_json.get(field)
    }
    if fields:
        _replace_entity_fields(client, "/tables", _unwrap(after.id), fields, op="add")
    return sorted(fields)


def publish_table_fixing_display(
    client: OpenMetadata,
    storage: ObjectStorage,
    table_id: str,
    *,
    allow_category_below_columns: bool = False,
    dry_run: bool = False,
) -> dict:
    """Publish one table, recreating it only when OpenMetadata kept a stale
    readable type.

    OpenMetadata 2.0.2's table updater ignores `dataTypeDisplay` for an
    existing column whose `dataType` did not change, so a readable label added
    later (curate/backfill) never reaches the UI. A column only keeps a new
    display when it is created, so the fix is to hard-delete the table and
    publish it again. Before deleting, the whole entity is written to
    `_lookups/om_recreate_backups/<table_id>/<timestamp>.json`; user-owned
    fields (description, owners, table tags, table type, retention, source
    URL) are copied back afterwards. The registry and the curated snapshots
    are never touched.

    Returns `status` = created | published | would recreate | recreated.
    """

    department_id, dataset_slug, table_slug = table_id.split(".")
    table_row = lookups.get_table(storage, table_id)
    if table_row is None:
        raise ValueError(f"Unknown table_id '{table_id}' -- not found in {lookups.TABLES_PATH}")
    if table_row.get("deleted"):
        raise ValueError(
            f"{table_id} was soft-deleted on {table_row['deleted']} -- re-ingest it before recreating."
        )

    fqn = f"{department_id}.{dataset_slug}.{table_row['schema_name']}.{table_row['table_name']}"
    curated = storage.read_csv(
        lookups.latest_curated_snapshot_path(storage, department_id, dataset_slug, table_slug)
    )

    existing = _get_or_none(client, Table, fqn)
    if existing is None:
        published = publish_table(
            client, storage, table_id, allow_category_below_columns=allow_category_below_columns
        )
        return {**published, "status": "created", "columns": []}

    stale = _stale_display_columns(existing, curated)
    if not stale:
        published = publish_table(
            client, storage, table_id, allow_category_below_columns=allow_category_below_columns
        )
        return {**published, "status": "published", "columns": []}

    if dry_run:
        return {
            "table_id": table_id,
            "fully_qualified_name": fqn,
            "status": "would recreate",
            "columns": stale,
        }

    from src.schema_registry.pipeline import _timestamp

    ts = _timestamp()
    backup_path = f"{_RECREATE_BACKUP_PREFIX}/{table_id}/{ts}.json"
    storage.write_bytes(
        backup_path,
        json.dumps(
            {
                "table_id": table_id,
                "fully_qualified_name": fqn,
                "captured_at": ts,
                "entity": existing.model_dump(mode="json"),
            },
            indent=2,
            default=str,
        ).encode("utf-8"),
    )

    client.delete(entity=Table, entity_id=str(_unwrap(existing.id)), recursive=True, hard_delete=True)
    logger.warning(
        f"Hard-deleted {fqn} to refresh dataTypeDisplay ({len(stale)} column(s)); backup -> {backup_path}"
    )

    try:
        published = publish_table(
            client, storage, table_id, allow_category_below_columns=allow_category_below_columns
        )
    except Exception as exc:  # noqa: BLE001 -- the backup is the recovery path
        raise RuntimeError(
            f"{table_id}: recreated in OpenMetadata but the republish failed; "
            f"backup at {backup_path}: {exc}"
        ) from exc

    restored = _restore_table_fields(client, fqn, existing.model_dump(mode="json"))
    after = _get_or_none(client, Table, fqn)
    remaining = _stale_display_columns(after, curated) if after is not None else stale
    if remaining:
        raise RuntimeError(
            f"{table_id}: readable type still stale after recreate for {remaining}; "
            f"backup at {backup_path}"
        )

    logger.info(f"Recreated {fqn} with readable column types; restored fields: {restored or 'none'}")
    return {
        **published,
        "status": "recreated",
        "columns": stale,
        "restored_fields": restored,
        "backup_path": backup_path,
    }


def delete_table(client: OpenMetadata, storage: ObjectStorage, table_id: str) -> dict:
    """Soft-delete a table in OpenMetadata and mark it deleted in the
    registry -- the command that fixes "renaming a table leaves the old one
    orphaned in OpenMetadata".

    OpenMetadata goes first: if that call fails, nothing in the registry
    changed and the whole thing can simply be retried. The registry mark is
    the *consequence* of the entity being gone, never the other way round."""

    department_id, dataset_slug, table_slug = table_id.split(".")
    table_row = lookups.get_table(storage, table_id)
    if table_row is None:
        raise ValueError(f"Unknown table_id '{table_id}' -- not found in {lookups.TABLES_PATH}")

    fqn = f"{department_id}.{dataset_slug}.{table_row['schema_name']}.{table_row['table_name']}"
    existing = _get_or_none(client, Table, fqn)
    deleted_in_om = False
    if existing is not None:
        client.delete(entity=Table, entity_id=str(_unwrap(existing.id)), recursive=False)
        deleted_in_om = True
        logger.info(f"Soft-deleted {fqn} in OpenMetadata")
    else:
        logger.info(f"{fqn} is not in OpenMetadata (already gone?) -- marking the registry only")

    registry_row = lookups.soft_delete_table(storage, table_id)
    return {
        "table_id": table_id,
        "fully_qualified_name": fqn,
        "openmetadata": "deleted" if deleted_in_om else "not-found",
        "registry": f"soft-deleted {registry_row['deleted']}",
    }


def _main(argv: list[str]) -> int:
    """Command line entry point (settings come from .env / the shell)."""

    from src.utils.cli import confirm_changes

    load_env()
    confirm_changes(f"publish table {os.environ.get('TABLE_ID')} to OpenMetadata")
    _storage = storage_from_env()
    _client = get_client(
        host_port=os.environ.get("OPENMETADATA_HOST_PORT", "http://localhost:8585/api"),
        jwt_token=os.environ["OPENMETADATA_JWT_TOKEN"],
    )
    publish_table(_client, _storage, os.environ["TABLE_ID"])
    return 0


if __name__ == "__main__":
    import sys

    from src.utils.cli import run_cli

    sys.exit(run_cli("publish", _main, sys.argv[1:]))
