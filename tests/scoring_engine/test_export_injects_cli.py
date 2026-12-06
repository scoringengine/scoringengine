"""Tests for bin/export_injects.py, the command-line export taken off a range before it is destroyed."""

import importlib.util
import json
import os
from datetime import datetime

import pytest

import scoring_engine.web
from scoring_engine.db import db
from scoring_engine.models.inject import Template

BIN = os.path.join(os.path.dirname(__file__), "..", "..", "bin", "export_injects.py")


@pytest.fixture()
def cli(app, db_session, monkeypatch):
    spec = importlib.util.spec_from_file_location("bin_export_injects", BIN)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setattr(scoring_engine.web, "create_app", lambda: app)   # the test app and its database
    db.session.add(Template(title="Firewall Report", scenario="s", deliverable="d", start_time=datetime(2026, 3, 15, 12),
                            end_time=datetime(2026, 3, 15, 20), category="Technical", enabled=True))
    db.session.commit()
    return mod


def test_unknown_format(cli, capsys):
    assert cli.main(["--format", "pdf"]) == 2
    assert "unsupported format" in capsys.readouterr().err


def test_writes_json_to_a_file(cli, tmp_path):
    out = tmp_path / "nested" / "board.json"
    assert cli.main(["--format", "json", "--out", str(out)]) == 0
    data = json.loads(out.read_text())
    assert data["template_count"] == 1 and data["templates"][0]["title"] == "Firewall Report"


def test_markdown_to_stdout(cli, capsys):
    assert cli.main(["--format", "markdown", "--out", "-"]) == 0
    io = capsys.readouterr()
    assert "Firewall Report" in io.out and "Wrote <stdout>" in io.err


def test_include_files_copies_the_upload_tree(cli, tmp_path, monkeypatch):
    src = tmp_path / "uploads"
    (src / "team1").mkdir(parents=True)
    (src / "team1" / "report.pdf").write_bytes(b"%PDF")
    monkeypatch.setattr(cli.config, "upload_folder", str(src))
    dest = tmp_path / "saved"
    assert cli.main(["--out", str(tmp_path / "b.json"), "--include-files", str(dest)]) == 0
    assert (dest / "team1" / "report.pdf").read_bytes() == b"%PDF"
