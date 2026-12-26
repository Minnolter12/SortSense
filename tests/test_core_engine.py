"""
The core product, end to end, with no AI: content-based renaming, live folder
discovery, saved preferences, automatic filing, review, and undo.
"""
from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from app.config import Settings
from app.engine import SortSenseEngine
from app.extraction import extract_document_date, extract_organization
from app.folder_index import FolderIndex
from app.intent.executor import HistoryManager, SafeFileExecutor, move_without_overwrite
from app.intent.instruction_parser import InstructionParser
from app.intent.models import OrganizationPlan, OrganizationPlanItem, PlanItemStatus
from app.intent.rule_manager import RuleManager
from app.naming import choose_filename, clean_filename, is_generic_filename
from app.pipeline import wait_until_stable
from app.proposals import EXECUTED, PENDING

REPO = Path(__file__).resolve().parent.parent


def bill(month: str) -> str:
    return (f"BSES Rajdhani Power Limited\nElectricity Bill\nBill Month: {month}\nConsumer No: 100\n"
            "Units consumed: 230\nAmount Payable: Rs 1,840\nDue Date: 28/12/2026\n")


INVOICE = ("ACME Labs Pvt Ltd\nTax Invoice\nInvoice No: INV-9842\nInvoice Date: 3 March 2026\n"
           "Bill To: John Doe\nTotal Amount Due: $450.00\n")
STATEMENT = ("HDFC Bank\nAccount Statement\nStatement Period: 01/08/2026 to 31/08/2026\n"
             "Opening Balance: 100\nClosing Balance: 200\n")
RESUME = "JOHN DOE\nSoftware Engineer\nEXPERIENCE\nEngineer at Foo\nEDUCATION\nB.Tech\nSKILLS\nSQL\n"
AGREEMENT = ("Rental Agreement\nThis agreement is made on 5 January 2026 between the Landlord and the Tenant. "
             "The parties hereby agree to the lease.\n")
DBMS_ASSIGNMENT = ("DBMS Lab Assignment 2\nSubmitted by: X\n"
                   "Normalization, SQL joins, functional dependency, primary key\n")
PLAIN = "hello, please call me when you are free, thanks"


class Home:
    """A throwaway user: Downloads, Documents and an engine working on them."""

    def __init__(self, root: Path) -> None:
        self.downloads, self.documents = root / "Downloads", root / "Documents"
        self.sorted = self.documents / "Sorted"
        self.downloads.mkdir()
        self.documents.mkdir()
        self.root = root
        self.results: list = []
        self.engine = SortSenseEngine(
            rule_manager=RuleManager(root / "rules.json"), history_manager=HistoryManager(root / "history.json"),
            base_dir=self.sorted, watch_dirs=[self.downloads], folder_roots=[self.documents],
            on_result=self.results.append)
        self.engine.folders._ttl = 0  # process(wait=False) skips the pause that normally outlasts the cache

    def drop(self, name: str, content: str | bytes):
        path = self.downloads / name
        path.write_bytes(content if isinstance(content, bytes) else content.encode("utf-8"))
        return path

    def run(self, name: str, content: str | bytes):
        return self.engine.process(self.drop(name, content), wait=False)

    def rule(self, text: str):
        rule, question = self.engine.add_instruction(text)
        assert rule is not None, question
        return rule

    def where(self, proposal) -> str:
        assert proposal.status == EXECUTED, (proposal.status, proposal.warnings, proposal.error)
        return proposal.executed_path.relative_to(self.documents).as_posix()


@pytest.fixture()
def home(tmp_path):
    h = Home(tmp_path)
    yield h
    h.engine.stop()


# ---------------------------------------------------------------------------
# 1. Renaming from content
# ---------------------------------------------------------------------------

