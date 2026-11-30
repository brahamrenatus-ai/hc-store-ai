"""Test acceptance agregator dataset bentuk transaksi (kontrak data §2.1, AE-FR-034, MDL-01).

Fixture `tests/fixtures/transactions/` (sintetis, 1-10 Sep 2026):
- P-A mulai dijual 1 Agu (sebelum awal data, dipotong ke 1 Sep + peringatan)
- P-B mulai dijual 4 Sep; satu penjualannya tercatat 23:30 WIB 3 Sep = 00:30 WITA 4 Sep
- P-C berhenti dijual 7 Sep; promonya 6-9 Sep terpotong di 7 Sep
- P-D mulai dijual 1 Okt (sesudah akhir data): ada di katalog, tanpa baris penjualan
- T04 voided dan T05 returned tidak dihitung
- stok habis: P-B 5-6 Sep (restok 7 Sep), P-A 9 Sep tanpa tanggal restok (sampai akhir data);
  restok `low_stock` diabaikan
"""

import csv
import hashlib
import shutil
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest

from ml.aggregate import (
    BUSINESS_TZ,
    DEFAULT_UNIT,
    PRODUCTS_COLUMNS,
    SALES_COLUMNS,
    SOURCE_FILES,
    AggregateResult,
    SourceDataError,
    aggregate_transactions,
    write_contract_csv,
)
from ml.dataset import Product, SalesRow, validate_dataset

ROOT = Path(__file__).resolve().parent.parent
FIXTURE = ROOT / "tests" / "fixtures" / "transactions"
DATA_V4 = ROOT / "data" / "v4"
TODAY = date(2026, 11, 20)


def d(day: int) -> date:
    return date(2026, 9, day)


# (product_id, hari Sep, units_sold, revenue, stockout, promo)
EXPECTED_SALES = [
    ("P-A", 1, 2, 200000, 0, 0),
    ("P-A", 2, 1, 90000, 0, 1),
    ("P-A", 3, 0, 0, 0, 1),
    ("P-A", 4, 1, 100000, 0, 0),
    ("P-A", 5, 0, 0, 0, 0),
    ("P-A", 6, 0, 0, 0, 0),
    ("P-A", 7, 0, 0, 0, 0),
    ("P-A", 8, 1, 100000, 0, 0),
    ("P-A", 9, 0, 0, 1, 0),
    ("P-A", 10, 0, 0, 1, 0),
    ("P-B", 4, 1, 200000, 0, 0),
    ("P-B", 5, 0, 0, 1, 0),
    ("P-B", 6, 0, 0, 1, 0),
    ("P-B", 7, 0, 0, 0, 0),
    ("P-B", 8, 0, 0, 0, 0),
    ("P-B", 9, 0, 0, 0, 1),
    ("P-B", 10, 1, 160000, 0, 1),
    ("P-C", 1, 1, 300000, 0, 0),
    ("P-C", 2, 0, 0, 0, 0),
    ("P-C", 3, 0, 0, 0, 0),
    ("P-C", 4, 0, 0, 0, 0),
    ("P-C", 5, 0, 0, 0, 0),
    ("P-C", 6, 0, 0, 0, 1),
    ("P-C", 7, 2, 510000, 0, 1),
]

EXPECTED_PRODUCTS = (
    Product("P-A", "Sandal Sintetis A", "Sandal", 100000, d(1), None, "pairs"),
    Product("P-B", "Sneakers Sintetis B", "Sneakers", 200000, d(4), None, "pairs"),
    Product("P-C", "Formal Sintetis C", "Formal", 300000, d(1), d(7), "pairs"),
    Product("P-D", "Slip-on Sintetis D", "Slip-on", 150000, date(2026, 10, 1), None, "pairs"),
)


@pytest.fixture(scope="module")
def result() -> AggregateResult:
    return aggregate_transactions(FIXTURE)


def _copy_fixture(tmp_path: Path) -> Path:
    target = tmp_path / "src"
    shutil.copytree(FIXTURE, target)
    return target


def _append_line(path: Path, line: str) -> None:
    with path.open("a", encoding="utf-8", newline="") as f:
        f.write(line + "\n")


