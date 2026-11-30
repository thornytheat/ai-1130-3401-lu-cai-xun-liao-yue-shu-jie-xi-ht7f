from copy import deepcopy
import json

import pytest

from alloy_query.cli import main
from alloy_query.cut_plan.contracts import StageInputError
from alloy_query.cut_plan.service import execute, inspect, plan, schema
from alloy_query.receipt import verify
from conftest import value_at


DOCUMENT = {
    "order": "SO-2041",
    "grade": "6063",
    "temper": "T5",
    "shape": "square",
    "kerf_mm": 3,
    "segments": [
        {"ref": "A", "mm": 2500.5},
        {"ref": "B", "mm": 2400},
        {"ref": "C", "mm": 1500},
        {"ref": "D", "mm": 800},
    ],
    "mill_stock": [
        {"sku": "SQ-07", "grade": "6063", "temper": "T5", "shape": "square", "mm": 6000},
        {"sku": "SQ-08", "grade": "6063", "temper": "T6", "shape": "square", "mm": 6000},
        {"sku": "SQ-09", "grade": "6063", "temper": "T5", "shape": "square", "mm": 2300},
        {"sku": "RD-01", "grade": "6063", "temper": "T5", "shape": "round", "mm": 6000},
    ],
}


@pytest.fixture
def inputs():
    return deepcopy(DOCUMENT)


def stock_row(sku, mm, grade="6063", temper="T5", shape="square"):
    return {"sku": sku, "grade": grade, "temper": temper, "shape": shape, "mm": mm}


def test_whole_order_plan_packs_segments_onto_shared_stock(inputs):
    data = execute(inputs)
    assert data["status"] == "ready"
    first, second = data["prep_list"]
    assert first["sku"] == "SQ-07"
    assert [cut["ref"] for cut in first["cuts"]] == ["A", "B", "D"]
    assert first["used_mm"] == "5709.5"
    assert first["trim_mm"] == "290.5"
    assert second["sku"] == "SQ-09"
    assert [cut["ref"] for cut in second["cuts"]] == ["C"]
    recorded = inspect(inputs)
    assert recorded["data"] == data
    assert recorded["observations"]["ready"] is True
    assert recorded["observations"]["bars_used"] == 2


def test_unsuitable_stock_is_screened_with_reasons(inputs):
    data = execute(inputs)
    assert {row["sku"] for row in data["prep_list"]} == {"SQ-07", "SQ-09"}
    screened = {row["sku"]: row["reason"] for row in data["screened"]}
    assert screened == {"SQ-08": "grade-temper-mismatch", "RD-01": "profile-mismatch"}


def test_every_segment_consumes_one_kerf_cut(inputs):
    inputs["segments"] = [{"ref": "A", "mm": 1000}, {"ref": "B", "mm": 1000}]
    inputs["mill_stock"] = [stock_row("S1", 2005)]
    data = execute(inputs)
    assert data["status"] == "short"
    inputs["mill_stock"] = [stock_row("S1", 2006)]
    data = execute(inputs)
    assert data["status"] == "ready"
    assert data["prep_list"][0]["used_mm"] == "2006"
    assert data["prep_list"][0]["trim_mm"] == "0"


@pytest.mark.parametrize(
    "segments,stock_mm,kerf,expected",
    [
        # 0.2 + 0.1 恰为 0.3：浮点会得到 0.30000000000000004 而误杀，必须精确放行
        ([0.2], 0.3, 0.1, "ready"),
        # 超长 0.01 的组合不得因舍入被放过
        ([0.21], 0.3, 0.1, "short"),
        ([1.15, 1.25], 2.6, 0.1, "ready"),
        ([1.15, 1.25], 2.59, 0.1, "short"),
        ([0.1, 0.1, 0.1], 0.45, 0.05, "ready"),
        ([0.1, 0.1, 0.1], 0.44, 0.05, "short"),
    ],
)
def test_decimal_lengths_and_kerf_are_reconciled_exactly(
    inputs, segments, stock_mm, kerf, expected
):
    inputs["segments"] = [
        {"ref": f"R{index}", "mm": mm} for index, mm in enumerate(segments)
    ]
    inputs["mill_stock"] = [stock_row("K1", stock_mm)]
    inputs["kerf_mm"] = kerf
    data = execute(inputs)
    assert data["status"] == expected
    if expected == "ready":
        assert not data["shortages"]
    else:
        assert data["shortages"]