class TestFilenameQuality:
    @pytest.mark.parametrize("name", [
        "DOC-WA0012.pdf", "IMG-20261008-WA0004.pdf", "a8f31c92.pdf", "Document1.pdf", "download.pdf", "download (3).pdf",
        "Untitled.pdf", "scan_003.pdf", "xKq29fLmZ0p.pdf", "1234567.pdf", "550e8400-e29b-41d4-a716-446655440000.pdf",
        "WhatsApp Document 2026-11-12.pdf", "20260926_101112.pdf", "CamScanner_12-03-2026.pdf", "invoice.pdf",
        "Copy of document.pdf", "d41d8cd98f00b204e9800998ecf8427e.pdf"])
    def test_junk_names_are_detected(self, name):
        assert is_generic_filename(name)

    @pytest.mark.parametrize("name", [
        "Electricity_Bill_September_2026.pdf", "HDFC_Statement.pdf", "Rent Agreement 2026.pdf", "John_Doe_Resume.pdf",
        "Project_Alpha_v2_final.pdf", "MyThesisChapter3.pdf", "हिंदी नोट्स.pdf", "budget.txt", "OS_Notes.pdf",
        "covid19vaccine2021.pdf", "README.md"])
    def test_descriptive_names_are_recognized(self, name):
        assert not is_generic_filename(name)
        assert choose_filename(name, "Something Else") == name

    def test_policy_overrides_and_safety(self):
        assert choose_filename("Good Name.pdf", "New Name", force=True) == "New_Name.pdf"
        assert choose_filename("DOC-WA1.pdf", "New Name", keep=True) == "DOC-WA1.pdf"
        assert clean_filename("../../evil:name", "a.pdf") == "evilname.pdf"
        assert clean_filename("COM1", "a.pdf") == "a.pdf"
        assert clean_filename("Acme v1.2", "a.pdf") == "Acme_v1.2.pdf"  # '.2' is not an extension


class TestContentNaming:
    @pytest.mark.parametrize("original, text, expected", [
        ("DOC-WA0012.txt", bill("September 2026"), "Utilities/Electricity_Bill_September_2026.txt"),
        ("a8f31c92.txt", INVOICE, "Finance/ACME_Labs_Tax_Invoice_INV-9842_March_2026.txt"),
        ("IMG-20261008-WA0004.txt", STATEMENT, "Finance/HDFC_Bank_Statement_August_2026.txt"),
        ("download.txt", RESUME, "Resumes/John_Doe_Resume.txt"),
        ("Document1.txt", AGREEMENT, "Legal/Rental_Agreement.txt"),
    ])
    def test_junk_names_become_meaningful(self, home, original, text, expected):
        assert home.where(home.run(original, text)) == f"Sorted/{expected}"

    def test_good_names_survive_untouched(self, home):
        assert home.where(home.run("My Electricity Bill (flat 2).txt", bill("May 2026"))) \
            == "Sorted/Utilities/My Electricity Bill (flat 2).txt"

    def test_same_name_twice_is_numbered(self, home):
        home.run("DOC-WA1.txt", bill("May 2026"))
        assert home.where(home.run("DOC-WA2.txt", bill("May 2026"))) == "Sorted/Utilities/Electricity_Bill_May_2026_1.txt"

    def test_real_pdf_and_its_metadata_title(self, home, tmp_path):
        pymupdf = pytest.importorskip("pymupdf")
        path = home.downloads / "DOC-WA0012.pdf"
        with pymupdf.open() as doc:
            doc.new_page().insert_text((72, 72), bill("September 2026"))
            doc.save(path)
        assert home.where(home.engine.process(path, wait=False)) == "Sorted/Utilities/Electricity_Bill_September_2026.pdf"
        path = home.downloads / "scan2.pdf"
        with pymupdf.open() as doc:
            doc.new_page().insert_text((72, 72), "this is some plain text, without any heading at all.")
            doc.set_metadata({"title": "Microsoft Word - Garden Redesign Plan.docx"})
            doc.save(path)
        proposal = home.engine.process(path, wait=False)
        assert proposal.status == PENDING and proposal.proposed_name == "Garden_Redesign_Plan.pdf"

    def test_non_latin_titles_keep_their_vowel_signs(self, home):
        proposal = home.run("DOC-WA1.txt", "विज्ञान की किताब\nयह एक पाठ है जिसमें लिखा गया है")
        assert proposal.proposed_name == "विज्ञान_की_किताब.txt"

    @pytest.mark.parametrize("text", [
        "Hi Sam,\nPlease find the tax invoice attached, amount due is $50. Let me know once paid.",
        "Story draft\nShe folded the boarding pass and walked to the gate past a passenger asleep on his seat.",
        "How to write a resume\nYour education and experience matter. List skills and projects clearly.",
        "Meeting agenda for Monday\nWe should review the rental agreement and electricity bill with the landlord.",
    ])
    def test_merely_mentioning_a_type_never_moves_the_file(self, home, text):
        proposal = home.run("DOC-WA1.txt", text)
        assert proposal.status == PENDING and (home.downloads / "DOC-WA1.txt").exists()


