import copy
import csv
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from datetime import datetime, timezone
from pathlib import Path

from market_snapshot import Client, Snapshot, SnapshotError, UnavailableSource, load_snapshot
from market_snapshot.cli import main


def fixture():
    return {
        "date": "2026-12-31", "generated_at": "2026-12-31T05:56:50Z",
        "status": "ok", "ok_collectors": ["coingecko", "fx"], "failed_collectors": [],
        "payloads": {
            "coingecko": {"source": "coingecko", "fetched_at": "2026-12-31T05:56:48Z",
                          "count": 2, "items": [{"id": "sample", "symbol": "DEMO", "price_usd": 1.25},
                                                {"id": "example", "symbol": "=2+2", "price_usd": -2}]},
            "fx": {"source": "frankfurter_ecb", "fetched_at": "2026-12-31T05:56:48Z",
                   "base": "USD", "rates": {"EUR": 0.9}},
        },
    }


class SnapshotTests(unittest.TestCase):
    def test_parse_and_records(self):
        s = Snapshot.parse(fixture())
        self.assertEqual(s.status, "ok")
        self.assertEqual(s.records("coingecko")[0]["symbol"], "DEMO")
        self.assertEqual(s.source("fx")["rates"]["EUR"], 0.9)
        with self.assertRaises(SnapshotError):
            s.records("fx")

    def test_snapshot_mutations_do_not_leak(self):
        f = fixture()
        s = Snapshot.parse(f)
        f["payloads"]["fx"]["rates"]["EUR"] = 2
        s.source("fx")["rates"]["EUR"] = 3
        s.to_dict()["payloads"]["fx"]["rates"]["EUR"] = 4
        self.assertEqual(s.source("fx")["rates"]["EUR"], 0.9)

    def test_partial_failure_explicit(self):
        d = fixture()
        d["status"] = "partial"
        d["ok_collectors"].remove("fx")
        del d["payloads"]["fx"]
        d["failed_collectors"] = [{"collector": "fx", "error": "unavailable"}]
        s = Snapshot.parse(d)
        self.assertEqual(s.failed_collectors, ("fx",))
        with self.assertRaises(UnavailableSource): s.source("fx")
        with self.assertRaises(SnapshotError): s.require_complete()

    def test_complete_failure(self):
        d = fixture()
        d.update(status="failed", ok_collectors=[], payloads={},
                 failed_collectors=[{"collector": "fx", "error": "down"}])
        self.assertEqual(Snapshot.parse(d).status, "failed")

    def test_invalid_schemas(self):
        changes = [
            lambda d: d.pop("payloads"),
            lambda d: d.update(status="fake"),
            lambda d: d.update(status="partial"),
            lambda d: d.update(date="2026-02-30"),
            lambda d: d.update(generated_at="2026-12-31T05:00:00"),
            lambda d: d.update(ok_collectors=["fx", "fx"]),
            lambda d: d.update(failed_collectors=[{"collector": "fx", "error": "down"}]),
            lambda d: d["payloads"].pop("fx"),
            lambda d: d["payloads"]["coingecko"].update(count=99),
            lambda d: d["payloads"]["coingecko"].update(count=True),
            lambda d: d["payloads"]["coingecko"].update(items=[None]),
            lambda d: d["payloads"]["fx"].update(rates={"A": float("nan")}),
        ]
        for mutate in changes:
            d = fixture()
            mutate(d)
            with self.subTest(d=d):
                with self.assertRaises(SnapshotError): Snapshot.parse(d)

    def test_age(self):
        s = Snapshot.parse(fixture())
        now = datetime(2026, 12, 31, 6, 56, 50, tzinfo=timezone.utc)
        self.assertEqual(s.age_seconds(now=now), 3600)
        with self.assertRaises(SnapshotError):
            s.age_seconds(now=datetime(2026, 12, 31))


class NetworkTests(unittest.TestCase):
    def setUp(self):
        self.calls = []
        def transport(url, timeout, max_bytes):
            self.calls.append((url, timeout, max_bytes))
            return json.dumps(fixture()).encode()
        self.client = Client(transport=transport)

    def test_latest_reads_one_existing_artifact(self):
        self.assertEqual(self.client.latest(require_complete=True).day, "2026-12-31")
        self.assertEqual(len(self.calls), 1)
        self.assertTrue(self.calls[0][0].endswith("/docs/latest.json"))

    def test_day_and_expected_date(self):
        self.assertEqual(self.client.day("2026-12-31").status, "ok")
        self.assertTrue(self.calls[-1][0].endswith("/datasets/2026-12-31/bundle.json"))
        with self.assertRaises(SnapshotError): self.client.day("2026-12-30")

    def test_invalid_paths_are_not_fetched(self):
        for v in ("../../foo", "20261231", "https://invalid", "2026-02-30", "2026-W01-1"):
            with self.subTest(v=v):
                with self.assertRaises(SnapshotError): self.client.day(v)
        self.assertEqual(self.calls, [])

    def test_duplicate_keys_and_nonfinite_numbers(self):
        for data in (b'{"a":1,"a":2}', b'{"x":Infinity}', b'\xff', b'{}', b''):
            with self.subTest(data=data):
                client = Client(transport=lambda *a: data)
                with self.assertRaises(SnapshotError):
                    client.latest()
        d = fixture()
        body = json.dumps(d).replace("1.25", "1e1000").encode()
        with self.assertRaises(SnapshotError):
            Client(transport=lambda *a: body).latest()

    def test_oversize(self):
        client = Client(max_bytes=5, transport=lambda *a: b'{"x":1}')
        with self.assertRaises(SnapshotError): client.latest()


class CliTests(unittest.TestCase):
    def run_cli(self, *args, data=None):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "snapshot.json"
            p.write_text(json.dumps(data if data is not None else fixture()), encoding="utf-8")
            output, err = io.StringIO(), io.StringIO()
            with redirect_stdout(output), redirect_stderr(err):
                rc = main(["--file", str(p), *args])
            return rc, output.getvalue(), err.getvalue()

    def test_offline_read(self):
        r, out, err = self.run_cli("validate")
        self.assertEqual(r, 0, err)
        self.assertEqual(json.loads(out)["status"], "ok")

    def test_spreadsheet_csv_string_guard(self):
        r, out, err = self.run_cli("csv", "coingecko")
        self.assertEqual(r, 0, err)
        rows = list(csv.DictReader(io.StringIO(out)))
        self.assertEqual(rows[1]["symbol"], "'=2+2")
        self.assertEqual(rows[1]["price_usd"], "-2")

    def test_scalar_csv_rejected(self):
        r, out, err = self.run_cli("csv", "fx")
        self.assertEqual(r, 2)
        self.assertIn("no item records", err)

    def test_bad_file_and_stale(self):
        r, out, err = self.run_cli("validate", data={})
        self.assertEqual(r, 2)
        r, out, err = self.run_cli("--max-age-hours", "-1", "validate")
        self.assertEqual(r, 2)
        self.assertIn("max age", err)


if __name__ == "__main__":
    unittest.main()