def test_decimal_input_accepts_int_float_and_string_lengths(inputs):
    inputs["segments"] = [{"ref": "A", "mm": "2500.50"}]
    inputs["mill_stock"] = [stock_row("S1", 2504)]
    inputs["kerf_mm"] = "3.0"
    data = execute(inputs)
    assert data["status"] == "ready"
    assert data["prep_list"][0]["cuts"][0]["mm"] == "2500.5"
    assert data["prep_list"][0]["used_mm"] == "2503.5"


def test_cut_log_satisfies_segments_and_reduces_available_stock(inputs):
    inputs["segments"] = [{"ref": "A", "mm": 2000}, {"ref": "B", "mm": 2994}]
    inputs["mill_stock"] = [stock_row("S1", 5000)]
    inputs["cut_log"] = [{"ref": "A", "sku": "S1", "mm": 2000}]
    data = execute(inputs)
    assert data["status"] == "ready"
    assert data["already_cut"] == [{"ref": "A", "sku": "S1", "mm": "2000"}]
    assert data["prep_list"][0]["trim_mm"] == "0"
    # 已切 2000+3 后只剩 2997；B 若再长 1 毫米就备不齐
    inputs["segments"][1]["mm"] = 2995
    assert execute(inputs)["status"] == "short"


def test_cut_material_is_never_returned_to_stock(inputs):
    # 修单删掉了已切的 A：切下的 400+2 不得退回库存，B 仍只能用剩余 598
    inputs["segments"] = [{"ref": "B", "mm": 597}]
    inputs["mill_stock"] = [stock_row("S1", 1000)]
    inputs["cut_log"] = [{"ref": "A", "sku": "S1", "mm": 400}]
    inputs["kerf_mm"] = 2
    data = execute(inputs)
    assert data["status"] == "short"
    assert data["waste"] == [
        {"ref": "A", "sku": "S1", "mm": "400", "reason": "segment-removed"}
    ]


def test_undersized_cut_becomes_waste_and_segment_is_replanned(inputs):
    inputs["segments"] = [{"ref": "A", "mm": 2600}]
    inputs["mill_stock"] = [stock_row("S1", 6000), stock_row("S2", 3000)]
    inputs["cut_log"] = [{"ref": "A", "sku": "S1", "mm": 2500}]
    data = execute(inputs)
    assert data["status"] == "ready"
    assert data["waste"][0]["reason"] == "undersized-cut"
    assert data["prep_list"][0]["sku"] == "S2"


def test_longer_cut_still_satisfies_a_shrunk_segment(inputs):
    # 段由 2600 改为 2500，车间已按 2600 下锯：切料可用，账面按实切 2600+3 扣减
    inputs["segments"] = [{"ref": "A", "mm": 2500}, {"ref": "B", "mm": 894}]
    inputs["mill_stock"] = [stock_row("S1", 3500)]
    inputs["cut_log"] = [{"ref": "A", "sku": "S1", "mm": 2600}]
    data = execute(inputs)
    assert data["status"] == "ready"
    assert data["already_cut"] == [{"ref": "A", "sku": "S1", "mm": "2600"}]
    assert data["prep_list"][0]["trim_mm"] == "0"