class TestFacts:
    @pytest.mark.parametrize("text, iso", [
        ("Due Date: 28/09/2026\nBill Date: 12/09/2026", "2026-09-12"),
        ("Statement Period: 01/08/2026 to 31/08/2026", "2026-08-01"),
        ("Invoice Date\n3 March 2026", "2026-03-03"), ("Date: March 5th, 2026", "2026-03-05"),
        ("Date: 2026-04-09", "2026-04-09"), ("Date: 04/25/2026", "2026-04-25"), ("Bill Month: Sep-2026", "2026-09"),
    ])
    def test_document_dates(self, text, iso):
        assert extract_document_date(text).iso() == iso

    def test_irrelevant_or_impossible_dates_are_ignored(self):
        assert extract_document_date("Due Date: 28/09/2026\nDOB: 01/01/1990\nDate: 31/02/2026") is None

    def test_organization(self):
        assert extract_organization("ACME Labs Pvt Ltd\nInvoice") == "ACME Labs"
        assert extract_organization("Vendor: Acme Corp\nTotal: 5") == "Acme"
        assert extract_organization("I went to the bank with a friend yesterday.") is None


# ---------------------------------------------------------------------------
# 2. Existing and newly created folders
# ---------------------------------------------------------------------------

class TestFolderDiscovery:
    def test_new_folder_is_used_without_restart(self, home):
        assert home.where(home.run("DOC-WA1.txt", bill("May 2026"))).startswith("Sorted/Utilities/")
        (home.documents / "Electricity Bills").mkdir()
        assert home.where(home.run("DOC-WA2.txt", bill("June 2026"))) == "Electricity Bills/Electricity_Bill_June_2026.txt"

    def test_cached_listing_refreshes_by_itself(self, tmp_path):
        index = FolderIndex([tmp_path], ttl=0.05)
        assert index.folders() == []
        (tmp_path / "Invoices").mkdir()
        time.sleep(0.06)
        assert [f.path.name for f in index.folders()] == ["Invoices"]

    @pytest.mark.parametrize("folder", ["electricity_bills", "ELECTRICITY BILL", "01 Electricity", "Power Bills",
                                        "Household Bills", "Electicity Bills", "BSES Electricity Bills", "Home/Electricity"])
    def test_folder_naming_styles(self, home, folder):
        (home.documents / folder).mkdir(parents=True)
        assert home.where(home.run("DOC-WA1.txt", bill("May 2026"))).startswith(folder + "/")

    def test_folder_for_any_topic_the_user_invents(self, home):
        (home.documents / "Project Alpha").mkdir()
        proposal = home.run("DOC-WA1.txt", "Project Alpha kickoff\nScope and owners for the launch\n")
        assert home.where(proposal) == "Project Alpha/Project_Alpha_Kickoff.txt"

    def test_most_specific_context_wins(self, home):
        for folder in ("College/OOPS/Assignments", "College/DBMS/Assignments"):
            (home.documents / folder).mkdir(parents=True)
        assert home.where(home.run("scan1.txt", DBMS_ASSIGNMENT)).startswith("College/DBMS/Assignments/")

    def test_other_subjects_folder_is_never_used(self, home):
        (home.documents / "College/OOPS/Assignments").mkdir(parents=True)
        assert "OOPS" not in home.where(home.run("scan1.txt", DBMS_ASSIGNMENT))

    def test_year_folders(self, home):
        (home.documents / "Invoices" / "2025").mkdir(parents=True)
        (home.documents / "Invoices" / "2026").mkdir()
        assert home.where(home.run("a1.txt", INVOICE)).startswith("Invoices/2026/")
        (home.documents / "Tax Invoices 2024").mkdir()
        assert home.where(home.run("a2.txt", INVOICE)).startswith("Invoices/2026/")

    def test_equally_good_folders_ask_the_user(self, home):
        (home.documents / "Home/Invoices").mkdir(parents=True)
        (home.documents / "Work/Invoices").mkdir(parents=True)
        proposal = home.run("a1.txt", INVOICE)
        assert proposal.status == PENDING and "equally well" in " ".join(proposal.warnings)

    def test_unrelated_clients_folder_asks_the_user(self, home):
        (home.documents / "Client Zeta/Invoices").mkdir(parents=True)
        assert home.run("a1.txt", INVOICE).status == PENDING

    def test_vague_folders_and_projects_do_not_attract_files(self, home):
        for folder in ("New Folder", "Misc", "Work", "webapp/.git", "webapp/invoices", ".hidden/invoices"):
            (home.documents / folder).mkdir(parents=True)
        assert home.where(home.run("a1.txt", INVOICE)).startswith("Sorted/Finance/")
        assert home.run("a2.txt", PLAIN + " new folder work misc").status == PENDING

    def test_watched_folder_is_never_a_destination(self, tmp_path):
        (tmp_path / "Invoices").mkdir()
        assert FolderIndex([tmp_path], exclude=[tmp_path / "Invoices"]).folders() == []

    def test_symlink_loops_and_missing_roots(self, tmp_path):
        (tmp_path / "a").mkdir()
        try:
            (tmp_path / "a" / "loop").symlink_to(tmp_path, target_is_directory=True)
        except OSError:
            pytest.skip("symlinks not permitted")
        index = FolderIndex([tmp_path, tmp_path / "missing"])
        assert [f.path.name for f in index.folders()] == ["a"]