def _replace(path: Path, old: str, new: str) -> None:
    text = path.read_text(encoding="utf-8")
    assert old in text
    path.write_text(text.replace(old, new), encoding="utf-8", newline="")


# --- konstanta -------------------------------------------------------------


def test_constants():
    assert BUSINESS_TZ == "Asia/Makassar"
    assert DEFAULT_UNIT == "pairs"
    assert SOURCE_FILES == (
        "products.csv",
        "transactions.csv",
        "transaction_details.csv",
        "promotions.csv",
        "restock_logs.csv",
    )
    assert SALES_COLUMNS == ("date", "product_id", "units_sold", "revenue", "stockout", "promo")
    assert PRODUCTS_COLUMNS == (
        "product_id",
        "name",
        "category",
        "price",
        "listed_from",
        "listed_until",
        "unit",
    )


# --- hasil agregasi fixture --------------------------------------------------


def test_sales_rows_exact(result):
    expected = tuple(
        SalesRow(date=d(day), product_id=pid, units_sold=u, revenue=r, stockout=s, promo=p)
        for pid, day, u, r, s, p in EXPECTED_SALES
    )
    assert result.sales == expected


def test_sales_sorted_by_product_then_date(result):
    keys = [(r.product_id, r.date) for r in result.sales]
    assert keys == sorted(keys)
    assert all(r.unit_price is None for r in result.sales)


def test_one_row_per_product_day_from_listing_including_zero_days(result):
    counts: dict[str, int] = {}
    for r in result.sales:
        counts[r.product_id] = counts.get(r.product_id, 0) + 1
    assert counts == {"P-A": 10, "P-B": 7, "P-C": 7}
    assert sum(1 for r in result.sales if r.units_sold == 0) == 16


def test_product_listed_after_data_end_has_no_rows_but_stays_in_catalog(result):
    assert "P-D" not in {r.product_id for r in result.sales}
    assert "P-D" in {p.product_id for p in result.products}


def test_only_completed_transactions_counted(result):
    assert result.counted_transactions == 6
    assert result.excluded_transactions == {"returned": 1, "voided": 1}
    assert sum(r.units_sold for r in result.sales) == 10
    assert sum(r.revenue for r in result.sales) == 1660000


def test_business_date_uses_store_timezone(result):
    by_key = {(r.product_id, r.date): r for r in result.sales}
    assert by_key[("P-B", d(4))].units_sold == 1
    assert by_key[("P-A", d(4))].units_sold == 1
    assert by_key[("P-A", d(3))].units_sold == 0


def test_promo_from_schedule_includes_days_without_sales(result):
    promo = {(r.product_id, r.date.day) for r in result.sales if r.promo == 1}
    assert promo == {("P-A", 2), ("P-A", 3), ("P-B", 9), ("P-B", 10), ("P-C", 6), ("P-C", 7)}


def test_stockout_window_excludes_restock_day_and_ignores_low_stock(result):
    stockout = {(r.product_id, r.date.day) for r in result.sales if r.stockout == 1}
    assert stockout == {("P-B", 5), ("P-B", 6), ("P-A", 9), ("P-A", 10)}


def test_products_mapped_to_contract(result):
    assert result.products == EXPECTED_PRODUCTS


def test_metadata(result):
    assert result.date_min == d(1)
    assert result.date_max == d(10)
    assert result.warnings == (
        "P-A: listed_from 2026-08-01 sebelum awal data 2026-09-01, dipakai 2026-09-01",
    )
    assert list(result.source_sha256) == list(SOURCE_FILES)
    for name in SOURCE_FILES:
        assert (
            result.source_sha256[name] == hashlib.sha256((FIXTURE / name).read_bytes()).hexdigest()
        )


def test_accepts_str_path():
    assert aggregate_transactions(str(FIXTURE)).sales == aggregate_transactions(FIXTURE).sales


# --- penulisan CSV dan pemeriksaan D1-D7 ----------------------------------------


