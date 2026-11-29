import csv
import json

import pytest

from shadowcommentator.config import AppConfig, ConfigStore
from tools.benchmark import compare, summarize


def write_csv(path, rows, header=("MsBetweenPresents",)):
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(header)
        writer.writerows(rows)
    return path


def test_abc_uses_frame_times_and_reports_separate_costs(tmp_path):
    a = summarize(write_csv(tmp_path/"a.csv", [[10]]*100), "MsBetweenPresents")
    b = summarize(write_csv(tmp_path/"b.csv", [[12.5]]*100), "MsBetweenPresents")
    c = summarize(write_csv(tmp_path/"c.csv", [[20]]*100), "MsBetweenPresents")
    result = compare(a, b, c)
    assert result["average_fps_drop_percent"] == 20
    assert result["ai_average_fps_drop_vs_baseline_percent"] == 50
    assert result["ai_average_fps_drop_vs_overlay_percent"] == 37.5
    assert result["ai"]["one_percent_low_fps"] == 50


def test_one_percent_tail_rounds_up_and_rejects_nonfinite_rows(tmp_path):
    path = write_csv(tmp_path/"frames.csv", [[10]]*99 + [[20], [40], ["nan"], ["inf"], [0], [-1], ["broken"]])
    result = summarize(path, "MsBetweenPresents")
    assert result["frames"] == 101
    assert result["rejected_rows"] == 5
    assert result["one_percent_low_fps"] == pytest.approx(1000/30)


def test_multiple_game_streams_require_explicit_filter(tmp_path):
    path = write_csv(tmp_path/"frames.csv", [[10, "game.exe", 1, "0xa"], [20, "other.exe", 2, "0xb"]],
                     ("MsBetweenPresents", "Application", "ProcessID", "SwapChainAddress"))
    with pytest.raises(ValueError, match="多个"):
        summarize(path, "MsBetweenPresents")
    result = summarize(path, "MsBetweenPresents", process="game.exe", pid=1)
    assert result["average_fps"] == 100


def test_multiswapchain_same_game_also_requires_filter(tmp_path):
    path = write_csv(tmp_path/"frames.csv", [[10, 1, "a"], [20, 1, "b"]],
                     ("MsBetweenPresents", "ProcessID", "SwapChainAddress"))
    with pytest.raises(ValueError, match="swapchain"):
        summarize(path, "MsBetweenPresents")
    assert summarize(path, "MsBetweenPresents", swapchain="b")["average_fps"] == 50


def test_empty_missing_or_bad_csv_reports_useful_error(tmp_path):
    with pytest.raises(ValueError, match="缺少"):
        summarize(write_csv(tmp_path/"wrong.csv", [[1]], ("wrong",)), "MsBetweenPresents")
    with pytest.raises(ValueError, match="没有有效"):
        summarize(write_csv(tmp_path/"bad.csv", [["inf"]]), "MsBetweenPresents")


def test_exclusion_attestation_not_persisted_or_trusted(tmp_path):
    store = ConfigStore(tmp_path)
    store.save(AppConfig(capture_exclusion_verified=True, capture_backend="wgc"))
    raw = json.loads(store.path.read_text(encoding="utf-8"))
    assert "capture_exclusion_verified" not in raw
    assert not store.load().capture_exclusion_verified
    raw["capture_exclusion_verified"] = True
    store.path.write_text(json.dumps(raw), encoding="utf-8")
    assert not store.load().capture_exclusion_verified


def test_malformed_config_list_falls_back(tmp_path):
    store = ConfigStore(tmp_path)
    store.path.write_text("[]", encoding="utf-8")
    assert store.load() == AppConfig()
