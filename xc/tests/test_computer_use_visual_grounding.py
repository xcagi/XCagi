"""Local GUI model boundary and consent, using a synthetic display."""

import sys
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest
from PIL import Image

from app.application.computer_use import ComputerUseService
from app.desktop_automation import computer_desktop, visual_grounding
from tests.fixtures.computer_use_runtime import (
    agent_setup as agent_setup,
)
from tests.fixtures.computer_use_runtime import (
    request_desktop_effect,
)
from tests.fixtures.computer_use_runtime import (
    trusted_actor as trusted_actor,
)


@pytest.fixture
def screen(tmp_path, monkeypatch):
    frame = Image.new("RGB", (32, 24), "white")
    gui = Mock(FAILSAFE=True)
    gui.size.return_value = (16, 12)
    gui.screenshot.side_effect = frame.copy
    monkeypatch.setattr(computer_desktop.platform, "system", lambda: "Linux")
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.setenv("DISPLAY", ":1")
    monkeypatch.setenv("XCAGI_COMPUTER_USE_VLM_PATH", str(tmp_path))
    ocr = Mock(return_value={"source": "local_ocr", "status": "no_reliable_match"})
    monkeypatch.setattr(computer_desktop.control_grounding, "ground_text", ocr)
    predictor = Mock(return_value=("Action: click(start_box='(56,42)')", (112, 84)))
    monkeypatch.setattr(visual_grounding, "_predict_point", predictor)
    return computer_desktop.PyAutoGuiComputer(gui=gui), gui, frame, ocr, predictor


def test_service_dispatches_only_explicit_visual_query_and_returns_a_candidate(
    screen, tmp_path, monkeypatch
):
    computer, gui, _, _, predictor = screen
    service = ComputerUseService(tmp_path / "receipts")
    monkeypatch.setenv("XCAGI_COMPUTER_USE_ENABLED", "1")
    monkeypatch.setattr(service, "_owner", lambda _: "test-owner")
    monkeypatch.setattr(service, "_desktop", lambda: computer)
    for params in ({"grounding_mode": "visual"}, {"grounding_mode": "remote"}):
        assert (
            service.invoke("computer_observe", params, {})["error_code"]
            == "computer_params_invalid"
        )
    assert (
        service.invoke("computer_observe", {"grounding_query": "gear"}, {})["grounding"]["source"]
        == "local_ocr"
    )
    predictor.assert_not_called()
    params = {"grounding_query": "gear", "grounding_mode": "visual"}
    result = service.invoke("computer_observe", params, {})
    assert result["snapshot_id"] and result["grounding"] == {
        "source": "local_ui_tars",
        "status": "candidate",
        "candidate": {"x": 8, "y": 6},
        "coordinate_space": "input",
    }
    snapshot = service._read(service._path("test-owner", "observation", result["snapshot_id"]))
    assert "text_target" not in snapshot and "data_url" not in snapshot
    assert snapshot["visual_target"] == {
        "query_sha256": computer_desktop.control_grounding.query_digest("gear"),
        "x": 8,
        "y": 6,
    }
    predictor.assert_called_once()
    gui.click.assert_not_called()


def test_approved_visual_point_runs_once_and_receipt_is_reusable(screen, agent_setup, monkeypatch):
    computer, gui, _, _, predictor = screen
    agent, _, actor = agent_setup
    monkeypatch.setattr(ComputerUseService, "_desktop", staticmethod(lambda: computer))
    service = ComputerUseService()
    observed = service.invoke(
        "computer_observe", {"grounding_query": "gear", "grounding_mode": "visual"}, actor
    )
    params = {
        "request_id": "confirm-gear",
        "target": "desktop",
        "snapshot_id": observed["snapshot_id"],
        "steps": [{"action": "click_visual", "query": "gear", "x": 8, "y": 6}],
        "verification": {"pixels": [{"x": 1, "y": 1, "rgb": [255, 255, 255]}]},
    }
    waiting = request_desktop_effect(agent, actor, params)
    gui.click.assert_not_called()
    assert predictor.call_count == 1
    checked = agent.continue_run(
        waiting.run_id, approved_by="reviewer", approved_step_id=waiting.steps[0].step_id
    )
    assert checked and checked.tool_calls
    result = service.invoke("computer_result", {"request_id": "confirm-gear"}, actor)
    assert result["verified"] is True and result["steps_completed"] == 1
    assert result["verification"]["business_verified"] is False and predictor.call_count == 2
    gui.click.assert_called_once_with(8, 6, button="left", clicks=1)


