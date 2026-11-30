"""Agregator dataset bentuk transaksi menjadi dataset kontrak latih (AE-FR-034, MDL-01).

Modul ini membaca berkas transaksi dari tim Data Science, menggabungkannya
menjadi deret penjualan harian per produk dan katalog produk, serta memvalidasi
hasilnya sesuai kontrak data sebelum digunakan untuk pelatihan model.
"""

import argparse
import csv
import hashlib
import re
import sys
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ml.dataset import (
    COL_CATEGORY,
    COL_DATE,
    COL_LISTED_FROM,
    COL_LISTED_UNTIL,
    COL_NAME,
    COL_PRICE,
    COL_PRODUCT_ID,
    COL_PROMO,
    COL_REVENUE,
    COL_STOCKOUT,
    COL_UNIT,
    COL_UNITS_SOLD,
    DEFAULT_MIN_DAYS,
    MAX_EXAMPLES,
    Product,
    SalesRow,
    format_report,
    validate_dataset,
)

# Zona waktu toko dan satuan bawaan
BUSINESS_TZ = "Asia/Makassar"
DEFAULT_UNIT = "pairs"

# Status transaksi dan alasan stok habis
COUNTED_STATUS = "completed"
KNOWN_STATUSES = ("completed", "voided", "returned")
STOCKOUT_REASON = "stockout"

# Nama berkas sumber
SRC_FILE_PRODUCTS = "products.csv"
SRC_FILE_TRANSACTIONS = "transactions.csv"
SRC_FILE_TRANSACTION_DETAILS = "transaction_details.csv"
SRC_FILE_PROMOTIONS = "promotions.csv"
SRC_FILE_RESTOCK_LOGS = "restock_logs.csv"

SOURCE_FILES = (
    SRC_FILE_PRODUCTS,
    SRC_FILE_TRANSACTIONS,
    SRC_FILE_TRANSACTION_DETAILS,
    SRC_FILE_PROMOTIONS,
    SRC_FILE_RESTOCK_LOGS,
)

# Nama kolom berkas sumber
SRC_COL_PRODUCT_ID = "product_id"
SRC_COL_PRODUCT_NAME = "product_name"
SRC_COL_CATEGORY = "category"
SRC_COL_SELLING_PRICE = "selling_price"
SRC_COL_LISTED_FROM = "listed_from"
SRC_COL_LISTED_UNTIL = "listed_until"

SRC_COL_TRANSACTION_ID = "transaction_id"
SRC_COL_TRANSACTION_DATE = "transaction_date"
SRC_COL_STATUS = "status"
SRC_COL_TIMEZONE = "timezone"

SRC_COL_QTY = "qty"
SRC_COL_SUBTOTAL = "subtotal"

SRC_COL_START_DATE = "start_date"
SRC_COL_END_DATE = "end_date"

SRC_COL_STOCKOUT_DATE = "stockout_date"
SRC_COL_RESTOCK_DATE = "restock_date"
SRC_COL_REASON = "reason"

REQUIRED_COLUMNS: dict[str, tuple[str, ...]] = {
    SRC_FILE_PRODUCTS: (
        SRC_COL_PRODUCT_ID,
        SRC_COL_PRODUCT_NAME,
        SRC_COL_CATEGORY,
        SRC_COL_SELLING_PRICE,
        SRC_COL_LISTED_FROM,
    ),
    SRC_FILE_TRANSACTIONS: (
        SRC_COL_TRANSACTION_ID,
        SRC_COL_TRANSACTION_DATE,
        SRC_COL_STATUS,
        SRC_COL_TIMEZONE,
    ),
    SRC_FILE_TRANSACTION_DETAILS: (
        SRC_COL_TRANSACTION_ID,
        SRC_COL_PRODUCT_ID,
        SRC_COL_QTY,
        SRC_COL_SUBTOTAL,
    ),
    SRC_FILE_PROMOTIONS: (
        SRC_COL_PRODUCT_ID,
        SRC_COL_START_DATE,
        SRC_COL_END_DATE,
    ),
    SRC_FILE_RESTOCK_LOGS: (
        SRC_COL_PRODUCT_ID,
        SRC_COL_STOCKOUT_DATE,
        SRC_COL_RESTOCK_DATE,
        SRC_COL_REASON,
    ),
}