def test_cut_from_other_stock_releases_the_old_reservation(inputs):
    inputs["segments"] = [{"ref": "A", "mm": 1000}]
    inputs["mill_stock"] = [stock_row("S1", 2000), stock_row("S2", 3000)]
    inputs["prior_plan"] = [{"ref": "A", "sku": "S1"}]
    inputs["cut_log"] = [{"ref": "A", "sku": "S2", "mm": 1000}]
    data = execute(inputs)
    assert data["status"] == "ready"
    assert data["kept_reservations"] == []
    assert data["released_reservations"] == [
        {"ref": "A", "sku": "S1", "reason": "cut-elsewhere"}
    ]


def test_cut_log_exceeding_book_stock_is_rejected(inputs):
    inputs["segments"] = [{"ref": "A", "mm": 100}]
    inputs["mill_stock"] = [stock_row("S1", 1000)]
    inputs["cut_log"] = [
        {"ref": "A", "sku": "S1", "mm": 700},
        {"ref": "B", "sku": "S1", "mm": 400},
    ]
    with pytest.raises(StageInputError) as invalid:
        execute(inputs)
    assert invalid.value.stage == "cut_plan"
    assert "下锯记录超出库存料长" in invalid.value.fields[0]["detail"]


def test_cut_log_must_reference_book_stock(inputs):
    inputs["cut_log"] = [{"ref": "A", "sku": "GHOST", "mm": 100}]
    with pytest.raises(StageInputError) as invalid:
        execute(inputs)
    assert invalid.value.stage == "cut_plan"
    assert any("下锯记录" in issue.get("detail", "") for issue in invalid.value.fields)


def test_old_reservations_are_kept_when_still_usable(inputs):
    inputs["prior_plan"] = [
        {"ref": "A", "sku": "SQ-07"},
        {"ref": "C", "sku": "SQ-09"},
    ]
    data = execute(inputs)
    assert data["status"] == "ready"
    assert data["kept_reservations"] == [
        {"ref": "A", "sku": "SQ-07"},
        {"ref": "C", "sku": "SQ-09"},
    ]
    assert data["released_reservations"] == []


def test_preservation_outranks_trim_but_never_coverage(inputs):
    # S1/S2 都能独吞 A+B；旧预留 A->S1、B->S2 时，保住两个预留优先于省料
    inputs["segments"] = [{"ref": "A", "mm": 1000}, {"ref": "B", "mm": 1000}]
    inputs["mill_stock"] = [stock_row("S1", 2100), stock_row("S2", 2100)]
    inputs["kerf_mm"] = 2
    inputs["prior_plan"] = [{"ref": "A", "sku": "S1"}, {"ref": "B", "sku": "S2"}]
    data = execute(inputs)
    assert len(data["kept_reservations"]) == 2
    assert len(data["prep_list"]) == 2
    # 库存更新抽走 S2 后，S1 一根备得齐整单：必须放弃 B 的旧预留而不是缺料
    inputs["mill_stock"] = [stock_row("S1", 2100)]
    data = execute(inputs)
    assert data["status"] == "ready"
    assert len(data["prep_list"]) == 1
    assert data["kept_reservations"] == [{"ref": "A", "sku": "S1"}]
    assert data["released_reservations"] == [
        {"ref": "B", "sku": "S2", "reason": "sku-unavailable"}
    ]


def test_reservation_for_a_removed_segment_is_released(inputs):
    inputs["segments"] = [{"ref": "A", "mm": 1000}]
    inputs["mill_stock"] = [stock_row("S1", 2000)]
    inputs["prior_plan"] = [{"ref": "A", "sku": "S1"}, {"ref": "Z", "sku": "S1"}]
    data = execute(inputs)
    assert data["kept_reservations"] == [{"ref": "A", "sku": "S1"}]
    assert data["released_reservations"] == [
        {"ref": "Z", "sku": "S1", "reason": "segment-removed"}
    ]


