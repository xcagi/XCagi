import os
import subprocess
import sys
from pathlib import Path

import pytest


def test_optional_bert_shared_library_failure_does_not_block_core_services():
    project_root = Path(__file__).resolve().parents[1]
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(
        [str(project_root), env.get("PYTHONPATH", "")]
    )
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import builtins\n"
                "original_import = builtins.__import__\n"
                "def fail_torch(name, *args, **kwargs):\n"
                "    if name == 'torch' or name.startswith('torch.'):\n"
                "        raise OSError('libcudart.so.13: cannot open shared object file')\n"
                "    return original_import(name, *args, **kwargs)\n"
                "builtins.__import__ = fail_torch\n"
                "import app.services\n"
                "assert app.services.BertIntentClassifier().is_available() is False\n"
                "assert callable(app.services.get_products_service)"
            ),
        ],
        cwd=project_root,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr[-3000:]


def test_parse_order_text_voice_shipment_generate():
    from app.application.facades.tools_facade import _parse_order_text

    text = "七彩乐园的一桶酒吧零三的规格28"
    result = _parse_order_text(text)

    assert result["success"] is True
    assert result["unit_name"] == "七彩乐园"
    assert len(result["products"]) == 1

    product = result["products"][0]
    assert product["quantity_tins"] == 1
    assert product["model_number"] == "9803"
    # tin_spec 可能是 float
    assert float(product["tin_spec"]) == 28


def test_intent_recognition_shipment_generate_from_voice_style():
    from app.domain.shared_services.intent_service import recognize_intents

    text = "七彩乐园的一桶酒吧零三的规格28"
    result = recognize_intents(text)

    # 依赖后续 shipment_generate 兜底逻辑；此测试会在 intent_service 修复后通过
    assert result["tool_key"] == "shipment_generate"
    assert result["primary_intent"] == "shipment_generate"


def test_parse_order_text_missing_bucket_should_ask():
    from app.application.facades.tools_facade import _parse_order_text

    text = "打印一下七彩乐园的9803规格28"
    result = _parse_order_text(text)

    assert result["success"] is False
    assert "需要多少桶" in result["message"]


def test_intent_recognition_print_model_spec_missing_bucket():
    from app.domain.shared_services.intent_service import recognize_intents

    text = "打印一下七彩乐园的9803规格28"
    result = recognize_intents(text)

    assert result["tool_key"] == "shipment_generate"
    assert result["primary_intent"] == "shipment_generate"


def test_parse_order_text_colloquial_any_order():
    from app.application.facades.tools_facade import _parse_order_text

    text = "哎，给我打印一下七彩乐园的发货单，嗯，编号9803，规格二十八一共三桶。"
    result = _parse_order_text(text)

    assert result["success"] is True
    assert result["unit_name"] == "七彩乐园"
    product = result["products"][0]
    assert product["model_number"] == "9803"
    assert product["quantity_tins"] == 3
    assert float(product["tin_spec"]) == 28


def test_parse_order_text_missing_spec_should_ask():
    from app.application.facades.tools_facade import _parse_order_text

    text = "打印一下七彩乐园发货单，编号9803，一共三桶"
    result = _parse_order_text(text)

    assert result["success"] is False
    assert "还缺少规格" in result["message"]


def test_intent_recognition_colloquial_should_prefer_shipment():
    from app.domain.shared_services.intent_service import recognize_intents

    text = "给我打印七彩乐园发货单，编号9803，规格二十八，一共三桶"
    result = recognize_intents(text)

    assert result["tool_key"] == "shipment_generate"


@pytest.mark.parametrize(
    "text",
    [
        "发货单七彩乐园9803规格12要3桶",
        "发货单七彩乐园9803规格12来3桶",
    ],
)
def test_parse_order_text_colloquial_qty_verbs_should_succeed(text):
    from app.application.facades.tools_facade import _parse_order_text

    result = _parse_order_text(text)

    assert result["success"] is True
    assert result["unit_name"] == "七彩乐园"
    assert len(result["products"]) == 1
    product = result["products"][0]
    assert product["model_number"] == "9803"
    assert product["quantity_tins"] == 3
    assert float(product["tin_spec"]) == 12