# Kolom berkas kontrak keluaran
SALES_COLUMNS = (
    COL_DATE,
    COL_PRODUCT_ID,
    COL_UNITS_SOLD,
    COL_REVENUE,
    COL_STOCKOUT,
    COL_PROMO,
)
PRODUCTS_COLUMNS = (
    COL_PRODUCT_ID,
    COL_NAME,
    COL_CATEGORY,
    COL_PRICE,
    COL_LISTED_FROM,
    COL_LISTED_UNTIL,
    COL_UNIT,
)

_DATE_REGEX = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_DATETIME_REGEX = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$")
_INT_REGEX = re.compile(r"^[0-9]+$")
_INT_SIGNED_REGEX = re.compile(r"^-?[0-9]+$")


def _parse_date(value: str) -> date | None:
    if not _DATE_REGEX.match(value):
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _parse_positive_int(value: str) -> int | None:
    if not _INT_REGEX.match(value):
        return None
    num = int(value)
    return num if num > 0 else None


@dataclass(frozen=True, slots=True)
class AggregateResult:
    """Hasil agregasi dataset transaksi menjadi dataset kontrak."""

    sales: tuple[SalesRow, ...]
    products: tuple[Product, ...]
    source_sha256: dict[str, str]
    date_min: date
    date_max: date
    counted_transactions: int
    excluded_transactions: dict[str, int]
    warnings: tuple[str, ...] = ()


class SourceDataError(Exception):
    """Pengecualian ketika data sumber tidak memenuhi aturan agregasi."""

    def __init__(self, problems: tuple[str, ...]) -> None:
        self.problems = problems
        examples = "; ".join(problems[:MAX_EXAMPLES])
        super().__init__(f"Data sumber tidak bisa diagregasi ({len(problems)}): {examples}")


@dataclass(slots=True)
class _RawProduct:
    product_id: str
    name: str
    category: str
    selling_price: int
    listed_from: date
    listed_until: date | None


@dataclass(slots=True)
class _RawTransaction:
    transaction_id: str
    status: str
    business_date: date


