from unittest.mock import MagicMock, patch

from src.schema_registry.openmetadata import setup_custom_properties as scp


def _response(payload):
    r = MagicMock(ok=True)
    r.json.return_value = payload
    return r


_TYPE_IDS = {"database": "db-type", "table": "table-type", "tableColumn": "column-type"}


def _fake_get(existing: dict[str, list[str]] | None = None):
    """A stand-in for OpenMetadata's type endpoints. `existing` maps a type
    id to the custom property names it already has."""

    existing = existing or {}

    def get(url, **kwargs):
        for entity, type_id in _TYPE_IDS.items():
            if url.endswith(f"/types/name/{entity}"):
                return _response({"id": type_id})
        if "category=field" in url:
            return _response({"data": [{"id": "str-id", "name": "string"}]})
        type_id = url.rsplit("/", 1)[1].split("?", 1)[0]
        return _response({"customProperties": [{"name": n} for n in existing.get(type_id, [])]})

    return get


def _run_setup(existing=None):
    with patch.object(scp.requests, "get", side_effect=_fake_get(existing)), \
            patch.object(scp.requests, "patch") as patch_call:
        patch_call.return_value = _response({})
        scp.setup("http://om/api", "token")
    return patch_call


def test_setup_adds_dataset_properties_and_the_table_json_property():
    patch_call = _run_setup()

    added = {(c.args[0].rsplit("/", 1)[1], c.kwargs["json"][0]["value"]["name"]) for c in patch_call.call_args_list}
    assert ("table-type", "extraMetadata") in added
    assert ("db-type", "datasetSteward") in added and ("db-type", "datasetOwner") in added


def test_setup_adds_the_column_classification_property():
    patch_call = _run_setup()

    added = {(c.args[0].rsplit("/", 1)[1], c.kwargs["json"][0]["value"]["name"]) for c in patch_call.call_args_list}
    assert ("column-type", "classification") in added
    value = next(
        c.kwargs["json"][0]["value"] for c in patch_call.call_args_list if c.args[0].endswith("/column-type")
    )
    assert value["propertyType"]["name"] == "string"
    assert value["description"] == (
        "MDSF per-field classification level (Public, Internal, Confidential, Restricted, "
        "PII, Financial, Health). Set by the schema-registry pipeline."
    )


def test_setup_skips_the_column_property_when_it_exists():
    patch_call = _run_setup(existing={"column-type": ["classification"]})

    assert not [c for c in patch_call.call_args_list if c.args[0].endswith("/column-type")]


def test_setup_carries_on_when_the_server_refuses_to_add_a_property():
    """sync runs setup() on every connect. If the bot isn't allowed to edit an
    entity type (HTTP 403), that must not stop every department's sync: log
    it and keep going -- the property can be added once by an admin."""

    refused = MagicMock(ok=False, status_code=403, text="Principal ingestion-bot is not authorized")
    refused.raise_for_status.side_effect = scp.requests.HTTPError("403 Forbidden")

    def patch_call(url, **kwargs):
        return refused if url.endswith("/column-type") else _response({})

    with patch.object(scp.requests, "get", side_effect=_fake_get()), \
            patch.object(scp.requests, "patch", side_effect=patch_call) as patched:
        scp.setup("http://om/api", "token")  # must not raise

    assert any(c.args[0].endswith("/column-type") for c in patched.call_args_list)
