"""Run the Trino certificate script: create, keep while valid, renew in place near expiry."""
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "compose/trino/ensure-cert.sh"


class TestEnsureCert(unittest.TestCase):
    def test_create_keep_and_renew(self):
        with tempfile.TemporaryDirectory() as tmp:
            pem = Path(tmp, "server.pem")

            def ensure():
                return subprocess.run(["sh", str(SCRIPT), "dp-trino.test.internal"], cwd=tmp, check=True,
                                      capture_output=True, text=True).stdout

            self.assertIn("Created", ensure())
            text = subprocess.run(["openssl", "x509", "-in", str(pem), "-noout", "-text"], check=True,
                                  capture_output=True, text=True).stdout
            self.assertIn("DNS:dp-trino.test.internal", text)
            first = pem.read_text()
            self.assertEqual(ensure(), "")
            self.assertEqual(pem.read_text(), first)

            for name in ("server.pem", "server.crt"):
                Path(tmp, name).chmod(0o600)  # the platform runs this as root
            subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "29", "-subj", "/CN=old",
                            "-keyout", "old.key", "-out", "old.crt"], cwd=tmp, check=True, capture_output=True)
            pem.write_text(Path(tmp, "old.key").read_text() + Path(tmp, "old.crt").read_text())
            inode = pem.stat().st_ino
            self.assertIn("Created", ensure())
            self.assertEqual(pem.stat().st_ino, inode)  # a new inode would leave the container on the old file
            self.assertEqual(ensure(), "")


if __name__ == "__main__":
    unittest.main()
