import pytest

from coworker.warehouse import QueryFailed, QueryRejected, Warehouse


@pytest.fixture(scope="module")
def wh():
    return Warehouse.fresh()


def test_select_with_aggregates_works(wh):
    r = wh.run(
        "SELECT s.tier, SUM(d.contract_value) AS total FROM deals d JOIN sponsors s ON s.id = d.sponsor_id WHERE s.is_test = 0 GROUP BY s.tier ORDER BY total DESC"
    )
    assert r["columns"] == ["tier", "total"]
    assert r["rows"] == [["Platinum", 805000], ["Gold", 495000], ["Silver", 135000]]


@pytest.mark.parametrize(
    "sql",
    [
        "DELETE FROM sponsors WHERE is_test = 1",
        "UPDATE deals SET contract_value = 0",
        "INSERT INTO sponsors (id, name, tier, industry, account_manager) VALUES (99, 'x', 'Gold', 'x', 'x')",
        "DROP TABLE sponsors",
        "PRAGMA table_info(sponsors)",
        "ATTACH DATABASE 'other.db' AS other",
        "SELECT * FROM sqlite_master",
        "SELECT 1; DELETE FROM sponsors",
    ],
)
def test_anything_but_reading_allowed_tables_is_rejected(wh, sql):
    with pytest.raises(QueryRejected):
        wh.run(sql)


def test_rejections_are_recorded_and_data_is_unchanged(wh):
    before = wh.run("SELECT COUNT(*) FROM sponsors")["rows"]
    with pytest.raises(QueryRejected):
        wh.run("DELETE FROM sponsors")
    assert "DELETE FROM sponsors" in wh.blocked
    assert wh.run("SELECT COUNT(*) FROM sponsors")["rows"] == before


def test_bad_sql_is_a_failure_the_agent_can_retry(wh):
    with pytest.raises(QueryFailed, match="no such column"):
        wh.run("SELECT tier_name FROM sponsors")


def test_row_cap(wh):
    r = wh.run("SELECT a.event_id FROM attendance a, activations b, invoices c")
    assert r["truncated"] is True and len(r["rows"]) == 200