def aggregate_transactions(source_dir: Path | str) -> AggregateResult:
    """Membaca berkas transaksi DS dan mengagregasi menjadi bentuk kontrak data."""
    source_path = Path(source_dir)

    # 1. Baca kelima berkas dan cek kolom wajib
    step1_problems: list[str] = []
    file_rows: dict[str, list[tuple[int, dict[str, str]]]] = {}

    for name in SOURCE_FILES:
        file_path = source_path / name
        if not file_path.is_file():
            step1_problems.append(f"{name}: berkas tidak ada")
            continue

        try:
            with file_path.open("r", encoding="utf-8-sig", newline="") as f:
                reader = csv.DictReader(f)
                fieldnames = reader.fieldnames or []
                missing = [c for c in REQUIRED_COLUMNS[name] if c not in fieldnames]
                if missing:
                    step1_problems.append(f"{name}: kolom wajib hilang: {', '.join(missing)}")
                    continue

                rows: list[tuple[int, dict[str, str]]] = []
                for row in reader:
                    clean_row = {
                        k: ("" if v is None else v) for k, v in row.items() if k is not None
                    }
                    rows.append((reader.line_num, clean_row))
                file_rows[name] = rows
        except Exception as err:
            step1_problems.append(f"{name}: gagal membaca berkas ({err})")

    if step1_problems:
        raise SourceDataError(tuple(step1_problems))

    # SHA-256 byte tiap berkas
    source_sha256: dict[str, str] = {}
    for name in SOURCE_FILES:
        content = (source_path / name).read_bytes()
        source_sha256[name] = hashlib.sha256(content).hexdigest()

    # 2. Produk
    step2_problems: list[str] = []
    seen_product_ids: set[str] = set()
    raw_products: list[_RawProduct] = []

    for line_num, row in file_rows[SRC_FILE_PRODUCTS]:
        p_id = row.get(SRC_COL_PRODUCT_ID, "")
        price_str = row.get(SRC_COL_SELLING_PRICE, "")
        from_str = row.get(SRC_COL_LISTED_FROM, "")
        until_str = row.get(SRC_COL_LISTED_UNTIL, "")

        is_valid = True
        if not p_id or p_id in seen_product_ids:
            is_valid = False

        price = _parse_positive_int(price_str)
        if price is None:
            is_valid = False

        listed_from = _parse_date(from_str)
        if listed_from is None:
            is_valid = False

        listed_until: date | None = None
        if until_str:
            listed_until = _parse_date(until_str)
            if listed_until is None:
                is_valid = False

        if not is_valid:
            step2_problems.append(f"{SRC_FILE_PRODUCTS} baris {line_num}")
            continue

        seen_product_ids.add(p_id)
        raw_products.append(
            _RawProduct(
                product_id=p_id,
                name=row.get(SRC_COL_PRODUCT_NAME, ""),
                category=row.get(SRC_COL_CATEGORY, ""),
                selling_price=price,
                listed_from=listed_from,
                listed_until=listed_until,
            )
        )

    # 3. Transaksi
    step3_problems: list[str] = []
    seen_transaction_ids: set[str] = set()
    valid_transactions: dict[str, _RawTransaction] = {}
    biz_tz = ZoneInfo(BUSINESS_TZ)

    for line_num, row in file_rows[SRC_FILE_TRANSACTIONS]:
        t_id = row.get(SRC_COL_TRANSACTION_ID, "")
        date_str = row.get(SRC_COL_TRANSACTION_DATE, "")
        status = row.get(SRC_COL_STATUS, "")
        tz_name = row.get(SRC_COL_TIMEZONE, "")

        is_valid = True
        if not t_id or t_id in seen_transaction_ids:
            is_valid = False

        if status not in KNOWN_STATUSES:
            is_valid = False

        if not _DATETIME_REGEX.match(date_str):
            is_valid = False
            biz_date = None
        else:
            try:
                tx_tz = ZoneInfo(tz_name)
                dt_naive = datetime.fromisoformat(date_str)
                dt_aware = dt_naive.replace(tzinfo=tx_tz)
                biz_date = dt_aware.astimezone(biz_tz).date()
            except ZoneInfoNotFoundError, ValueError, KeyError:
                is_valid = False
                biz_date = None

        if not is_valid or biz_date is None:
            step3_problems.append(f"{SRC_FILE_TRANSACTIONS} baris {line_num}")
            continue

        seen_transaction_ids.add(t_id)
        valid_transactions[t_id] = _RawTransaction(
            transaction_id=t_id,
            status=status,
            business_date=biz_date,
        )

    if not valid_transactions and not step3_problems:
        step3_problems.append(f"{SRC_FILE_TRANSACTIONS}: tidak ada transaksi")

    initial_problems = step2_problems + step3_problems
    if initial_problems:
        raise SourceDataError(tuple(initial_problems))

    # 4. Rentang data
    all_dates = [t.business_date for t in valid_transactions.values()]
    date_min = min(all_dates)
    date_max = max(all_dates)

    # 5. Masa jual per produk
    warnings: list[str] = []
    product_catalog: list[Product] = []
    selling_windows: dict[str, tuple[date, date] | None] = {}
    sorted_raw_products = sorted(raw_products, key=lambda x: x.product_id)

    for raw in sorted_raw_products:
        p_id = raw.product_id
        first = raw.listed_from
        if raw.listed_from < date_min:
            first = date_min
            warnings.append(
                f"{p_id}: listed_from {raw.listed_from.isoformat()} sebelum "
                f"awal data {date_min.isoformat()}, dipakai {date_min.isoformat()}"
            )

        if raw.listed_until is not None:
            last = min(date_max, raw.listed_until)
        else:
            last = date_max

        if first > last:
            selling_windows[p_id] = None
        else:
            selling_windows[p_id] = (first, last)

        product_catalog.append(
            Product(
                product_id=p_id,
                name=raw.name,
                category=raw.category,
                price=raw.selling_price,
                listed_from=first,
                listed_until=raw.listed_until,
                unit=DEFAULT_UNIT,
            )
        )

    # 6. Penjualan
    step6_problems: list[str] = []
    daily_units: dict[tuple[str, date], int] = {}
    daily_revenue: dict[tuple[str, date], int] = {}

    for line_num, row in file_rows[SRC_FILE_TRANSACTION_DETAILS]:
        t_id = row.get(SRC_COL_TRANSACTION_ID, "")
        p_id = row.get(SRC_COL_PRODUCT_ID, "")
        qty_str = row.get(SRC_COL_QTY, "")
        subtotal_str = row.get(SRC_COL_SUBTOTAL, "")

        is_valid = True
        if t_id not in valid_transactions:
            is_valid = False
        elif p_id not in seen_product_ids:
            is_valid = False
        elif not _INT_REGEX.match(qty_str) or int(qty_str) <= 0:
            is_valid = False
        elif not _INT_SIGNED_REGEX.match(subtotal_str):
            is_valid = False

        if not is_valid:
            step6_problems.append(f"{SRC_FILE_TRANSACTION_DETAILS} baris {line_num}")
            continue

        tx = valid_transactions[t_id]
        if tx.status != COUNTED_STATUS:
            continue

        window = selling_windows.get(p_id)
        if window is None or tx.business_date < window[0] or tx.business_date > window[1]:
            step6_problems.append(
                f"{SRC_FILE_TRANSACTION_DETAILS} baris {line_num}: terjual di luar masa jual {p_id}"
            )
            continue

        key = (p_id, tx.business_date)
        daily_units[key] = daily_units.get(key, 0) + int(qty_str)
        daily_revenue[key] = daily_revenue.get(key, 0) + int(subtotal_str)

    # 7. Promo
    step7_problems: list[str] = []
    promo_days: set[tuple[str, date]] = set()

    for line_num, row in file_rows[SRC_FILE_PROMOTIONS]:
        p_id = row.get(SRC_COL_PRODUCT_ID, "")
        start_str = row.get(SRC_COL_START_DATE, "")
        end_str = row.get(SRC_COL_END_DATE, "")

        start_d = _parse_date(start_str)
        end_d = _parse_date(end_str)

        if p_id not in seen_product_ids or start_d is None or end_d is None or end_d < start_d:
            step7_problems.append(f"{SRC_FILE_PROMOTIONS} baris {line_num}")
            continue

        curr = start_d
        while curr <= end_d:
            promo_days.add((p_id, curr))
            curr += timedelta(days=1)

    # 8. Stok habis
    step8_problems: list[str] = []
    stockout_days: set[tuple[str, date]] = set()

    for line_num, row in file_rows[SRC_FILE_RESTOCK_LOGS]:
        reason = row.get(SRC_COL_REASON, "")
        if reason != STOCKOUT_REASON:
            continue

        p_id = row.get(SRC_COL_PRODUCT_ID, "")
        stockout_str = row.get(SRC_COL_STOCKOUT_DATE, "")
        restock_str = row.get(SRC_COL_RESTOCK_DATE, "")

        stockout_d = _parse_date(stockout_str)
        if p_id not in seen_product_ids or stockout_d is None:
            step8_problems.append(f"{SRC_FILE_RESTOCK_LOGS} baris {line_num}")
            continue

        if not restock_str:
            end_stockout = date_max
        else:
            restock_d = _parse_date(restock_str)
            if restock_d is None or restock_d < stockout_d:
                step8_problems.append(f"{SRC_FILE_RESTOCK_LOGS} baris {line_num}")
                continue
            end_stockout = restock_d - timedelta(days=1)

        curr = stockout_d
        while curr <= end_stockout:
            stockout_days.add((p_id, curr))
            curr += timedelta(days=1)

    # 9. Kumpulkan masalah langkah 6-8
    step6_8_problems = step6_problems + step7_problems + step8_problems
    if step6_8_problems:
        raise SourceDataError(tuple(step6_8_problems))

    # Bangun SalesRow per produk dan per hari
    sales_rows: list[SalesRow] = []
    for p in product_catalog:
        window = selling_windows.get(p.product_id)
        if window is None:
            continue
        first, last = window
        curr = first
        while curr <= last:
            u = daily_units.get((p.product_id, curr), 0)
            r = daily_revenue.get((p.product_id, curr), 0)
            s = 1 if (p.product_id, curr) in stockout_days else 0
            pr = 1 if (p.product_id, curr) in promo_days else 0
            sales_rows.append(
                SalesRow(
                    date=curr,
                    product_id=p.product_id,
                    units_sold=u,
                    revenue=r,
                    stockout=s,
                    promo=pr,
                    unit_price=None,
                )
            )
            curr += timedelta(days=1)

    counted_transactions = sum(1 for t in valid_transactions.values() if t.status == COUNTED_STATUS)
    excluded_counts: dict[str, int] = {}
    for t in valid_transactions.values():
        if t.status != COUNTED_STATUS:
            excluded_counts[t.status] = excluded_counts.get(t.status, 0) + 1
    excluded_transactions = dict(sorted(excluded_counts.items()))

    return AggregateResult(
        sales=tuple(sales_rows),
        products=tuple(product_catalog),
        source_sha256=source_sha256,
        date_min=date_min,
        date_max=date_max,
        counted_transactions=counted_transactions,
        excluded_transactions=excluded_transactions,
        warnings=tuple(warnings),
    )


