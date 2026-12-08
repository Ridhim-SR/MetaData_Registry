import csv
import collections
from pathlib import Path

import pytest

from src.schema_registry.curate import CLASSIFICATION_LEVELS, KNOWN_TAGS


_DATA_SERVICES = Path(__file__).resolve().parents[1]
_EXPECTED = {
    "sitemst": (47, {"Identifier": 4, "PII": 2, "Date/Timestamp": 10, "Financial": 11, "Geospatial": 1}),
    "organisationdtls": (19, {"Identifier": 1, "PII": 10, "Geospatial": 1}),
    "appmst": (34, {"Identifier": 3, "PII": 12, "Date/Timestamp": 5, "Status/Workflow": 2, "Financial": 2}),
    "billsummary": (25, {"Financial": 7}),
    "plannedworks": (
        35,
        {
            "Identifier": 4, "Financial": 6, "Date/Timestamp": 6,
            "Status/Workflow": 4, "PII": 1, "Geospatial": 1, "Quantity": 1,
        },
    ),
    "technicalbiddetails": (
        19,
        {"Identifier": 1, "PII": 3, "Financial": 2, "Date/Timestamp": 1, "Status/Workflow": 2},
    ),
}


def test_pwd_metadata_sidecars_use_approved_tags_and_cover_all_fields():
    sidecars = {
        dataset: _DATA_SERVICES / "configs" / "field_dictionaries" / f"{dataset}_metadata.csv"
        for dataset in _EXPECTED
    }
    missing = [path for path in sidecars.values() if not path.is_file()]
    if len(missing) == len(sidecars):
        pytest.skip("PWD metadata sidecar CSVs are gitignored and not present")
    assert not missing, f"Missing PWD metadata sidecars: {', '.join(path.name for path in missing)}"

    total_fields = 0
    total_tags = collections.Counter()
    for dataset, (field_count, expected_tags) in _EXPECTED.items():
        path = sidecars[dataset]
        with path.open(encoding="utf-8", newline="") as stream:
            rows = list(csv.DictReader(stream))

        assert len(rows) == field_count
        tags = collections.Counter(row["tag"] for row in rows if row["tag"])
        assert dict(tags) == expected_tags
        for row in rows:
            assert row["business_description"].strip(), (dataset, row["name"])
            assert not row["tag"] or row["tag"] in KNOWN_TAGS, (dataset, row["name"])
            assert not row["classification"] or row["classification"] in CLASSIFICATION_LEVELS, (
                dataset, row["name"],
            )
        total_fields += len(rows)
        total_tags.update(tags)

    assert total_fields == 179
    assert total_tags["PII"] == 28