# ---------------------------------------------------------------------------
# 3. Preferences in plain language
# ---------------------------------------------------------------------------

def parse(text):
    rule, question = InstructionParser().parse(text)
    assert rule is not None, f"{text!r}: {question}"
    return rule


class TestInstructionLanguage:
    @pytest.mark.parametrize("text, root, types", [
        ("Put all electricity bills in Utilities", "Utilities", ["electricity_bill"]),
        ("Create a new folder called Tax Papers and put invoices there", "Tax Papers", ["invoice"]),
        ("Put bank statements into Finance/Bank", "Finance/Bank", ["bank_statement"]),
        ('Send bank statements to "Bank & Finance"', "Bank & Finance", ["bank_statement"]),
        ("Save every payslip under Salary/2026", "Salary/2026", ["payslip"]),
        ("I want all my certificates to go to the folder Achievements", "Achievements", ["certificate"]),
        ("Don't rename my invoices, just move them to Bills", "Bills", ["invoice"]),
    ])
    def test_destination_and_type(self, text, root, types):
        rule = parse(text)
        assert rule.destination.root == root and rule.conditions.document_types == types

    @pytest.mark.parametrize("text, root, group_by", [
        ("Structure these files like <Category>/<Subject>/<Year>", None, ["category", "subject", "year"]),
        ("Structure files like {category}/{year}", None, ["category", "year"]),
        ("Put invoices in Finance/<Year>", "Finance", ["year"]),
        ("Sort invoices by year into Finance", "Finance", ["year"]),
        ("Put invoices year-wise in Finance", "Finance", ["year"]),
        ("Organize notes as Subject/Year", "Lecture Notes", ["subject", "year"]),
        ("Put notes in College/<Subject>/Notes/<Year>", "College", ["subject", "=Notes", "year"]),
        ("Organize everything by category, subject and year", None, ["category", "subject", "year"]),
    ])
    def test_structures(self, text, root, group_by):
        rule = parse(text)
        assert (rule.destination.root, rule.destination.group_by) == (root, group_by)

    def test_file_types_keywords_and_topics(self):
        assert parse("Files of type PDF should go into Folder Reports").conditions.extensions == ["pdf"]
        assert parse("Move all .md files to Markdown").conditions.extensions == ["md"]
        assert "jpg" in parse("Save photos to Pictures").conditions.extensions
        assert parse('Move files containing "project alpha" to Work/Alpha').conditions.keywords == ["project alpha"]
        assert parse("All files about blockchain go to Crypto Research folder").conditions.keywords == ["blockchain"]
        assert parse("Put blockchain papers in Crypto").conditions.keywords == ["blockchain"]
        hdfc = parse("Put invoices from HDFC Bank into Banking").conditions
        assert (hdfc.document_types, hdfc.keywords) == (["invoice"], ["HDFC Bank"])
        assert parse("Put html emails into Mail").conditions.subjects == []  # 'html' is not 'ml'

    def test_renaming_wishes(self):
        assert parse("Don't rename my invoices, just move them to Bills").keep_original_name
        assert not parse("Don't rename my invoices, just move them to Bills").rename
        assert parse("Put resumes in HR and rename them").rename
        rule = parse('Move invoices to Finance and rename them to "{company}_{type}_{year}"')
        assert rule.rename and rule.rename_pattern == "{company}_{document_type}_{year}"

    @pytest.mark.parametrize("text", ["", "organize files", "Do something clever with my files that look important.",
                                      "Move invoices to ../../etc"])
    def test_unclear_or_unsafe_instructions_ask(self, text):
        rule, question = InstructionParser().parse(text)
        assert rule is None and question