def test_write_contract_csv_and_validate(result, tmp_path):
    out = tmp_path / "derived" / "fixture"
    sales_path, products_path = write_contract_csv(result, out)
    assert sales_path == out / "sales_daily.csv"
    assert products_path == out / "products.csv"

    sales_lines = sales_path.read_bytes().decode("utf-8").split("\n")
    assert sales_lines[0] == "date,product_id,units_sold,revenue,stockout,promo"
    assert sales_lines[1] == "2026-09-01,P-A,2,200000,0,0"
    assert sales_lines[-1] == ""
    assert len(sales_lines) == 1 + 24 + 1
    assert b"\r" not in sales_path.read_bytes()
    assert not sales_path.read_bytes().startswith(b"\xef\xbb\xbf")

    with products_path.open(encoding="utf-8", newline="") as f:
        rows = list(csv.reader(f))
    assert rows[0] == list(PRODUCTS_COLUMNS)
    assert rows[1] == ["P-A", "Sandal Sintetis A", "Sandal", "100000", "2026-09-01", "", "pairs"]
    assert rows[3] == [
        "P-C",
        "Formal Sintetis C",
        "Formal",
        "300000",
        "2026-09-01",
        "2026-09-07",
        "pairs",
    ]
    assert len(rows) == 5

    report = validate_dataset(sales_path, products_path, today=TODAY, min_days=10)
    assert report.ok, report
    assert report.sales_rows == 24
    assert report.product_count == 4


# --- data sumber yang tidak bisa diagregasi ------------------------------------------


def test_missing_source_file(tmp_path):
    src = _copy_fixture(tmp_path)
    (src / "promotions.csv").unlink()
    with pytest.raises(SourceDataError) as exc:
        aggregate_transactions(src)
    assert "promotions.csv: berkas tidak ada" in exc.value.problems


def test_missing_required_column(tmp_path):
    src = _copy_fixture(tmp_path)
    _replace(src / "restock_logs.csv", ",reason,status", ",alasan,status")
    with pytest.raises(SourceDataError) as exc:
        aggregate_transactions(src)
    assert "restock_logs.csv: kolom wajib hilang: reason" in exc.value.problems


def test_unknown_status(tmp_path):
    src = _copy_fixture(tmp_path)
    _append_line(
        src / "transactions.csv", "T09,2026-09-09 10:00:00,100000,Tunai,pending,Asia/Makassar"
    )
    with pytest.raises(SourceDataError) as exc:
        aggregate_transactions(src)
    assert "transactions.csv baris 10" in exc.value.problems


def test_detail_with_unknown_transaction(tmp_path):
    src = _copy_fixture(tmp_path)
    _append_line(src / "transaction_details.csv", "D11,T99,P-A,1,100000,0,,0,100000")
    with pytest.raises(SourceDataError) as exc:
        aggregate_transactions(src)
    assert "transaction_details.csv baris 12" in exc.value.problems


def test_sale_before_listed_from(tmp_path):
    src = _copy_fixture(tmp_path)
    _append_line(src / "transaction_details.csv", "D11,T02,P-B,1,200000,0,,0,200000")
    with pytest.raises(SourceDataError) as exc:
        aggregate_transactions(src)
    assert exc.value.problems == (
        "transaction_details.csv baris 12: terjual di luar masa jual P-B",
    )


def test_sale_after_listed_until(tmp_path):
    src = _copy_fixture(tmp_path)
    _append_line(src / "transaction_details.csv", "D11,T08,P-C,1,300000,0,,0,300000")
    with pytest.raises(SourceDataError) as exc:
        aggregate_transactions(src)
    assert exc.value.problems == (
        "transaction_details.csv baris 12: terjual di luar masa jual P-C",
    )


def test_sale_of_voided_transaction_outside_listing_is_ignored(tmp_path):
    src = _copy_fixture(tmp_path)
    _append_line(src / "transaction_details.csv", "D11,T04,P-D,1,150000,0,,0,150000")
    assert aggregate_transactions(src).sales == aggregate_transactions(FIXTURE).sales


def test_all_problems_collected(tmp_path):
    src = _copy_fixture(tmp_path)
    _append_line(src / "transaction_details.csv", "D11,T99,P-A,1,100000,0,,0,100000")
    _append_line(src / "promotions.csv", "PR4,P-Z,2026-09-01,2026-09-02,10")
    with pytest.raises(SourceDataError) as exc:
        aggregate_transactions(src)
    assert exc.value.problems == ("transaction_details.csv baris 12", "promotions.csv baris 5")
    assert "(2)" in str(exc.value)