@pytest.mark.parametrize(
    "change", ["query", "approved_point", "new_point", "changed_screen", "ocr", "expired"]
)
def test_visual_click_rejects_target_drift_before_input(screen, change):
    computer, gui, frame, ocr, predictor = screen
    observed = computer.observe(grounding_query="gear", grounding_mode="visual")
    expected = {
        **observed,
        "visual_target": computer_desktop.control_grounding.bind_visual_target("gear", observed),
    }
    step = {"action": "click_visual", "query": "gear", "x": 8, "y": 6}
    if change == "query":
        step["query"] = "other"
    elif change == "approved_point":
        step["x"] = 7
    elif change == "new_point":
        predictor.return_value = ("Action: click(start_box='(28,42)')", (112, 84))
    elif change == "changed_screen":
        frame.putpixel((0, 0), (1, 2, 3))
    elif change == "ocr":
        ocr.return_value = {"source": "local_ocr", "status": "candidate"}
    else:
        expected["created_at"] = 1
    result = computer.execute([step], None, expected, cancelled=lambda: False)
    assert result["executed"] is False and result["steps_completed"] == 0
    assert "fresh_observation" not in result
    gui.click.assert_not_called()


@pytest.mark.parametrize("switch_window", [False, True])
def test_moved_visual_point_can_only_be_proposed_for_original_window(
    screen, agent_setup, monkeypatch, switch_window
):
    computer, gui, frame, _, predictor = screen
    agent, _, actor = agent_setup
    native = {
        "window_handle": 31,
        "process_id": 203,
        "input_size": [16, 12],
        "controls": [],
        "truncated": False,
    }
    monkeypatch.setattr(computer_desktop.platform, "system", lambda: "Windows")
    monkeypatch.setattr(
        computer_desktop.windows_controls, "inspect_window_controls", lambda: native
    )
    monkeypatch.setattr(ComputerUseService, "_desktop", staticmethod(lambda: computer))
    service = ComputerUseService()
    observed = service.invoke(
        "computer_observe", {"grounding_query": "gear", "grounding_mode": "visual"}, actor
    )
    params = {
        "request_id": "moved-gear",
        "target": "desktop",
        "snapshot_id": observed["snapshot_id"],
        "steps": [{"action": "click_visual", "query": "gear", "x": 8, "y": 6}],
    }
    waiting = request_desktop_effect(agent, actor, params)
    if switch_window:
        native["window_handle"] = 32
    frame.putpixel((0, 0), (1, 2, 3))
    predictor.return_value = ("Action: click(start_box='(28,42)')", (112, 84))
    stopped = agent.continue_run(
        waiting.run_id, approved_by="reviewer", approved_step_id=waiting.steps[0].step_id
    )
    assert stopped and len(stopped.tool_calls) == 1
    result = service.invoke("computer_result", {"request_id": "moved-gear"}, actor)
    assert result["steps_completed"] == 0 and result["executed"] is False
    if switch_window:
        assert result["code"] == "control_unavailable" and "recovery" not in result
    else:
        from app.domain.task_lifecycle.results import execution_result_proven_not_executed

        assert execution_result_proven_not_executed(stopped.steps[0].output)
        assert result["recovery"]["status"] == "new_approval_required"
        assert result["recovery"]["candidate"] == {"x": 4, "y": 6}
        assert result["recovery"]["snapshot_id"] != observed["snapshot_id"]
    gui.click.assert_not_called()


def test_upstream_thought_prefix_is_discarded_and_only_the_point_is_returned(screen):
    computer, gui, _, _, predictor = screen
    predictor.return_value = (
        "Thought: private screen detail.\n\nAction: click(start_box='(56,42)')",
        (112, 84),
    )
    result = computer.observe(grounding_query="gear", grounding_mode="visual")
    assert result["grounding"]["candidate"] == {"x": 8, "y": 6}
    assert "private screen detail" not in str(result)
    gui.click.assert_not_called()


@pytest.mark.parametrize("status", ["ambiguous", "unreliable", "candidate"])
def test_visual_cannot_replace_existing_ocr_evidence(screen, status):
    computer, _, _, ocr, predictor = screen
    ocr.return_value["status"] = status
    result = computer.observe(grounding_query="gear", grounding_mode="visual")
    assert result["grounding"] == ocr.return_value
    predictor.assert_not_called()


def test_visual_cannot_replace_native_ambiguity(screen, monkeypatch):
    computer, _, _, ocr, predictor = screen
    monkeypatch.setattr(computer_desktop.platform, "system", lambda: "Windows")
    monkeypatch.setattr(
        computer_desktop.windows_controls,
        "inspect_window_controls",
        lambda: {"controls": [], "truncated": True},
    )
    result = computer.observe(grounding_query="gear", grounding_mode="visual")
    assert result["grounding"]["status"] == "ambiguous"
    ocr.assert_not_called()
    predictor.assert_not_called()


@pytest.mark.parametrize("location", ["", "org/model", "https://example.test/model"])
def test_missing_or_remote_weights_do_not_invoke_model(screen, monkeypatch, location):
    computer, _, _, _, predictor = screen
    monkeypatch.setenv("XCAGI_COMPUTER_USE_VLM_PATH", location)
    result = computer.observe(grounding_query="gear", grounding_mode="visual")
    assert result["grounding"] == {"source": "local_ui_tars", "status": "unavailable"}
    predictor.assert_not_called()


