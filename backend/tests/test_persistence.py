"""History must survive a backend restart.

Each step runs in a separate Python process, so nothing can be shared through
memory: the only thing connecting the steps is the SQLite file on disk.
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
MODEL_AVAILABLE = (BACKEND / "models" / "review_pipeline.joblib").exists()

WRITE_DIRECT = """
import json, db
db.initialize()
row = db.insert_analysis("stored before restart", "OR", 0.2, 0.8, "restart-test", "test")
print(json.dumps({"id": row["id"]}))
"""

READ_DIRECT = """
import json, db
db.initialize()
rows, total = db.list_analyses(10, 0)
print(json.dumps({"total": total, "ids": [r["id"] for r in rows], "texts": [r["text"] for r in rows]}))
"""

WRITE_API = """
import json
from fastapi.testclient import TestClient
from app import app
with TestClient(app) as client:
    response = client.post("/api/predict", json={"text": "This blender works well and is easy to clean.", "source": "restart-test"})
    response.raise_for_status()
    print(json.dumps(response.json()))
"""

READ_API = """
import json
from fastapi.testclient import TestClient
from app import app
with TestClient(app) as client:
    history = client.get("/api/history").json()
    stats = client.get("/api/analytics").json()
    print(json.dumps({"history": history, "analytics": stats}))
"""


def run_backend_process(code: str, db_path: Path) -> dict:
    env = {**os.environ, "REVIEW_LENS_DB": str(db_path)}
    result = subprocess.run(
        [sys.executable, "-c", code], cwd=BACKEND, env=env,
        capture_output=True, text=True, timeout=120,
    )
    if result.returncode != 0:
        raise AssertionError(f"backend process failed:\n{result.stderr}")
    return json.loads(result.stdout.strip().splitlines()[-1])


class RestartPersistenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp.name) / "history.sqlite3"

    def tearDown(self):
        self.temp.cleanup()

    def test_db_path_can_be_overridden(self):
        run_backend_process(WRITE_DIRECT, self.db_path)
        self.assertTrue(self.db_path.exists())

    def test_rows_survive_new_process(self):
        written = run_backend_process(WRITE_DIRECT, self.db_path)
        read = run_backend_process(READ_DIRECT, self.db_path)
        self.assertEqual(read["total"], 1)
        self.assertEqual(read["ids"], [written["id"]])
        self.assertEqual(read["texts"], ["stored before restart"])

    def test_ids_keep_increasing_after_restart(self):
        first = run_backend_process(WRITE_DIRECT, self.db_path)
        second = run_backend_process(WRITE_DIRECT, self.db_path)
        self.assertGreater(second["id"], first["id"])
        self.assertEqual(run_backend_process(READ_DIRECT, self.db_path)["total"], 2)

    @unittest.skipUnless(MODEL_AVAILABLE, "trained model artifact not present")
    def test_api_history_survives_restart(self):
        prediction = run_backend_process(WRITE_API, self.db_path)
        after = run_backend_process(READ_API, self.db_path)
        items = after["history"]["items"]
        self.assertEqual(after["history"]["total"], 1)
        self.assertEqual(items[0]["id"], prediction["id"])
        self.assertEqual(items[0]["label"], prediction["label"])
        self.assertEqual(items[0]["source"], "restart-test")
        self.assertEqual(after["analytics"]["total"], 1)


if __name__ == "__main__":
    unittest.main()