class TestRulesInAction:
    def test_rule_applies_to_every_future_file_and_survives_restart(self, home):
        home.rule("Put all electricity bills in Power/<Year>")
        assert home.where(home.run("DOC-WA1.txt", bill("May 2026"))) == "Sorted/Power/2026/Electricity_Bill_May_2026.txt"
        assert RuleManager(home.root / "rules.json").get_all_rules()[0].destination.group_by == ["year"]

    def test_rule_beats_existing_folder(self, home):
        (home.documents / "Electricity Bills").mkdir()
        home.rule("Put electricity bills in Power")
        assert home.where(home.run("DOC-WA1.txt", bill("May 2026"))).startswith("Sorted/Power/")

    def test_rule_reuses_the_users_folder(self, home):
        (home.documents / "Exam Papers").mkdir()
        home.rule("Put question papers into exam papers")
        text = "Midterm Examination Question Paper\nMaximum marks: 50\nAnswer all questions\n"
        assert home.where(home.run("scan1.txt", text)).startswith("Exam Papers/")

    def test_create_folder_happens_immediately(self, home):
        home.rule("Create a new folder called Tax Papers and put invoices there")
        assert (home.sorted / "Tax Papers").is_dir()
        assert home.where(home.run("a1.txt", INVOICE)).startswith("Sorted/Tax Papers/")

    def test_unrecognized_content_still_follows_a_factual_rule(self, home):
        home.rule("Put files containing blue-heron into Birds")
        proposal = home.run("x1.txt", PLAIN + " about the blue heron")
        assert proposal.confidence < 0.85 and home.where(proposal).startswith("Sorted/Birds/")

    def test_keywords_match_whole_words(self, home):
        home.rule("Put files about art into Art")
        assert home.run("x1.txt", "we start the party at the apartment on friday").status == PENDING

    def test_weakly_classified_match_is_confirmed_first(self, home):
        home.rule("Put lecture notes into Notes")
        proposal = home.run("x1.txt", "some words then, and in a chapter further on, words again.")
        assert proposal.destination_dir == home.sorted / "Notes" and proposal.status == PENDING

    def test_specific_rule_beats_default_structure(self, home):
        home.rule("Structure all files like <Category>/<Year>")
        home.rule("Put invoices in Bills")
        assert home.where(home.run("a1.txt", INVOICE)).startswith("Sorted/Bills/")
        assert home.where(home.run("a2.txt", STATEMENT)).startswith("Sorted/Finance/2026/")

    def test_default_structure_does_not_invent_a_category(self, home):
        home.rule("Structure all files like <Category>/<Year>")
        assert home.run("x1.txt", PLAIN).status == PENDING

    def test_conflicting_rules_go_to_review(self, home):
        home.rule("Put invoices in Folder A1")
        home.rule("Put invoices in Folder B1")
        proposal = home.run("a1.txt", INVOICE)
        assert proposal.status == PENDING and "Conflicting" in " ".join(proposal.warnings)

    def test_naming_rules(self, home):
        home.rule("Put bank statements in Bank, don't rename them")
        assert home.where(home.run("DOC-WA1.txt", STATEMENT)) == "Sorted/Bank/DOC-WA1.txt"
        home.rule('Move invoices to Finance and rename them to "{company}_{year}_{nonsense}"')
        assert home.where(home.run("Nice Name.txt", INVOICE)) == "Sorted/Finance/ACME_Labs_2026.txt"

    def test_file_type_rule_covers_unreadable_types_only_when_asked(self, home):
        assert home.run("IMG-1.jpg", b"\xff\xd8\xff") is None
        home.rule("Save photos to Pictures")
        assert home.where(home.run("IMG-2.jpg", b"\xff\xd8\xff")) == "Sorted/Pictures/IMG-2.jpg"
        assert home.run("setup.exe", b"MZ") is None

    def test_year_rule_uses_the_documents_own_date(self, home):
        home.rule("Put invoices from 2025 into Old Invoices")
        assert "Old Invoices" not in home.where(home.run("a1.txt", INVOICE + "Ref 2025\n"))
        older = INVOICE.replace("3 March 2026", "9 November 2025")
        assert home.where(home.run("a2.txt", older)).startswith("Sorted/Old Invoices/")

    def test_academic_year_wording(self):
        conditions = parse("Put notes from academic year 2025-26 into Old Notes").conditions
        assert (conditions.academic_year, conditions.keywords) == ("2025-2026", [])

    def test_preview_plan_agrees_with_automatic_filing(self, home):
        (home.documents / "Electricity Bills").mkdir()
        path = home.drop("DOC-WA1.txt", bill("May 2026"))
        item = home.engine.planner.create_plan([path]).items[0]
        assert (item.proposed_destination, item.proposed_filename) \
            == (home.documents / "Electricity Bills", "Electricity_Bill_May_2026.txt")
        assert path.exists()