def test_amendment_reconciles_cut_log_prior_plan_and_new_stock(inputs):
    inputs["segments"] = [
        {"ref": "A", "mm": 2500.5},
        {"ref": "B", "mm": 2400},
        {"ref": "C", "mm": 1600},
        {"ref": "E", "mm": 950},
    ]
    inputs["mill_stock"][2]["mm"] = 2600
    inputs["prior_plan"] = [
        {"ref": "A", "sku": "SQ-07"},
        {"ref": "B", "sku": "SQ-07"},
        {"ref": "C", "sku": "SQ-09"},
        {"ref": "D", "sku": "SQ-07"},
    ]
    inputs["cut_log"] = [
        {"ref": "A", "sku": "SQ-07", "mm": 2500.5},
        {"ref": "B", "sku": "SQ-07", "mm": 2400},
        {"ref": "D", "sku": "SQ-07", "mm": 800},
    ]
    data = execute(inputs)
    assert data["status"] == "ready"
    assert [row["ref"] for row in data["already_cut"]] == ["A", "B"]
    assert [row["ref"] for row in data["kept_reservations"]] == ["A", "B", "C"]
    assert data["released_reservations"] == [
        {"ref": "D", "sku": "SQ-07", "reason": "segment-removed"}
    ]
    assert data["waste"] == [
        {"ref": "D", "sku": "SQ-07", "mm": "800", "reason": "segment-removed"}
    ]
    assert data["prep_list"] == [
        {
            "sku": "SQ-09",
            "cuts": [{"ref": "C", "mm": "1600"}, {"ref": "E", "mm": "950"}],
            "used_mm": "2556",
            "trim_mm": "44",
        }
    ]


def test_shortage_lists_every_uncovered_segment(inputs):
    inputs["segments"] = [
        {"ref": "A", "mm": 5000},
        {"ref": "B", "mm": 5000},
        {"ref": "C", "mm": 5000},
    ]
    inputs["mill_stock"] = [stock_row("S1", 6000), stock_row("S2", 6000)]
    data = execute(inputs)
    assert data["status"] == "short"
    assert len(data["shortages"]) == 1
    assert len(data["prep_list"]) == 2
    recorded = inspect(inputs)
    assert recorded["observations"]["short_segments"] == 1


def test_missing_segments_is_a_contract_failure(inputs):
    inputs.pop("segments")
    with pytest.raises(StageInputError) as invalid:
        execute(inputs)
    assert invalid.value.stage == "cut_plan"
    assert invalid.value.fields == [{"field": "segments", "kind": "missing"}]
    assert "segments" in schema()["required"]


@pytest.mark.parametrize(
    "change,match",
    [
        ({"kerf_mm": -1}, "锯缝不得为负"),
        ({"segments": []}, "整单至少包含一段需求"),
        (
            {"segments": [{"ref": "A", "mm": 100}, {"ref": "A", "mm": 200}]},
            "段号应唯一",
        ),
        ({"segments": [{"ref": "A", "mm": 0}]}, "分段长度须为正"),
        ({"grade": "63A5"}, "牌号应为四位数字"),
        ({"cut_log": [{"ref": "A", "sku": "SQ-07", "mm": "abc"}]}, "无法解析长度数值"),
    ],
)
def test_invalid_documents_are_rejected_with_business_detail(inputs, change, match):
    inputs.update(change)
    with pytest.raises(StageInputError) as invalid:
        execute(inputs)
    assert invalid.value.stage == "cut_plan"
    assert any(match in issue.get("detail", "") for issue in invalid.value.fields)


def test_reinspection_preserves_the_original_document(inputs):
    original = deepcopy(inputs)
    first = inspect(inputs)
    reordered = dict(reversed(tuple(inputs.items())))
    second = inspect({**reordered, "unrelated_document_reference": "R-extern"})
    assert first == second
    assert inputs == original
    assert len(first["input_sha256"]) == 64
    assert len(first["output_sha256"]) == 64


def test_result_edits_do_not_contaminate_a_second_review(inputs):
    prior = inspect(inputs)
    expected = deepcopy(prior)
    prior["data"].clear()
    prior["observations"].clear()
    assert inspect(inputs) == expected
    assert set(expected["inputs"]) == inputs.keys()


