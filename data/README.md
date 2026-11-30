# Data

**Semua data di folder ini sintetis.** Data dibangkitkan oleh tim Data Science untuk melatih dan menguji model prediksi penjualan. Tidak ada data asli toko, data pribadi, kontak, atau angka keuangan asli di dalamnya: nama produk generik, harga beli dan harga jual dikarang, dan ID dibuat berurutan. Catatan asli toko seluruhnya manual, jadi semua data analitik dan model di MVP memakai data sintetis.

Data asli toko tidak boleh masuk repo; folder `data/private/` di-ignore git.

## Versi

| Versi | Folder | Rentang | Isi | Status |
|---|---|---|---|---|
| v4 | `v4/` | 1 Des 2025 – 30 Nov 2026 (365 hari) | 60 produk, 1 201 transaksi, 1 570 baris item, 106 jadwal promo, 263 catatan restok | Data kerja |

Versi baru disimpan di folder baru (`v5/`, dan seterusnya); file versi lama tidak ditimpa. Metadata model mencatat versi dan SHA-256 data latihnya, sehingga setiap model bisa ditelusuri ke datanya.

## Isi v4

| File | Baris | Kolom |
|---|---|---|
| `products.csv` | 60 | `product_id`, `product_name`, `category`, `purchase_price`, `selling_price`, `stock`, `min_stock`, `listed_from`, `listed_until` |
| `transactions.csv` | 1 201 | `transaction_id`, `transaction_date`, `total_amount`, `payment_method`, `status`, `timezone` |
| `transaction_details.csv` | 1 570 | `detail_id`, `transaction_id`, `product_id`, `qty`, `unit_price`, `is_promo`, `promotion_id`, `discount_pct`, `subtotal` |
| `promotions.csv` | 106 | `promotion_id`, `product_id`, `start_date`, `end_date`, `discount_pct` |
| `restock_logs.csv` | 263 | `restock_id`, `product_id`, `stockout_date`, `restock_date`, `stockout_days`, `stock_before`, `restock_qty`, `stock_after`, `reason`, `status` |

- Varian ukuran adalah `product_id` terpisah (mis. "Sneakers Kanvas Pria Hitam (Size 40)" dan "(Size 42)"). Kategori: Sneakers 20, Sandal 20, Slip-on 10, Formal 10.
- `transaction_date` ditulis tanpa offset; zona waktunya ada di kolom `timezone` (semua `Asia/Makassar`).
- `status`: `completed` 1 159, `voided` 27, `returned` 15. Hanya `completed` yang dihitung sebagai penjualan.
- `listed_from`: 52 produk dijual sejak awal periode; 8 produk mulai dijual belakangan (2 masing-masing pada 5 Feb, 1 Jun, 25 Okt, dan 1 Nov 2026).
- `listed_until` (kolom baru di v4): kosong untuk 54 produk; 6 produk berhenti dijual (2 masing-masing pada 31 Mei, 31 Jul, dan 30 Sep 2026).
- `restock_logs.csv`: `reason` bernilai `stockout` (18 baris) atau `low_stock` (245 baris).
- Harga dalam rupiah, bilangan bulat.

Bentuk ini (baris transaksi) diagregasi menjadi penjualan per produk per hari sebelum dipakai melatih model; aturannya mengikuti `docs/data-contract.md` §2.1.

## SHA-256 v4

| File | SHA-256 |
|---|---|
| `products.csv` | `ead4c494cbd08b02783a9afeb6644843bfcca71ddd2bd4304f13aefec6e6629c` |
| `transactions.csv` | `66c69810f145302b2c8041619ec279a2690a000b55adbb4f35fb8b7c1f249dfb` |
| `transaction_details.csv` | `f12fbb8fbb195bb486f1b601f99ea5b88ac610235704351d3410771e3de9668f` |
| `promotions.csv` | `c1923f04baf0e87099b91fe1a8d8ae903a02c279ad196809a29046addca81f8f` |
| `restock_logs.csv` | `174087932ecbe364598613486efce53de7213bee910b3fcc2f6d9343eaee39e2` |

Cek ulang:

```bash
sha256sum data/v4/*.csv
```

```powershell
Get-FileHash data/v4/*.csv -Algorithm SHA256
```

Generator DS (`seed = 42`) menghasilkan kelima berkas ini persis sama (SHA-256 identik) bila dijalankan ulang.

Berkas memakai akhir baris CRLF seperti keluaran generator di Windows dan disimpan git apa adanya (`data/**/*.csv -text` di `.gitattributes`), sehingga SHA-256 di atas sama di semua sistem operasi.

## Pola yang terukur di v4

Diukur dari transaksi `completed`:

- **Volume:** rata-rata 3,2 transaksi dan 4,5 unit per hari; 0,074 unit per produk per hari, dan 93,4% pasangan produk-hari tanpa penjualan.
- **Pola mingguan:** rata-rata unit terjual per hari Senin–Jumat 3,6–3,9, Sabtu 6,4, Minggu 6,0.
- **Gajian:** rata-rata 6,4 unit per hari di jendela gajian, 3,3 di hari lain.
- **Musim:** unit per hari per bulan 4,0–4,9; tertinggi Juli dan November (4,9), lalu Maret dan Agustus (4,7).
- **Produk laris dan lambat:** total unit per produk dalam 365 hari berkisar 2–68 (median 24).
- **Promo:** 121 dari 1 570 baris item terjual dalam jendela promo; jadwal promo diketahui sebelum hari promo, jadi boleh dipakai sebagai fitur tanpa kebocoran.
- **Stok habis:** 18 kejadian (total 77 hari) di `restock_logs.csv`, semuanya dengan tanggal restok.
- **Konsistensi:** harga, subtotal, total transaksi, ID promo, dan jumlah stok sebelum/sesudah restok cocok di semua baris; tidak ada penjualan sebelum `listed_from`.

Hasil agregasi: 19 346 baris penjualan harian (60 produk), lolos pemeriksaan SCHEMA dan D1–D7 untuk tanggal pemeriksaan mulai 30 Nov 2026 (D6 menolak tanggal di masa depan).

## Keterbatasan

- Model mempelajari pola generator sintetis, jadi metriknya menunjukkan bahwa pipeline bekerja, bukan akurasi untuk toko sungguhan.
- Volume per produk rendah (sebagian besar hari bernilai nol), sehingga prediksi harian per produk sangat tidak pasti; prediksi lebih stabil bila dijumlahkan per minggu, per kategori, atau per toko.
- Riwayat 365 hari mencakup satu siklus tahunan, jadi efek musim hanya terlihat satu kali.
- Aturan dan parameter pembangkitan ada di generator DS; pola di atas diukur dari hasilnya.