# ---------------------------------------------------------------------------
# 4. Watching, safety and undo
# ---------------------------------------------------------------------------

def wait_for(condition, seconds: float = 10.0) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.05)
    return False


class TestLiveWatching:
    def test_drop_file_undo_and_new_download(self, home):
        """Real filesystem events: file is filed, undo sticks, and a new download still works."""
        home.engine.start()
        source = home.drop("DOC-WA0012.txt", bill("September 2026"))
        target = home.sorted / "Utilities" / "Electricity_Bill_September_2026.txt"
        assert wait_for(target.exists) and not source.exists()
        assert wait_for(lambda: home.results)

        ok, message = home.engine.undo(home.results[0].operation_id)
        assert ok, message
        time.sleep(2.5)  # long enough for the watcher to have picked it up again
        assert source.exists() and not target.exists()

        source.unlink()
        home.drop("DOC-WA0012.txt", bill("October 2026"))
        assert wait_for((home.sorted / "Utilities" / "Electricity_Bill_October_2026.txt").exists)

    def test_firefox_placeholder_then_rename(self, home):
        home.engine.start()
        final, part = home.downloads / "DOC-WA1.txt", home.downloads / "DOC-WA1.txt.part"
        final.touch()
        part.write_text(bill("July 2026"), encoding="utf-8")
        time.sleep(1.5)
        assert final.exists() and not home.results
        os.replace(part, final)
        assert wait_for((home.sorted / "Utilities" / "Electricity_Bill_July_2026.txt").exists)

    def test_stop_does_not_wait_for_an_unfinished_download(self, home):
        home.engine.start()
        (home.downloads / "big.txt.part").touch()
        home.drop("big.txt", "x")
        assert wait_for(lambda: home.engine._active)
        started = time.monotonic()
        home.engine.stop()
        assert wait_for(lambda: not any(t.name.startswith("sortsense") for t in threading.enumerate()), 3)
        assert time.monotonic() - started < 3

    def test_review_only_mode(self, home):
        home.engine.auto_organize = False
        proposal = home.run("DOC-WA1.txt", bill("May 2026"))
        assert proposal.status == PENDING and not proposal.needs_review

    def test_existing_files_can_be_organized_on_request(self, home):
        home.drop("DOC-WA1.txt", bill("May 2026"))
        assert home.engine.organize_existing() == 1
        assert wait_for((home.sorted / "Utilities" / "Electricity_Bill_May_2026.txt").exists)

    def test_stable_wait_respects_growth(self, tmp_path):
        path = tmp_path / "slow.txt"
        path.write_text("start")

        def grow():
            for _ in range(6):
                time.sleep(0.05)
                with path.open("a") as f:
                    f.write("more")
        writer = threading.Thread(target=grow)
        writer.start()
        assert wait_until_stable(path, checks=4, interval=0.05)
        assert not writer.is_alive()
        writer.join()


