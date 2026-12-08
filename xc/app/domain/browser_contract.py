"""Bounded browser plans; Playwright owns browser behavior, not a second Agent loop."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_validator

from app.domain.browser_policy import canonical_origin, locator_strategy

BrowserPointerAction = Literal["click", "dblclick", "hover"]
BrowserAction = Literal[
    BrowserPointerAction, "fill", "select", "check", "press", "upload", "download"
]
BrowserTab = Annotated[str, Field(pattern=r"^[A-Za-z][A-Za-z0-9_-]{0,31}$")]


class BrowserInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class BrowserLocator(BrowserInput):
    role: str | None = Field(default=None, min_length=1, max_length=80)
    name: str | None = Field(default=None, min_length=1, max_length=500)
    label: str | None = Field(default=None, min_length=1, max_length=500)
    text: str | None = Field(default=None, min_length=1, max_length=500)
    selector: str | None = Field(default=None, min_length=1, max_length=1000)

    @model_validator(mode="after")
    def unique_strategy(self):
        locator_strategy(self.model_dump(exclude_none=True))
        return self


class BrowserUpload(BrowserInput):
    run_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,160}$")
    artifact_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,160}$")


class BrowserConfirm(BrowserInput):
    origin: str = Field(min_length=1, max_length=2048)
    message_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    decision: Literal["accept", "dismiss"]

    @model_validator(mode="after")
    def exact_origin(self):
        canonical_origin(self.origin, configured=True)
        return self


class UnsupportedDownloadCount(ValueError):
    """The native browser can bind one download event to an approved step."""


def validate_download_count(step: dict) -> None:
    if "expected_downloads" not in step:
        return
    count = step["expected_downloads"]
    if step.get("action") != "download" or type(count) is not int or count < 1:
        raise ValueError("expected_downloads 仅允许用于下载动作，且必须是正整数")
    if count != 1:
        raise UnsupportedDownloadCount(
            "一次下载动作仅支持一个已确认附件；多附件导出未执行，请勿重复点击。"
        )


def validate_plan_download_counts(params: dict) -> None:
    steps = params.get("steps")
    if isinstance(steps, list) and len(steps) <= 30:
        for step in steps:
            if isinstance(step, dict):
                validate_download_count(step)


class BrowserStep(BrowserInput):
    action: BrowserAction
    locator: BrowserLocator
    tab: BrowserTab | None = Field(
        default=None, description="Previously opened tab; defaults to main"
    )
    expected_downloads: int | None = Field(
        default=None,
        ge=1,
        le=1,
        description="Expected attachments from this single download action. Only one is supported.",
    )
    chooser_origin: str | None = Field(
        default=None,
        min_length=1,
        max_length=2048,
        description="For upload, click the approved top-level trigger at this exact origin",
    )
    confirm: BrowserConfirm | None = None
    open_tab: BrowserTab | None = Field(
        default=None, description="Click opens a new popup under this unique tab name"
    )
    frame: str | None = Field(default=None, min_length=1, max_length=1000)
    value: str | list[str] | bool | None = None
    files: list[BrowserUpload] = Field(default_factory=list, max_length=5)
    verify: list[BrowserCheck] = Field(default_factory=list, max_length=10)

    @model_validator(mode="after")
    def action_arguments(self):
        if "expected_downloads" in self.model_fields_set:
            validate_download_count(
                {"action": self.action, "expected_downloads": self.expected_downloads}
            )
        if self.chooser_origin is not None:
            if self.action != "upload" or self.frame or self.open_tab or self.confirm:
                raise ValueError("file chooser requires a top-level upload trigger")
            canonical_origin(self.chooser_origin, configured=True)
        if self.confirm and (self.action != "click" or self.frame or self.open_tab):
            raise ValueError("native confirm must belong to a click on the selected top-level page")
        if self.open_tab is not None and (self.action != "click" or self.open_tab == "main"):
            raise ValueError("only click can open a named non-main tab")
        if self.action in {"fill", "press"} and not isinstance(self.value, str):
            raise ValueError("fill/press require a string value")
        if self.action == "select" and not isinstance(self.value, (str, list)):
            raise ValueError("select requires a string or list of strings")
        if self.action == "check" and type(self.value) is not bool:
            raise ValueError("check requires a boolean value")
        if (self.action == "upload") != bool(self.files):
            raise ValueError("only upload accepts nonempty files")
        if (
            self.action in {"click", "dblclick", "hover", "upload", "download"}
            and self.value is not None
        ):
            raise ValueError("this action does not accept value")
        if isinstance(self.value, str) and len(self.value) > 10000:
            raise ValueError("input value is too large")
        if isinstance(self.value, list) and (
            len(self.value) > 100 or any(len(value) > 1000 for value in self.value)
        ):
            raise ValueError("selection is too large")
        return self


class BrowserCheck(BrowserInput):
    kind: Literal["text", "value", "visible", "checked", "url"]
    locator: BrowserLocator | None = None
    tab: BrowserTab | None = None
    frame: str | None = Field(default=None, min_length=1, max_length=1000)
    expected: str = Field(default="", max_length=4000)

    @model_validator(mode="after")
    def meaningful_check(self):
        if self.kind != "url" and self.locator is None:
            raise ValueError("element checks require a locator")
        if self.kind in {"text", "value"} and "expected" not in self.model_fields_set:
            raise ValueError("this check requires an explicit expected value")
        if self.kind == "url" and not self.expected:
            raise ValueError("this check requires a nonempty expected value")
        if self.kind == "visible":
            if "expected" not in self.model_fields_set:
                self.expected = "true"
            if self.expected not in {"true", "false"}:
                raise ValueError("visibility expectation must be true or false")
        if self.kind == "checked" and self.expected not in {"true", "false"}:
            raise ValueError("checked expectation must be true or false")
        if self.kind == "url" and (self.locator is not None or self.frame is not None):
            raise ValueError("url checks cannot select an element or frame")
        return self


class _BrowserPage(BrowserInput):
    url: str = Field(min_length=1, max_length=4096)
    screenshot: bool = False


class BrowserObserve(_BrowserPage):
    query: str | None = Field(
        default=None,
        max_length=256,
        description="Find lines containing every term in the redacted body snapshot",
    )

    @model_validator(mode="after")
    def bounded_query(self):
        if self.query is not None and len(self.query.split()) > 16:
            raise ValueError("browser observation query has too many terms")
        return self


class BrowserExecute(_BrowserPage):
    steps: list[BrowserStep] = Field(min_length=1, max_length=30)
    verify: list[BrowserCheck] = Field(min_length=1, max_length=20)


class BrowserAttachment(BrowserInput):
    url: str = Field(min_length=1, max_length=4096)
    direct_attachment: Literal[True]


BrowserStep.model_rebuild()
_execute_plan = TypeAdapter(BrowserExecute | BrowserAttachment)


def parse_browser_plan(action: str, params: dict):
    if action == "execute":
        validate_plan_download_counts(params)
        return _execute_plan.validate_python(params)
    return BrowserObserve.model_validate(params)


BROWSER_INPUT_SCHEMAS = {
    ("browser", "observe"): BrowserObserve.model_json_schema(),
    ("browser", "execute"): _execute_plan.json_schema(),
}