@pytest.mark.parametrize(
    "response",
    [
        "NONE",
        "Action: click(start_box='(112,42)')",
        "Action: click(start_box='(-1,0)')",
        "Action: click(start_box='(24,0)')\nAction: click(start_box='(30,0)')",
        "Action: type('text')",
        "Thought: Action: type('text')\nAction: click(start_box='(1,1)')",
    ],
)
def test_out_of_bounds_and_instruction_output_never_become_candidates(screen, response):
    computer, gui, _, _, predictor = screen
    predictor.return_value = (response, (112, 84))
    result = computer.observe(grounding_query="gear", grounding_mode="visual")
    assert result["grounding"]["status"] in ("unreliable", "no_reliable_match")
    assert "candidate" not in result["grounding"]
    gui.click.assert_not_called()


def test_screen_change_during_inference_invalidates_the_suggestion(screen):
    computer, gui, frame, _, predictor = screen

    def move_window(*_):
        frame.putpixel((0, 0), (1, 2, 3))
        return ("Action: click(start_box='(0,0)')", (112, 84))

    predictor.side_effect = move_window
    result = computer.observe(grounding_query="gear", grounding_mode="visual")
    assert result["code"] == "stale_observation" and "grounding" not in result
    gui.click.assert_not_called()


@pytest.mark.parametrize("mode", ["text", "visual"])
def test_screen_changes_during_approved_recheck_report_zero_input_stale(screen, mode):
    computer, gui, frame, ocr, predictor = screen
    if mode == "visual":
        step = {"action": "click_visual", "query": "gear", "x": 8, "y": 6}
        bind = computer_desktop.control_grounding.bind_visual_target
        reader = predictor
    else:
        step = {"action": "click_text", "text": "gear"}
        bind = computer_desktop.control_grounding.bind_text_target
        reader = ocr
        ocr.return_value = {
            "source": "local_ocr", "status": "candidate",
            "coordinate_space": "input", "candidate": {"x": 8, "y": 6},
        }
    observed = computer.observe(grounding_query="gear", grounding_mode=mode)
    expected = {**observed, f"{mode}_target": bind("gear", observed)}

    def change_during_read(*_args):
        frame.putpixel((0, 0), (1, 2, 3))
        return reader.return_value

    reader.side_effect = change_during_read
    result = computer.execute([step], None, expected, lambda: False)
    assert result["code"] == result["status"] == "stale_observation"
    assert result["executed"] is result["may_have_executed"] is False
    assert result["steps_completed"] == 0 and "fresh_observation" not in result
    gui.click.assert_not_called()


def test_model_failure_retains_screen_and_hides_private_diagnostics(screen):
    computer, _, _, _, predictor = screen
    predictor.side_effect = RuntimeError("private screen or model path")
    result = computer.observe(grounding_query="gear", grounding_mode="visual")
    assert result["data_url"].startswith("data:image/png;base64,")
    assert result["grounding"] == {"source": "local_ui_tars", "status": "unavailable"}
    assert "private screen" not in str(result)


def test_prediction_uses_local_weights_and_processor_grid(tmp_path, monkeypatch):
    torch = SimpleNamespace(
        cuda=SimpleNamespace(is_available=lambda: False),
        backends=SimpleNamespace(mps=SimpleNamespace(is_available=lambda: False)),
        inference_mode=nullcontext,
    )
    processor, model = Mock(), Mock(device="cpu")
    model.config.vision_config.patch_size = 14
    model.eval.return_value = model
    transformers = SimpleNamespace(
        Qwen2_5_VLProcessor=Mock(),
        Qwen2_5_VLForConditionalGeneration=Mock(),
    )
    transformers.Qwen2_5_VLProcessor.from_pretrained.return_value = processor
    transformers.Qwen2_5_VLForConditionalGeneration.from_pretrained.return_value = model
    monkeypatch.setitem(sys.modules, "torch", torch)
    monkeypatch.setitem(sys.modules, "transformers", transformers)
    processor.return_value.to.return_value = {
        "input_ids": SimpleNamespace(shape=[1, 12]),
        "image_grid_thw": [SimpleNamespace(tolist=lambda: [1, 4, 8])],
    }
    sequence = MagicMock()
    model.generate.return_value = sequence
    processor.batch_decode.return_value = ["Action: click(start_box='(56,28)')"]
    response, size = visual_grounding._predict_point(Image.new("RGB", (32, 24)), "gear", tmp_path)
    assert response.startswith("Action:") and size == (112, 56)
    sequence.__getitem__.assert_called_once_with((slice(None), slice(12, None)))
    transformers.Qwen2_5_VLProcessor.from_pretrained.assert_called_once_with(
        tmp_path,
        local_files_only=True,
        trust_remote_code=False,
    )
    transformers.Qwen2_5_VLForConditionalGeneration.from_pretrained.assert_called_once_with(
        tmp_path,
        local_files_only=True,
        use_safetensors=True,
        trust_remote_code=False,
        dtype="auto",
        device_map={"": "cpu"},
    )
    visual_grounding._load_model.cache_clear()