class TestSafety:
    def test_simultaneous_moves_never_overwrite(self, tmp_path):
        target = tmp_path / "out"
        target.mkdir()
        sources = []
        for i in range(40):
            (tmp_path / f"d{i}").mkdir()
            sources.append(tmp_path / f"d{i}" / "same.txt")
            sources[-1].write_text(str(i))
        with ThreadPoolExecutor(16) as pool:
            list(pool.map(lambda s: move_without_overwrite(s, target, "same.txt"), sources))
        assert sorted(int(p.read_text()) for p in target.iterdir()) == list(range(40))

    def test_cross_drive_move_and_failed_copy(self, tmp_path, monkeypatch):
        import errno
        def other_drive(*_):
            raise OSError(errno.EXDEV, "cross-device")
        monkeypatch.setattr("app.intent.executor.os.replace", other_drive)
        out = tmp_path / "out"
        out.mkdir()
        src = tmp_path / "a.txt"
        src.write_text("data")
        assert move_without_overwrite(src, out, "a.txt").read_text() == "data" and not src.exists()

        src.write_text("data2")
        def broken(*_):
            raise OSError("disk full")
        monkeypatch.setattr("app.intent.executor.shutil.copy2", broken)
        with pytest.raises(OSError):
            move_without_overwrite(src, out, "b.txt")
        assert src.read_text() == "data2" and not (out / "b.txt").exists()

    def test_move_is_reversed_when_history_cannot_be_saved(self, tmp_path, monkeypatch):
        history = HistoryManager(tmp_path / "h.json")
        def broken():
            raise OSError("disk full")
        monkeypatch.setattr(history, "save_history", broken)
        src = tmp_path / "a.txt"
        src.write_text("x")
        with pytest.raises(RuntimeError, match="history"):
            SafeFileExecutor(history).execute_move(src, tmp_path / "out", "b.txt")
        assert src.read_text() == "x" and list((tmp_path / "out").iterdir()) == []

    def test_symlinks_are_refused(self, tmp_path):
        secret = tmp_path / "secret.txt"
        secret.write_text("x")
        link = tmp_path / "link.txt"
        try:
            link.symlink_to(secret)
        except OSError:
            pytest.skip("symlinks not permitted")
        with pytest.raises(RuntimeError, match="symbolic link"):
            SafeFileExecutor(HistoryManager(tmp_path / "h.json")).execute_move(link, tmp_path / "out", "x.txt")
        assert secret.exists()

    def test_only_approved_plan_items_run(self, tmp_path):
        def item(name, status):
            (tmp_path / name).write_text(name)
            return OrganizationPlanItem(original_path=tmp_path / name, original_filename=name, detected_document_type="T",
                                        proposed_destination=tmp_path / "out", proposed_filename=name, confidence=1,
                                        explanation="", status=status)
        plan = OrganizationPlan(mode="hybrid", items=[item("yes.txt", PlanItemStatus.APPROVED),
                                                      item("no.txt", PlanItemStatus.PROPOSED)])
        executor = SafeFileExecutor(HistoryManager(tmp_path / "h.json"))
        assert executor.execute_plan(plan) == (1, 0, [])
        assert executor.execute_plan(plan) == (0, 0, [])  # running twice is harmless
        assert (tmp_path / "no.txt").exists()

    def test_unreadable_rules_and_history_are_kept(self, tmp_path):
        for manager, name in ((RuleManager, "rules.json"), (HistoryManager, "history.json")):
            (tmp_path / name).write_text("{ broken", encoding="utf-8")
            manager(tmp_path / name)
            assert (tmp_path / f"{name}.corrupt").read_text(encoding="utf-8") == "{ broken"


