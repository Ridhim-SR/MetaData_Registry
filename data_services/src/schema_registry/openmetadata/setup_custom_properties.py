"""One-time setup: register the OpenMetadata Custom Properties that
`openmetadata/publish.py`'s `_ensure_database()` pushes values into for the
dataset-level fields (`api_available`/`owner`/`steward`/`frequency`/`timeline`/`dataset_type`/`schema_source`/`frontend_display_name`) that
have no built-in Database field, the Table's `extraMetadata`, and each
column's `classification` (its MDSF level). Entity *type* changes like this aren't
something the regular create-or-update entity APIs can make, so this is a
separate, run-once-per-OpenMetadata-instance step -- re-running it is safe
(skips properties that already exist).

    OPENMETADATA_JWT_TOKEN=<token> python3 -m src.schema_registry.openmetadata.setup_custom_properties
"""

import os

import requests
from src.utils.config import load_env

from src.schema_registry.openmetadata.publish import (
    _CUSTOM_PROPERTY_NAMES,
    COLUMN_CLASSIFICATION_PROPERTY,
    EXTRA_METADATA_PROPERTY,
)
from src.utils.logger import get_logger

logger = get_logger(__name__)

_TIMEOUT = 15  # seconds -- an unreachable server fails fast instead of hanging

_DESCRIPTIONS = {
    "apiAvailable": "Whether this dataset is exposed via an API (Y/N).",
    "datasetOwner": "Who owns/is accountable for this dataset (free text).",
    "datasetSteward": "Who looks after the quality and upkeep of this dataset day to day (free text).",
    "frequency": "How often this dataset is refreshed/submitted.",
    "timeline": "The period/date range this dataset covers.",
    "datasetType": "Who the dataset is about: 'Citizen Centric' or 'Administrative'.",
    "schemaSource": "Where the schema came from: 'Department Provided' or 'Public Extraction'.",
    "frontendDisplayName": "The dataset's name as the website shows it (catalog.yaml `frontend_display_name`).",
    "extraMetadata": "JSON with the column details not shown elsewhere (nullable, default, scale, ...), kept for later use.",
    "classification": (
        "MDSF per-field classification level (Public, Internal, Confidential, Restricted, "
        "PII, Financial, Health). Set by the schema-registry pipeline."
    ),
}

# Every call here is a raw requests call, so the timeout is ours to set --
# without one, an unreachable/hung OpenMetadata server hangs this one-shot
# setup command forever instead of failing with a clear error.
_TIMEOUT = (10, 60)


def setup(host_port: str, jwt_token: str) -> None:
    auth = {"Authorization": f"Bearer {jwt_token}"}

    def get(path: str) -> dict:
        response = requests.get(f"{host_port}{path}", headers=auth, timeout=_TIMEOUT)
        response.raise_for_status()  # e.g. 401 -> a clear "token not valid" message, not a KeyError
        return response.json()

    string_type_id = next(t["id"] for t in get("/v1/metadata/types?category=field&limit=50")["data"] if t["name"] == "string")

    for entity, names in (
        ("database", _CUSTOM_PROPERTY_NAMES.values()),
        ("table", [EXTRA_METADATA_PROPERTY]),
        ("tableColumn", [COLUMN_CLASSIFICATION_PROPERTY]),
    ):
        type_id = get(f"/v1/metadata/types/name/{entity}")["id"]
        existing = {p["name"] for p in get(f"/v1/metadata/types/{type_id}?fields=customProperties").get("customProperties", [])}
        for property_name in names:
            if property_name in existing:
                logger.info(f"'{property_name}' already exists on {entity} -- skipping.")
                continue
            patch = [
                {
                    "op": "add",
                    "path": "/customProperties/-",
                    "value": {
                        "name": property_name,
                        "description": _DESCRIPTIONS[property_name],
                        "propertyType": {"id": string_type_id, "type": "type", "name": "string"},
                    },
                }
            ]
            resp = requests.patch(
                f"{host_port}/v1/metadata/types/{type_id}",
                headers={**auth, "Content-Type": "application/json-patch+json"},
                json=patch,
                timeout=_TIMEOUT,
            )
            if resp.status_code == 403:
                # sync runs this on every connect: a bot without the right to
                # edit entity types must not stop every department's sync.
                # Values still publish (OpenMetadata stores a column's extension
                # either way); an admin adds the property once.
                logger.error(
                    f"Not allowed to add '{property_name}' to the {entity} entity type "
                    f"({resp.status_code} {resp.text}). Publishing continues. Ask an OpenMetadata "
                    f"admin to run `python -m src.schema_registry.openmetadata.setup_custom_properties` "
                    f"once with an admin token."
                )
                continue
            if not resp.ok:
                logger.error(f"Failed to add '{property_name}': {resp.status_code} {resp.text}")
            resp.raise_for_status()
            logger.info(f"Added '{property_name}' to the {entity} entity type.")


def _main(argv: list[str]) -> int:
    """Command line entry point (settings come from .env / the shell)."""

    from src.utils.cli import confirm_changes

    load_env()
    confirm_changes("create OpenMetadata custom properties and tags")
    setup(
        host_port=os.environ.get("OPENMETADATA_HOST_PORT", "http://localhost:8585/api"),
        jwt_token=os.environ["OPENMETADATA_JWT_TOKEN"],
    )
    return 0


if __name__ == "__main__":
    import sys

    from src.utils.cli import run_cli

    sys.exit(run_cli("setup_custom_properties", _main, sys.argv[1:]))