def write_contract_csv(result: AggregateResult, out_dir: Path | str) -> tuple[Path, Path]:
    """Menulis hasil agregasi ke berkas CSV sales_daily.csv dan products.csv."""
    out_path = Path(out_dir)
    out_path.mkdir(parents=True, exist_ok=True)

    sales_path = out_path / "sales_daily.csv"
    with sales_path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(SALES_COLUMNS)
        for row in result.sales:
            writer.writerow(
                [
                    row.date.isoformat(),
                    row.product_id,
                    row.units_sold,
                    row.revenue,
                    row.stockout if row.stockout is not None else "",
                    row.promo if row.promo is not None else "",
                ]
            )

    products_path = out_path / "products.csv"
    with products_path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(PRODUCTS_COLUMNS)
        for p in result.products:
            writer.writerow(
                [
                    p.product_id,
                    p.name,
                    p.category,
                    p.price,
                    p.listed_from.isoformat(),
                    p.listed_until.isoformat() if p.listed_until is not None else "",
                    p.unit,
                ]
            )

    return sales_path, products_path


def main(argv: list[str] | None = None) -> int:
    """Titik masuk antarmuka baris perintah (CLI)."""
    parser = argparse.ArgumentParser(
        description="Agregator dataset bentuk transaksi menjadi dataset kontrak latih."
    )
    parser.add_argument(
        "--source",
        required=True,
        help="Path direktori sumber berkas transaksi DS",
    )
    parser.add_argument(
        "--out",
        required=True,
        help="Path direktori keluaran dataset kontrak",
    )
    parser.add_argument(
        "--min-days",
        type=int,
        default=DEFAULT_MIN_DAYS,
        help=f"Rentang hari minimum riwayat penjualan (bawaan: {DEFAULT_MIN_DAYS})",
    )
    parser.add_argument(
        "--today",
        default=None,
        help="Tanggal hari ini dalam format YYYY-MM-DD (bawaan: hari ini)",
    )

    args = parser.parse_args(argv)

    if args.today is not None:
        today_date = _parse_date(args.today)
        if today_date is None:
            sys.stderr.write(
                f"Format --today tidak valid: {args.today}. Gunakan format YYYY-MM-DD.\n"
            )
            return 1
    else:
        today_date = date.today()

    try:
        res = aggregate_transactions(args.source)
    except SourceDataError as exc:
        examples = "; ".join(exc.problems[:MAX_EXAMPLES])
        print(f"GALAT SUMBER ({len(exc.problems)}): {examples}")
        print("HASIL: GAGAL")
        return 1

    for name in SOURCE_FILES:
        print(f"sumber: {name} sha256={res.source_sha256[name]}")

    if res.excluded_transactions:
        excluded_str = ", ".join(f"{k}={v}" for k, v in res.excluded_transactions.items())
    else:
        excluded_str = "-"
    print(f"transaksi dihitung: {res.counted_transactions}; dikeluarkan: {excluded_str}")

    for warning in res.warnings:
        print(f"PERINGATAN: {warning}")

    sales_path, products_path = write_contract_csv(res, args.out)
    print(f"ditulis: {sales_path}, {products_path}")

    report = validate_dataset(
        sales_path,
        products_path,
        today=today_date,
        min_days=args.min_days,
    )
    print(format_report(report))
    return 0 if report.ok else 1


if __name__ == "__main__":
    sys.exit(main())