# ---------------------------------------------------------------------------
# 5. AI is strictly opt-in
# ---------------------------------------------------------------------------

class TestNoAIByDefault:
    def test_off_unless_enabled(self, monkeypatch):
        monkeypatch.delenv("SORTSENSE_ENABLE_AI", raising=False)
        assert Settings().enable_ai is False
        monkeypatch.setenv("SORTSENSE_ENABLE_AI", "true")
        assert Settings().enable_ai is True

    def test_never_contacted_when_disabled(self, home, monkeypatch):
        def forbidden(*_, **__):
            raise AssertionError("AI must not be contacted")
        monkeypatch.setattr("app.analyzer.urllib.request.urlopen", forbidden)
        monkeypatch.setattr("app.analyzer._make_client", forbidden)
        home.run("x1.txt", PLAIN)
        home.engine.add_instruction("Do something clever with my files that look important.")

    def test_enabled_ai_is_not_asked_when_the_offline_engine_is_sure(self, home, monkeypatch):
        asked = []
        monkeypatch.setattr("app.analyzer.OllamaServiceManager.is_available", classmethod(lambda cls, timeout=0.5: True))
        monkeypatch.setattr("app.analyzer.analyze_document", lambda d: asked.append(d.file_name) or 1 / 0)
        home.run("DOC-WA1.txt", bill("May 2026"))
        assert asked == []
        assert home.run("x1.txt", PLAIN).status == PENDING  # asked, failed, and nothing broke
        assert asked == ["x1.txt"]

    def test_app_runs_with_the_package_missing(self, tmp_path):
        """A fresh interpreter in which 'import ollama' and any network use would fail."""
        code = (
            "import sys, socket, pathlib\n"
            "sys.modules['ollama'] = None\n"
            "def no(*a, **k): raise AssertionError('network used')\n"
            "socket.create_connection = no\n"
            "from app.engine import SortSenseEngine\n"
            "root = pathlib.Path(sys.argv[1]); (root / 'D').mkdir()\n"
            "f = root / 'D' / 'DOC-WA1.txt'\n"
            "f.write_text('Electricity Bill\\nBill Month: May 2026\\nUnits consumed: 2\\nConsumer No: 5\\n')\n"
            "p = SortSenseEngine(base_dir=root / 'S', watch_dirs=[root / 'D'], folder_roots=[]).process(f, wait=False)\n"
            "print(p.status, p.executed_path.name)\n")
        env = {**os.environ, "PYTHONPATH": str(REPO), "SORTSENSE_RULES_FILE": str(tmp_path / "r.json"),
               "SORTSENSE_HISTORY_FILE": str(tmp_path / "h.json"),
               "SORTSENSE_STATE_FILE": str(tmp_path / "s.json"), "SORTSENSE_ENABLE_AI": ""}
        out = subprocess.run([sys.executable, "-c", code, str(tmp_path)], env=env, capture_output=True, text=True, timeout=60)
        assert out.stdout.split() == ["executed", "Electricity_Bill_May_2026.txt"], out.stderr
