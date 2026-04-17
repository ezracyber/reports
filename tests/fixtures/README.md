# Test Fixtures

PDFs in this directory are NOT committed to git (see .gitignore).

Download 2 post-2020 TCRA quarterly statistics reports from:
  https://tcra.go.tz/services/statistics

Verify each PDF is Pipeline A compatible (contains selectable text):
  pdftotext <file>.pdf - | head -50

Example downloads used in development:
  wget -O tcra_q3_2023.pdf "https://www.tcra.go.tz/uploads/text-editor/files/Communication%20Statistics%20for%20Q3%202023_1687640779.pdf"
  wget -O tcra_q4_2023.pdf "http://www.tcra.go.tz/uploads/text-editor/files/Communication%20Statistics%20for%20Q4%202023_1689695039.pdf"

Smoke test (requires a PDF to be present):
  cd /var/www/reports
  .venv/bin/python pipeline/extractors/pipeline_a.py tests/fixtures/tcra_q3_2023.pdf

Unit tests (test_text_utils, test_confidence, test_region_detector) use
synthetic string inputs and do NOT require these PDFs.
