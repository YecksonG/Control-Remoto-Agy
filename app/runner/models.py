from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

EffortLevel = Literal["none", "low", "medium", "high", "xhigh", "max"]
VALID_EFFORTS: tuple[str, ...] = ("none", "low", "medium", "high", "xhigh", "max")
JobStatus = Literal["pending", "running", "completed", "error", "cancelled"]


def normalize_model_and_effort(
    model: str | None,
    effort: str | None,
) -> tuple[str | None, EffortLevel | None]:
    """Validate and normalize `--model` and `--effort` combinations.

    `agy` rejects combining a pre-suffixed model ID (e.g. `gemini-4-neon-low`)
    with `--effort`. When `effort` is provided:
      - If `model` has a matching trailing effort suffix, strip the suffix so
        `--model` receives the base model name alongside `--effort`.
      - If `model` has a conflicting trailing effort suffix, raise ValueError.
    """
    clean_model = model.strip() if isinstance(model, str) else model
    if clean_model == "":
        clean_model = None

    clean_effort = effort.strip().lower() if isinstance(effort, str) else effort
    if clean_effort == "":
        clean_effort = None

    if clean_effort is not None and clean_effort not in VALID_EFFORTS:
        raise ValueError(
            f"Effort inválido '{clean_effort}'. Valores permitidos: {', '.join(VALID_EFFORTS)}"
        )

    if clean_model is None:
        return None, clean_effort  # type: ignore[return-value]

    detected_suffix: str | None = None
    base_model = clean_model
    lower_model = clean_model.lower()
    for candidate_suffix in VALID_EFFORTS:
        token = f"-{candidate_suffix}"
        if lower_model.endswith(token) and len(clean_model) > len(token):
            detected_suffix = candidate_suffix
            base_model = clean_model[: -len(token)]
            break

    if clean_effort is not None and detected_suffix is not None:
        if detected_suffix != clean_effort:
            raise ValueError(
                f"Combinación inválida: el modelo '{clean_model}' ya incluye el sufijo "
                f"'-{detected_suffix}' y entra en conflicto con effort='{clean_effort}'. "
                f"Usa el modelo base '{base_model}' con '--effort {clean_effort}'."
            )
        return base_model, clean_effort  # type: ignore[return-value]

    return clean_model, clean_effort  # type: ignore[return-value]


class ModelOption(BaseModel):
    """Selectable model metadata for UI and validation."""

    id: str
    label: str
    efforts: list[EffortLevel] = Field(default_factory=lambda: ["low", "medium", "high"])
    default_effort: EffortLevel | None = None


class JobCreate(BaseModel):
    """Payload to launch an `agy` stream-json turn."""

    prompt: str = Field(..., min_length=1)
    workspace: str = "."
    conversation_id: str | None = None
    model: str | None = None
    effort: EffortLevel | None = None
    notify_on_finish: bool = False

    @model_validator(mode="after")
    def _validate_fields(self) -> JobCreate:
        if not self.prompt.strip():
            raise ValueError("El prompt no puede estar vacío")

        if self.conversation_id is not None:
            conv = self.conversation_id.strip()
            self.conversation_id = conv or None

        norm_model, norm_effort = normalize_model_and_effort(self.model, self.effort)
        self.model = norm_model
        self.effort = norm_effort
        return self


class StreamEvent(BaseModel):
    """Normalized NDJSON event emitted by `JobManager` with monotonic `seq`."""

    seq: int
    job_id: str
    event: str
    timestamp: float
    conversation_id: str | None = None
    step_type: str | None = None
    state: str | None = None
    text_delta: str | None = None
    tool_name: str | None = None
    tool_info: dict[str, Any] | None = None
    duration_seconds: float | None = None
    num_turns: int | None = None
    usage: dict[str, Any] | None = None
    status: str | None = None
    response: str | None = None
    error: str | None = None
    raw: dict[str, Any] | None = None


class JobInfo(BaseModel):
    """Current state snapshot for a managed `agy` job."""

    job_id: str
    status: JobStatus
    prompt: str
    workspace: str
    conversation_id: str | None = None
    model: str | None = None
    effort: EffortLevel | None = None
    notify_on_finish: bool = False
    created_at: float
    started_at: float | None = None
    finished_at: float | None = None
    exit_code: int | None = None
    error: str | None = None
    last_seq: int = 0