def test_plan_receipt_is_sealed_and_verifiable(inputs):
    receipt = plan(inputs)
    assert receipt["completed"] is True
    assert receipt["stage_count"] == 1
    assert receipt["result"]["status"] == "ready"
    confirmation = verify(receipt, inputs)
    assert confirmation["valid"] is True
    assert confirmation["source_checked"] is True
    again = plan(dict(reversed(tuple(inputs.items()))))
    assert again["receipt_sha256"] == receipt["receipt_sha256"]


def test_plan_receipt_detects_tampering(inputs):
    receipt = plan(inputs)
    receipt["stages"][0]["data"]["status"] = "short"
    explanation = verify(receipt, inputs)
    assert explanation["valid"] is False
    assert explanation["damaged_stages"] == ["cut_plan"]


def test_value_at_helper_reads_nested_plan(inputs):
    data = execute(inputs)
    assert value_at(data, "prep_list.0.sku") == "SQ-07"
    assert value_at(data, "prep_list.0.cuts.0.ref") == "A"


def test_cut_plan_api_serves_schema_scenarios_plan_and_inspect(client, inputs):
    schema_reply = client.get("/api/cut_plan/schema")
    assert schema_reply.status_code == 200
    assert schema_reply.json()["stage"] == "cut_plan"
    assert set(schema_reply.json()["required"]) <= inputs.keys()

    scenario = client.get("/api/cut_plan/scenarios/amendment")
    assert scenario.status_code == 200
    values = scenario.json()["values"]
    assert values["cut_log"] and values["prior_plan"]

    planned = client.post("/api/cut_plan/plan", json=values)
    assert planned.status_code == 200
    receipt = planned.json()
    assert receipt["completed"] is True
    assert receipt["result"]["status"] == "ready"
    assert receipt["result"]["already_cut"]

    inspection = client.post("/api/cut_plan/inspect", json=values)
    assert inspection.status_code == 200
    assert inspection.json()["data"] == receipt["result"]

    confirmation = client.post(
        "/api/verify", json={"receipt": receipt, "source": values}
    )
    assert confirmation.status_code == 200
    assert confirmation.json()["valid"] is True


def test_cut_plan_api_rejects_invalid_document_with_structured_error(client):
    response = client.post("/api/cut_plan/plan", json={"order": "SO-1"})
    assert response.status_code == 422
    problem = response.json()["detail"]
    assert problem["code"] == "STAGE_INPUT_REJECTED"
    assert problem["stage"] == "cut_plan"
    assert problem["fields"]


def test_plan_cuts_cli_reads_stdin_and_matches_the_service(inputs, monkeypatch, capsys):
    import io

    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(inputs)))
    status = main(["plan-cuts", "--input", "-"])
    captured = capsys.readouterr()
    assert status == 0
    assert captured.err == ""
    assert json.loads(captured.out) == plan(inputs)


def test_plan_cuts_cli_cases_and_summary(capsys):
    assert main(["plan-cuts", "--case", "regular", "--summary"]) == 0
    regular = json.loads(capsys.readouterr().out)
    assert set(regular) == {"completed", "result", "receipt_sha256"}
    assert regular["result"]["status"] == "ready"

    assert main(["plan-cuts", "--case", "amendment", "--summary"]) == 0
    amendment = json.loads(capsys.readouterr().out)
    assert amendment["result"]["status"] == "ready"
    assert [row["ref"] for row in amendment["result"]["already_cut"]] == ["A", "B"]
    assert amendment["result"]["waste"]


def test_plan_cuts_cli_receipt_can_be_verified(tmp_path, capsys):
    receipt_path = tmp_path / "plan.json"
    assert main(["plan-cuts", "--case", "amendment"]) == 0
    receipt_path.write_text(capsys.readouterr().out)
    code = main(["verify", str(receipt_path)])
    assert code == 0
    checked = json.loads(capsys.readouterr().out)
    assert checked["valid"] is True
    assert checked["receipt_match"] is True
