from src.openmetadata import visibility as vis


def test_dataset_tables_display_name_falls_back_to_name():
    """Card tables carry displayName when set, else the raw table name."""
    tables = [
        {"id": "1", "name": "AppMst", "displayName": "Application Master",
         "fullyQualifiedName": "pwd.chanakya.dbo.AppMst"},
        {"id": "2", "name": "SiteMSt", "fullyQualifiedName": "pwd.chanakya.dbo.SiteMSt"},
        {"id": "3", "name": "BillSummary", "displayName": "  ",
         "fullyQualifiedName": "pwd.chanakya.dbo.BillSummary"},
    ]
    vmap = {t["fullyQualifiedName"]: {"visibility": "public"} for t in tables}
    cards = vis.visible_catalog(tables, [], vmap, {"role": "admin"})

    names = {t["name"]: t["displayName"] for t in cards[0]["tables"]}
    assert names == {
        "AppMst": "Application Master",
        "SiteMSt": "SiteMSt",
        "BillSummary": "BillSummary",
    }
