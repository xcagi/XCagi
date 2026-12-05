# Desktop grounding provenance

- Microsoft UFO, MIT: [control_filter.py at eae3c0a8](https://github.com/microsoft/UFO/blob/eae3c0a8d168c47cb10df0652e293e092eda1078/ufo/automator/ui_control/control_filter.py). Adapted keyword extraction and text filtering to bounded UIA observations.
- Simular Agent S, Apache-2.0: [grounding.py at 1acaf30d](https://github.com/simular-ai/Agent-S/blob/1acaf30d7321de0b18244a6c0a850f7ddbe42f1d/gui_agents/s3/agents/grounding.py). Adapted text-box center and coordinate resizing. Reuses the existing local RapidOCR component rather than adding Tesseract or upstream model transports.

Modified implementation: `app/desktop_automation/control_grounding.py`. The existing `computer_observe` tool accepts optional `grounding_query` and returns UIA or OCR candidates. OCR uses the existing optional pdf-ocr extra. Missing OCR, low confidence, ambiguous matches and stale screenshots are not successful locators. A candidate does not authorize input; original computer_execute approval, device lock, replay prevention and independent business verification still apply.

No upstream Agent runtime or pretrained weights are bundled. Icon/semantic VLM grounding, non-text targets, live Windows UIA and model-specific benchmarks remain separate acceptance items.
