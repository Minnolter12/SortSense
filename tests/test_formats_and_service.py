"""Office files, scans and photos, saved settings, memory between runs, and the REST API."""
from __future__ import annotations

import io
import json
import os
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from app import instance
from app.config import Settings, settings, settings_file
from app.engine import SortSenseEngine
from app.ingestion import ingest_file
from app.intent.executor import HistoryManager
from app.intent.models import OrganizationRule
from app.intent.rule_manager import RuleManager
from app.proposals import EXECUTED, FAILED, PENDING

pymupdf = pytest.importorskip("pymupdf")

BILL = ("BSES Rajdhani Power Limited\nElectricity Bill\nBill Month: September 2026\nConsumer No: 100\n"
        "Units consumed: 230\nAmount Payable: Rs 1,840\n")
UNCLEAR = "hello, please call me when you are free, thanks"
W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
A = 'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"'


def archive(path: Path, parts: dict[str, str]) -> Path:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for name, xml in parts.items():
            z.writestr(name, xml)
    return path


def docx(path: Path, text: str, title: str = "", header: str = "") -> Path:
    def body(t):
        return "".join(f"<w:p><w:r><w:t>{ln}</w:t></w:r></w:p>" for ln in t.splitlines())
    parts = {"word/document.xml": f"<w:document {W}><w:body>{body(text)}</w:body></w:document>",
             "docProps/core.xml": f'<c xmlns:dc="d"><dc:title>{title}</dc:title></c>'}
    if header:
        parts["word/header1.xml"] = f"<w:hdr {W}>{body(header)}</w:hdr>"
    return archive(path, parts)


def page_image(text: str) -> bytes:
    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_text((72, 72), text, fontsize=13)
        return page.get_pixmap(dpi=150).tobytes("png")


def scanned_pdf(path: Path, text: str) -> Path:
    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_image(page.rect, stream=page_image(text))
        doc.save(path)
    return path


@pytest.fixture()
def make(tmp_path):
    """Engines sharing one user's folders, as successive launches of the app would."""
    engines = []

    def _make(**kwargs) -> SortSenseEngine:
        (tmp_path / "Downloads").mkdir(exist_ok=True)
        options = dict(rule_manager=RuleManager(tmp_path / "rules.json"),
                       history_manager=HistoryManager(tmp_path / "history.json"), base_dir=tmp_path / "Sorted",
                       watch_dirs=[tmp_path / "Downloads"], folder_roots=[], state_file=tmp_path / "state.json")
        engines.append(SortSenseEngine(**{**options, **kwargs}))
        return engines[-1]
    yield _make
    for engine in engines:
        engine.stop()


def wait_for(condition, seconds: float = 15.0) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.05)
    return False


