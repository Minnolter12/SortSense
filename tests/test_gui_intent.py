"""
Unit tests for SortSense GUI intent and preview integration.
"""

from pathlib import Path
from unittest.mock import MagicMock, patch
import pytest

from app.intent.models import (
    OrganizationMode,
    OrganizationPlan,
    OrganizationPlanItem,
    OrganizationRule,
    PlanItemStatus,
    RuleCondition,
    RuleDestination,
)


class TestGuiIntentLogic:
    def test_gui_mode_mapping(self):
        from app.gui import SortSenseApp
        with patch.object(SortSenseApp, "__init__", lambda self: None):
            app = SortSenseApp()
            app._intent_mode_var = MagicMock()

            app._intent_mode_var.get.return_value = "AI-Directed"
            assert app._get_current_mode() == OrganizationMode.AI_DIRECTED

            app._intent_mode_var.get.return_value = "Manual Destination"
            assert app._get_current_mode() == OrganizationMode.MANUAL_DESTINATION

            app._intent_mode_var.get.return_value = "Hybrid"
            assert app._get_current_mode() == OrganizationMode.HYBRID

    def test_gui_plan_item_approval_and_rejection(self, tmp_path):
        from app.gui import SortSenseApp
        with patch.object(SortSenseApp, "__init__", lambda self: None):
            app = SortSenseApp()
            app._refresh_preview_list = MagicMock()

            item = OrganizationPlanItem(
                original_path=tmp_path / "exam.pdf",
                original_filename="exam.pdf",
                detected_document_type="Exam",
                proposed_destination=tmp_path / "Sorted",
                proposed_filename="exam.pdf",
                confidence=0.9,
                explanation="Match",
                status=PlanItemStatus.PROPOSED,
            )
            app._current_plan = OrganizationPlan(mode=OrganizationMode.HYBRID, items=[item])

            app._approve_plan_item(item)
            assert item.status == PlanItemStatus.APPROVED

            app._reject_plan_item(item)
            assert item.status == PlanItemStatus.REJECTED

            app._approve_all_plan_items()
            assert item.status == PlanItemStatus.APPROVED

    def test_gui_clear_plan(self, tmp_path):
        from app.gui import SortSenseApp
        with patch.object(SortSenseApp, "__init__", lambda self: None):
            app = SortSenseApp()
            app._refresh_preview_list = MagicMock()
            app._current_plan = OrganizationPlan(mode=OrganizationMode.HYBRID)

            app._clear_plan()
            assert app._current_plan is None


class TestReviewFeedback:
    """Every click on the Review Queue must be answered there, not only in the Activity Log."""

    @staticmethod
    def _app(tmp_path, **proposal):
        from app.gui import SortSenseApp
        from app.proposals import Proposal, ProposalManager

        with patch.object(SortSenseApp, "__init__", lambda self: None):
            app = SortSenseApp()
        for name in ("_review_status", "_log_raw", "_update_counters", "_refresh_review_queue"):
            setattr(app, name, MagicMock())
        app._name_entries = {}
        app.proposals = ProposalManager()
        fields = {"destination_dir": None, **proposal}
        p = Proposal(tmp_path / "a.txt", "a.txt", "a.txt", "Unclassified", confidence=0.2, **fields)
        app.proposals.add(p)
        return app, p

    @staticmethod
    def _shown(app):
        return app._review_status.configure.call_args.kwargs["text"]

    def test_approving_without_a_folder_says_why(self, tmp_path):
        app, p = self._app(tmp_path)
        app._approve_proposal(p.id)
        assert p.status == "pending"
        assert "destination folder" in self._shown(app)

    def test_approving_with_a_folder_is_confirmed(self, tmp_path):
        app, p = self._app(tmp_path, destination_dir=tmp_path / "Notes")
        app._approve_proposal(p.id)
        assert p.status == "approved"
        assert "Approved a.txt" in self._shown(app)

    def test_unusable_name_is_not_approved(self, tmp_path):
        app, p = self._app(tmp_path, destination_dir=tmp_path / "Notes")
        app._name_entries = {p.id: MagicMock()}
        app.proposals.set_name = MagicMock(side_effect=ValueError("bad name"))
        app._approve_proposal(p.id)
        assert p.status == "pending"
        assert "Name not accepted" in self._shown(app)

    def test_approve_all_reports_files_without_a_folder(self, tmp_path):
        app, _ = self._app(tmp_path)
        app._approve_all_proposals()
        assert "1 still need a folder" in self._shown(app)

    def test_moving_with_nothing_approved_says_so(self, tmp_path):
        app, _ = self._app(tmp_path)
        app._execute_approved_proposals()
        assert "Nothing is approved" in self._shown(app)


def test_every_palette_colour_has_light_and_dark():
    from app import ui_kit

    palette = {k: v for k, v in vars(ui_kit).items() if k.startswith("COLOR_")}
    assert palette and all(isinstance(v, tuple) and len(v) == 2 for v in palette.values())


def test_every_icon_draws_something():
    from app import ui_kit

    for name in ui_kit._ICONS:
        assert ui_kit._draw(name, "#000000", 16).getbbox(), name


@pytest.mark.parametrize("evidence, shown", [
    (["Looks like Agreement: party"], "Looks like an agreement"),
    (["Looks like Lecture Notes: notes"], "Looks like lecture notes"),
    (["Matched saved rule 'Bills'"], "Matched saved rule 'Bills'"),
    ([], ""),
])
def test_evidence_is_readable(evidence, shown):
    from app.gui import _looks_like

    assert _looks_like(evidence) == shown


def test_history_time_is_local_and_survives_bad_data():
    from app.gui import _local_time

    assert _local_time("2026-12-26T11:09:28+00:00").tzinfo is not None
    assert _local_time("not a date") is None