# --- perintah baris ------------------------------------------------------------


def _run_cli(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "ml.aggregate", *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )


def test_cli_fixture(tmp_path):
    out = tmp_path / "out"
    proc = _run_cli(
        "--source", str(FIXTURE), "--out", str(out), "--today", "2026-11-20", "--min-days", "10"
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    lines = proc.stdout.splitlines()
    for name in SOURCE_FILES:
        digest = hashlib.sha256((FIXTURE / name).read_bytes()).hexdigest()
        assert f"sumber: {name} sha256={digest}" in lines
    assert "transaksi dihitung: 6; dikeluarkan: returned=1, voided=1" in lines
    assert (
        "PERINGATAN: P-A: listed_from 2026-08-01 sebelum awal data 2026-09-01, dipakai 2026-09-01"
        in lines
    )
    assert "baris penjualan: 24, produk: 4, tanggal: 2026-09-01 s.d. 2026-09-10" in lines
    assert lines[-1] == "HASIL: LOLOS"
    assert (out / "sales_daily.csv").is_file()
    assert (out / "products.csv").is_file()


def test_cli_validation_failure_exit_1(tmp_path):
    proc = _run_cli(
        "--source", str(FIXTURE), "--out", str(tmp_path / "out"), "--today", "2026-11-20"
    )
    assert proc.returncode == 1
    assert proc.stdout.splitlines()[-1] == "HASIL: GAGAL"
    assert "D6 GAGAL" in proc.stdout


def test_cli_source_error(tmp_path):
    src = _copy_fixture(tmp_path)
    _append_line(src / "transaction_details.csv", "D11,T99,P-A,1,100000,0,,0,100000")
    out = tmp_path / "out"
    proc = _run_cli(
        "--source", str(src), "--out", str(out), "--today", "2026-11-20", "--min-days", "10"
    )
    assert proc.returncode == 1
    assert proc.stdout.splitlines() == [
        "GALAT SUMBER (1): transaction_details.csv baris 12",
        "HASIL: GAGAL",
    ]
    assert not out.exists()


# --- dataset DS v4 ----------------------------------------------------------------

V4_SHA256 = {
    "products.csv": "ead4c494cbd08b02783a9afeb6644843bfcca71ddd2bd4304f13aefec6e6629c",
    "transactions.csv": "66c69810f145302b2c8041619ec279a2690a000b55adbb4f35fb8b7c1f249dfb",
    "transaction_details.csv": "f12fbb8fbb195bb486f1b601f99ea5b88ac610235704351d3410771e3de9668f",
    "promotions.csv": "c1923f04baf0e87099b91fe1a8d8ae903a02c279ad196809a29046addca81f8f",
    "restock_logs.csv": "174087932ecbe364598613486efce53de7213bee910b3fcc2f6d9343eaee39e2",
}
# v4 berakhir 30 Nov 2026; D6 menolak tanggal sesudah "hari ini".
V4_TODAY = date(2026, 11, 30)


@pytest.mark.skipif(not DATA_V4.is_dir(), reason="data/v4 tidak ada")
def test_dataset_v4_aggregates_and_passes_checks(tmp_path):
    res = aggregate_transactions(DATA_V4)
    assert res.source_sha256 == V4_SHA256
    assert len(res.sales) == 19346
    assert len(res.products) == 60
    assert sum(1 for p in res.products if p.listed_until is not None) == 6
    assert sum(r.units_sold for r in res.sales) == 1629
    assert sum(r.revenue for r in res.sales) == 278649500
    assert sum(r.stockout for r in res.sales) == 77
    assert sum(r.promo for r in res.sales) == 1039
    assert res.counted_transactions == 1159
    assert res.excluded_transactions == {"returned": 15, "voided": 27}
    assert (res.date_min, res.date_max) == (date(2025, 12, 1), date(2026, 11, 30))
    assert res.warnings == ()

    sales_path, products_path = write_contract_csv(res, tmp_path)
    report = validate_dataset(sales_path, products_path, today=V4_TODAY)
    assert report.ok, report
