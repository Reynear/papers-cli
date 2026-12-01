import hashlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import papers


class DownloadTests(unittest.TestCase):
    data = b"%PDF-1.4\nfixture\n%%EOF"
    md5 = hashlib.md5(data, usedforsecurity=False).hexdigest()

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.out = Path(directory.name)

    def response(self, data, length=None):
        response = io.BytesIO(data)
        response.headers = {"Content-Length": str(len(data) if length is None else length)}
        return response

    def test_member_download_uses_configured_origin_and_verifies_file(self):
        link = "https://files.example/paper"
        record = "https://annas-archive.example/md5/" + self.md5.upper()
        env = {"ANNAS_ARCHIVE_KEY": "example", "ANNAS_ARCHIVE_BASE_URL": "https://api.example"}
        with (
            patch.dict(os.environ, env),
            patch("papers.urllib.request.build_opener") as client,
            patch("papers.urllib.request.urlopen", return_value=self.response(self.data)) as download,
            patch("papers.pdf_to_text") as extract,
        ):
            client.return_value.open.return_value = io.BytesIO(json.dumps({"download_url": link}).encode())
            with patch("sys.argv", ["papers", "text", record, "-o", str(self.out)]):
                papers.main()
            request = urlsplit(client.return_value.open.call_args.args[0].full_url)
            self.assertEqual(request.netloc, "api.example")
            self.assertEqual(parse_qs(request.query), {"md5": [self.md5], "key": ["example"]})
            self.assertEqual(download.call_args.args[0].full_url, link)
            pdf = self.out / (self.md5 + ".pdf")
            self.assertEqual(pdf.read_bytes(), self.data)
            extract.assert_called_once_with(str(pdf), str(self.out))

    def test_failed_download_preserves_existing_file(self):
        for content, length, md5 in [
            (b"<html>record page</html>", None, None),
            (self.data, len(self.data) + 9, None),
            (self.data, None, "0" * 32),
        ]:
            with self.subTest(length=length, md5=md5), tempfile.TemporaryDirectory() as folder:
                existing = Path(folder) / ((md5 or "paper") + ".pdf")
                existing.write_bytes(b"previous copy")
                with patch("papers.urllib.request.urlopen", return_value=self.response(content, length)):
                    with self.assertRaises(papers.InvalidPDF):
                        papers.download_pdf("https://files.example/doc", folder, expected_md5=md5)
                self.assertEqual(existing.read_bytes(), b"previous copy")
                self.assertEqual(list(Path(folder).iterdir()), [existing])

    def test_missing_key_diagnosed_before_network_access(self):
        with patch.dict(os.environ, {"ANNAS_ARCHIVE_KEY": ""}), patch("papers.urllib.request.build_opener") as client:
            with self.assertRaisesRegex(SystemExit, "ANNAS_ARCHIVE_KEY"):
                papers.anna_text(self.md5, self.out)
            client.assert_not_called()