class TestOfficeFiles:
    def test_word_bill_is_filed(self, make, tmp_path):
        engine = make()
        proposal = engine.process(docx(tmp_path / "Downloads" / "DOC-WA0012.docx", BILL), wait=False)
        assert proposal.status == EXECUTED
        assert proposal.executed_path == tmp_path / "Sorted" / "Utilities" / "Electricity_Bill_September_2026.docx"

    def test_word_title_header_and_tables(self, tmp_path):
        doc = ingest_file(docx(tmp_path / "a.docx", "Body", title="Garden Plan", header="ACME Labs"))
        assert (doc.text, doc.title, doc.extraction_status) == ("ACME Labs\nBody", "Garden Plan", "ok")
        table = f"<w:document {W}><w:tbl><w:tr><w:tc><w:p><w:r><w:t>in </w:t></w:r><w:r><w:t>cell</w:t></w:r></w:p>" \
                "</w:tc></w:tr></w:tbl></w:document>"
        assert ingest_file(archive(tmp_path / "t.docx", {"word/document.xml": table})).text == "in cell"

    def test_slides_in_order(self, tmp_path):
        parts = {f"ppt/slides/slide{n}.xml": f"<s {A}><a:p><a:r><a:t>Slide {n}</a:t></a:r></a:p></s>" for n in (10, 2, 1)}
        doc = ingest_file(archive(tmp_path / "a.pptx", parts))
        assert (doc.text, doc.page_count) == ("Slide 1\nSlide 2\nSlide 10", 3)

    def test_spreadsheet(self, tmp_path):
        doc = ingest_file(archive(tmp_path / "a.xlsx", {
            "xl/sharedStrings.xml": "<sst><si><t>Invoice</t></si><si><r><t>To</t></r><r><t>tal</t></r></si></sst>",
            "xl/worksheets/sheet1.xml": '<worksheet><sheetData><row><c t="s"><v>0</v></c><c><v>42</v></c></row><row>'
                                        '<c t="s"><v>1</v></c><c t="s"><v>99</v></c></row></sheetData></worksheet>'}))
        assert doc.text == "Invoice 42\nTotal"

    @pytest.mark.parametrize("content", [
        b"", b"not a zip", b"PK\x03\x04broken", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1 encrypted"])
    def test_damaged_or_encrypted(self, tmp_path, content):
        (tmp_path / "a.docx").write_bytes(content)
        assert ingest_file(tmp_path / "a.docx").extraction_status == "error"

    def test_entity_bomb_is_refused(self, tmp_path):
        bomb = f'<!DOCTYPE d [<!ENTITY a "aaaa"><!ENTITY b "&a;&a;">]><w:document {W}><w:p><w:t>&b;</w:t></w:p></w:document>'
        assert ingest_file(archive(tmp_path / "a.docx", {"word/document.xml": bomb})).extraction_status == "error"

    def test_oversized_part_is_refused(self, tmp_path, monkeypatch):
        monkeypatch.setattr("app.office.MAX_PART_BYTES", 1000)
        assert ingest_file(docx(tmp_path / "a.docx", "x" * 5000)).extraction_status == "error"


class TestScansAndPhotos:
    def test_scanned_pdf_is_read_and_filed(self, make, tmp_path):
        engine = make()
        proposal = engine.process(scanned_pdf(tmp_path / "Downloads" / "scan_003.pdf", BILL), wait=False)
        assert proposal.executed_path.name == "Electricity_Bill_September_2026.pdf"

    def test_photo_of_a_bill_is_filed_even_sideways(self, make, tmp_path):
        engine = make()
        path = tmp_path / "Downloads" / "IMG-20261008-WA0004.jpg"
        image = Image.open(io.BytesIO(page_image(BILL))).convert("RGB")
        exif = Image.Exif()
        exif[0x0112] = 6  # stored rotated; viewers turn it upright, as phones record it
        image.rotate(90, expand=True).save(path, exif=exif)
        assert engine.process(path, wait=False).executed_path.name == "Electricity_Bill_September_2026.jpg"

    def test_ordinary_pictures_are_left_alone(self, make, tmp_path):
        engine = make()
        noise = Image.effect_noise((800, 600), 80)
        noise.save(tmp_path / "Downloads" / "IMG-1.png")
        sign = Image.new("L", (800, 600), 255)
        ImageDraw.Draw(sign).text((50, 50), "Welcome to the beautiful seaside village, enjoy your holiday", fill=0, font_size=24)
        sign.save(tmp_path / "Downloads" / "IMG-2.png")
        assert engine.process(tmp_path / "Downloads" / "IMG-1.png", wait=False) is None
        assert engine.process(tmp_path / "Downloads" / "IMG-2.png", wait=False) is None
        engine.add_instruction("Save photos to Pictures")
        moved = engine.process(tmp_path / "Downloads" / "IMG-2.png", wait=False)
        assert moved.executed_path == tmp_path / "Sorted" / "Pictures" / "IMG-2.png"

    def test_can_be_switched_off(self, tmp_path, monkeypatch):
        monkeypatch.setattr(settings, "ocr", False)
        assert ingest_file(scanned_pdf(tmp_path / "a.pdf", BILL)).extraction_status == "empty"

    def test_many_pdfs_at_once(self, tmp_path):
        paths = []
        for i in range(24):
            with pymupdf.open() as doc:
                for _ in range(5):
                    doc.new_page().insert_text((72, 72), f"document number {i}")
                doc.save(tmp_path / f"{i}.pdf")
            paths.append(tmp_path / f"{i}.pdf")
        with ThreadPoolExecutor(8) as pool:
            texts = [d.text for d in pool.map(ingest_file, paths)]
        assert all(t.count(f"document number {i}\n") == 5 for i, t in enumerate(texts))


class TestSavedSettings:
    def test_survive_restart(self, tmp_path, monkeypatch):
        monkeypatch.delenv("SORTSENSE_WATCHED_DIR", raising=False)
        monkeypatch.delenv("SORTSENSE_SORTED_DIR", raising=False)
        watch = [tmp_path / "a", tmp_path / "b, with comma"]
        settings.save(sorted_base_dir=str(tmp_path / "Out"), watch_dirs=[str(w) for w in watch], auto_organize=False)
        again = Settings.load()
        assert again.sorted_base_dir == tmp_path / "Out" and again.auto_organize is False
        assert again.watched_dirs == settings.watched_dirs == {w.resolve() for w in watch}

    def test_choice_applies_now_but_environment_wins_at_launch(self, tmp_path, monkeypatch):
        monkeypatch.setenv("SORTSENSE_WATCHED_DIR", str(tmp_path / "env"))
        settings.save(watch_dirs=[str(tmp_path / "mine")])
        assert settings.watched_dirs == {(tmp_path / "mine").resolve()}
        assert settings.env_override("watch_dirs") == "SORTSENSE_WATCHED_DIR"
        assert Settings.load().watched_dirs == {(tmp_path / "env").resolve()}

    @pytest.mark.parametrize("bad", [{"confidence_threshold": 3}, {"sorted_base_dir": "relative/folder"}, {"sorted_base_dir": ""},
                                     {"ollama_host": "localhost"}, {"watch_dirs": []}, {"rules_file": "x"}])
    def test_invalid_values_change_nothing(self, bad):
        before = settings.model_dump()
        with pytest.raises(ValueError):
            settings.save(auto_organize=not settings.auto_organize, **bad)
        assert settings.model_dump() == before and not settings_file().exists()

    def test_damaged_file_and_bad_values_fall_back(self):
        settings_file().write_text('{"confidence_threshold": 9, "ocr": false, "unknown": 1}', encoding="utf-8")
        loaded = Settings.load()
        assert (loaded.confidence_threshold, loaded.ocr) == (0.85, False)
        settings_file().write_text("{ broken", encoding="utf-8")
        assert Settings.load().ocr is True
        assert settings_file().with_name("settings.json.corrupt").exists()

    def test_running_engine_follows(self, make, tmp_path):
        engine = make(base_dir=None, watch_dirs=None)
        engine.start()
        new_downloads = tmp_path / "New Downloads"
        settings.save(sorted_base_dir=str(tmp_path / "Elsewhere"), watch_dirs=[str(new_downloads)])
        engine.apply_settings()
        (new_downloads / "DOC-WA1.txt").write_text(BILL, encoding="utf-8")
        assert wait_for((tmp_path / "Elsewhere" / "Utilities" / "Electricity_Bill_September_2026.txt").exists)


class TestMemoryBetweenRuns:
    def test_review_queue_and_missed_downloads(self, make, tmp_path):
        downloads = tmp_path / "Downloads"
        downloads.mkdir()
        (downloads / "old1.txt").write_text(BILL, encoding="utf-8")
        first = make()
        first.start()
        (downloads / "x1.txt").write_text(UNCLEAR, encoding="utf-8")
        (downloads / "x2.txt").write_text(UNCLEAR, encoding="utf-8")
        assert wait_for(lambda: len(first.proposals.items(PENDING)) == 2)
        first.proposals.reject(next(p.id for p in first.proposals.items() if p.original_name == "x2.txt"))
        first.stop()
        time.sleep(0.05)
        (downloads / "DOC-WA9.txt").write_text(BILL, encoding="utf-8")
        os.utime(downloads / "DOC-WA9.txt", (1, 1)) if os.name == "posix" else None  # server's old date kept

        second = make()
        second.start()
        assert wait_for((tmp_path / "Sorted" / "Utilities" / "Electricity_Bill_September_2026.txt").exists)
        assert wait_for(lambda: [p.original_name for p in second.proposals.items(PENDING)] == ["x1.txt"])
        time.sleep(0.5)
        assert (downloads / "old1.txt").exists()  # was there before SortSense: only on request
        assert len(second.proposals.items()) == 2

    def test_undone_file_stays_after_restart(self, make, tmp_path):
        first = make()
        first.start()
        (tmp_path / "Downloads" / "DOC-WA1.txt").write_text(BILL, encoding="utf-8")
        assert wait_for(lambda: first.proposals.items(EXECUTED))
        assert first.undo(first.proposals.items(EXECUTED)[0].operation_id)[0]
        first.stop()
        second = make()
        second.start()
        time.sleep(2.5)
        assert (tmp_path / "Downloads" / "DOC-WA1.txt").exists() and not second.proposals.items()

    def test_damaged_state_is_ignored(self, make, tmp_path):
        (tmp_path / "state.json").write_text('{"seen_until": "x", "waiting": [1, "/etc/passwd"]}', encoding="utf-8")
        engine = make()
        engine.start()
        assert not engine._active

    def test_rule_added_by_another_process_is_used_and_kept(self, tmp_path):
        app, command_line = RuleManager(tmp_path / "r.json"), RuleManager(tmp_path / "r.json")
        command_line.add_rule(OrganizationRule(rule_name="one"))
        assert [r.rule_name for r in app.get_all_rules()] == ["one"]
        app.add_rule(OrganizationRule(rule_name="two"))
        assert {r.rule_name for r in RuleManager(tmp_path / "r.json").get_all_rules()} == {"one", "two"}

    def test_only_one_running_copy(self, tmp_path):
        assert instance.acquire(tmp_path / "lock")
        held = instance._held
        try:
            assert not instance.acquire(tmp_path / "lock")
        finally:
            instance._held = held
            instance.release()
        assert instance.acquire(tmp_path / "lock")
        instance.release()


class TestServiceApi:
    @pytest.fixture()
    def api(self, make):
        from fastapi.testclient import TestClient

        from app.api import app
        app.state.engine = make()
        yield TestClient(app, base_url="http://127.0.0.1:8765")
        app.state.engine = None

    def test_review_approve_undo(self, api, tmp_path):
        engine = api.app.state.engine
        source = tmp_path / "Downloads" / "x1.txt"
        source.write_text(UNCLEAR, encoding="utf-8")
        engine.process(source, wait=False)
        [item] = api.get("/review").json()
        assert item["status"] == "pending" and api.get("/status").json()["waiting_for_review"] == 1
        url = f"/review/{item['id']}/approve"
        assert api.post(url).status_code == 422  # no destination yet
        assert api.post(url, json={"destination": "relative"}).status_code == 422
        assert api.post(url, json={"destination": str(tmp_path / "a" / ".." / ".." / "b")}).status_code == 422
        done = api.post(url, json={"destination": str(tmp_path / "Notes"), "name": "../Call me"}).json()
        assert Path(done["moved_to"]) == tmp_path / "Notes" / "Call_me.txt"
        assert api.post(f"/history/{done['operation_id']}/undo").status_code == 200
        assert source.exists() and api.get("/review").json() == []
        assert api.post(f"/history/{done['operation_id']}/undo").status_code == 409

    def test_failed_move_can_be_retried(self, api, tmp_path):
        engine = api.app.state.engine
        source = tmp_path / "Downloads" / "x1.txt"
        source.write_text(UNCLEAR, encoding="utf-8")
        pid = engine.process(source, wait=False).id
        source.rename(tmp_path / "away.txt")
        body = {"destination": str(tmp_path / "Notes")}
        assert api.post(f"/review/{pid}/approve", json=body).status_code == 409
        assert api.get("/review").json()[0]["status"] == FAILED
        (tmp_path / "away.txt").rename(source)
        again = api.post(f"/review/{pid}/approve", json=body).json()
        assert again["status"] == EXECUTED and again["error"] is None

    def test_rules(self, api):
        rule = api.post("/rules", json={"instruction": "Put invoices in Finance by year"}).json()
        assert rule["destination"] == {"root": "Finance", "group_by": ["year"]}
        assert api.post("/rules", json={"instruction": "organize files"}).status_code == 422
        assert api.patch(f"/rules/{rule['id']}", json={"enabled": False}).json()["enabled"] is False
        assert api.delete(f"/rules/{rule['id']}").status_code == 204
        assert api.get("/rules").json() == [] and api.delete("/rules/nope").status_code == 404

    def test_settings(self, api, tmp_path):
        changed = api.patch("/settings", json={"auto_organize": False, "sorted_base_dir": str(tmp_path / "S")}).json()
        assert changed["auto_organize"] is False and changed["sorted_base_dir"] == str(tmp_path / "S")
        assert json.loads(settings_file().read_text(encoding="utf-8"))["auto_organize"] is False
        for bad in ({"ocr": None}, {"nope": 1}, {"confidence_threshold": 7}, {"sorted_base_dir": "x"}):
            assert api.patch("/settings", json=bad).status_code == 422, bad

    def test_watch_and_organize_existing(self, api, tmp_path):
        (tmp_path / "Downloads" / "DOC-WA1.txt").write_text(BILL, encoding="utf-8")
        assert api.post("/organize-existing").json() == {"queued": 1}
        assert wait_for(lambda: api.get("/status").json()["moved"] == 1)
        assert api.post("/watch/start").json() == {"running": True}
        assert api.post("/watch/stop").json() == {"running": False}
        assert len(api.get("/history").json()) == 1

    def test_other_websites_are_refused(self, api):
        assert api.post("/organize-existing", headers={"Origin": "https://evil.example"}).status_code == 403
        assert api.get("/history", headers={"Host": "evil.example:8765"}).status_code == 403
        assert api.post("/organize-existing", headers={"Origin": "null"}).status_code == 403
        local = api.get("/status", headers={"Origin": "http://localhost:3000"})
        assert local.status_code == 200 and local.headers["access-control-allow-origin"] == "http://localhost:3000"

    def test_analyze_word_and_unreadable(self, api, tmp_path):
        content = docx(tmp_path / "a.docx", BILL).read_bytes()
        body = api.post("/analyze", files={"file": ("DOC-WA1.docx", content)}).json()
        assert body["organization"]["suggested_filename"] == "Electricity_Bill_September_2026.docx"
        assert api.post("/analyze", files={"file": ("a.docx", b"junk")}).status_code == 422
