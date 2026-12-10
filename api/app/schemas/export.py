from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, model_validator

from app.schemas.edl import EdlTokenCreate
from app.schemas.task import ScheduleTaskSchedule
from app.services.exports import detection_formats

ExportFormat = Literal[
    "json", "csv", "stix", "misp", "ndjson", "text", "cdb", "suricata", "zeek", "rpz"
]

# Streamed straight out of OpenSearch into storage, without the in-memory
# record cap the other formats need.
STREAMED_FORMATS = ("ndjson", "text", "cdb", *detection_formats.DETECTION_FORMATS)
# One value per line: only meaningful for attributes.
ATTRIBUTE_ONLY_FORMATS = ("text", "cdb", *detection_formats.DETECTION_FORMATS)
# Deltas carry deletions as tombstones, which needs a structured record.
INCREMENTAL_FORMATS = ("ndjson",)
ExportIndexTarget = Literal["attributes", "events", "indicators"]
# Indicators are written by the streamed exporter only.
INDICATOR_FORMATS = STREAMED_FORMATS
ExportStatus = Literal["queued", "running", "completed", "failed"]


class FormatOptions(BaseModel):
    """How the detection formats (suricata, zeek, rpz) write their output."""

    # Suricata rules: alert, or drop in IPS mode.
    rule_action: Literal["alert", "drop"] = "alert"
    # RPZ: what a resolver answers for a listed name or address: NXDOMAIN,
    # NODATA, no answer at all, or a CNAME to a walled garden.
    rpz_policy: Literal["nxdomain", "nodata", "drop", "redirect"] = "nxdomain"
    rpz_redirect: Optional[str] = None

    @model_validator(mode="after")
    def _check_redirect(self):
        if self.rpz_policy != "redirect":
            self.rpz_redirect = None
            return self
        self.rpz_redirect = detection_formats.domain(self.rpz_redirect or "")
        if not self.rpz_redirect:
            raise ValueError(
                "a redirect policy needs rpz_redirect: the walled garden's host name"
            )
        return self


class ExportQueryParams(BaseModel):
    filter: Optional[str] = None


class ExportBase(BaseModel):
    name: str
    query: str
    index_target: ExportIndexTarget = "attributes"
    format: ExportFormat = "json"
    # Event distribution level (0–4) — required for MISP-format exports.
    distribution: Optional[int] = None
    # Also write a delta of what changed since the previous run on every run.
    incremental: bool = False
    # A detection profile selecting what the export holds (combined with
    # query; "*" for all of it). Its granularity decides between indicators
    # and attributes, in place of index_target.
    profile_id: Optional[int] = None
    # Options of the suricata, zeek and rpz formats.
    format_options: Optional[FormatOptions] = None


class ExportCreate(ExportBase):
    schedule: Optional[ScheduleTaskSchedule] = None
    schedule_enabled: bool = False

    @model_validator(mode="after")
    def _require_distribution_for_misp(self):
        if self.format == "misp" and self.distribution is None:
            raise ValueError("distribution is required for MISP-format exports")
        return self

    @model_validator(mode="after")
    def _keep_format_options(self):
        # Only the detection formats have options; theirs default when unset.
        if self.format not in detection_formats.DETECTION_FORMATS:
            self.format_options = None
        return self

    @model_validator(mode="after")
    def _check_profile_format(self):
        if self.profile_id is not None and self.format not in STREAMED_FORMATS:
            raise ValueError(
                "profile exports are available as " + ", ".join(STREAMED_FORMATS)
            )
        return self

    @model_validator(mode="after")
    def _check_format_target(self):
        if self.format in ATTRIBUTE_ONLY_FORMATS and self.index_target == "events":
            raise ValueError(
                f"{self.format} exports are only available for attributes and indicators"
            )
        if self.index_target == "indicators" and self.format not in INDICATOR_FORMATS:
            raise ValueError(
                "indicator exports are available as " + ", ".join(INDICATOR_FORMATS)
            )
        if self.incremental:
            if self.format not in INCREMENTAL_FORMATS:
                raise ValueError(
                    "incremental exports need a format that can carry deletions: "
                    + ", ".join(INCREMENTAL_FORMATS)
                )
            # Deltas key off updated_at, which events aren't stamped with.
            if self.index_target == "events":
                raise ValueError(
                    "incremental exports are only available for attributes and indicators"
                )
        return self


class ExportPreview(ExportCreate):
    """What an export would hold, before it is created or saved: checked by
    the same rules, but with no name or schedule to give yet."""

    name: str = ""
    # A MISP export's distribution changes nothing in its first records.
    distribution: Optional[int] = None

    @model_validator(mode="after")
    def _require_distribution_for_misp(self):
        return self


class ExportPreviewResult(BaseModel):
    # Documents the query (and profile) select in ``unit``: the export's
    # records before any value is merged (one line per value in the line
    # formats).
    matching: int = 0
    unit: ExportIndexTarget = "attributes"
    # The beginning of the output, in the chosen format.
    sample: str = ""
    # Records the sample was built from (the formats built in memory; a
    # streamed format's lines are not one per record), and whether the
    # output goes on.
    sample_records: Optional[int] = None
    truncated: bool = False
    # The record cap of the non-streamed formats, when the query exceeds it.
    capped_at: Optional[int] = None
    # Why the export would fail (an invalid query, ...), instead of a sample.
    error: Optional[str] = None


class ExportUpdate(BaseModel):
    """A partial edit of an export: only the fields sent change. The result is
    checked by the same rules as a new export. The schedule has its own
    endpoint (PATCH /exports/{id}/schedule)."""

    name: Optional[str] = None
    query: Optional[str] = None
    index_target: Optional[ExportIndexTarget] = None
    format: Optional[ExportFormat] = None
    distribution: Optional[int] = None
    incremental: Optional[bool] = None
    profile_id: Optional[int] = None
    format_options: Optional[FormatOptions] = None

    @model_validator(mode="after")
    def _check_required(self):
        # Fields that can be omitted but, when sent, can't be emptied.
        for field in ("name", "query", "index_target", "format", "incremental"):
            if field in self.model_fields_set and getattr(self, field) is None:
                raise ValueError(f"{field} can't be null")
        for field in ("name", "query"):
            value = getattr(self, field)
            if value is not None:
                value = value.strip()
                if not value:
                    raise ValueError(f"{field} can't be empty")
                setattr(self, field, value)
        return self


# What an export holds. Changing any of them makes its artifact, and the delta
# chain of an incremental export, describe something else.
CONTENT_FIELDS = (
    "query",
    "index_target",
    "format",
    "distribution",
    "incremental",
    "profile_id",
    "format_options",
)


class ExportScheduleUpdate(BaseModel):
    # ``schedule=None`` clears the schedule (unschedule). ``schedule_enabled``
    # toggles pause/resume without changing the cadence.
    schedule: Optional[ScheduleTaskSchedule] = None
    schedule_enabled: Optional[bool] = None


class Export(ExportBase):
    id: int
    user_id: int
    status: ExportStatus
    storage_key: Optional[str] = None
    file_size: Optional[int] = None
    record_count: Optional[int] = None
    error: Optional[str] = None
    celery_task_id: Optional[str] = None
    schedule: Optional[ScheduleTaskSchedule] = None
    schedule_enabled: bool = False
    scheduled_task_name: Optional[str] = None
    last_run_at: Optional[datetime] = None
    checksum: Optional[str] = None
    cursor: Optional[int] = None
    created_at: datetime
    started_at: Optional[datetime] = None
    finished_at: Optional[datetime] = None
    model_config = ConfigDict(from_attributes=True)


class ExportTokenCreate(EdlTokenCreate):
    """A URL token for one export: a name, and optionally an expiry and the
    addresses it may be used from."""


class ExportToken(BaseModel):
    id: int
    export_id: int
    name: str
    prefix: str
    allowed_ips: list[str] = []
    expires_at: Optional[datetime] = None
    revoked_at: Optional[datetime] = None
    last_used_at: Optional[datetime] = None
    last_used_ip: Optional[str] = None
    use_count: int = 0
    created_at: datetime
    model_config = ConfigDict(from_attributes=True)


class ExportTokenCreated(ExportToken):
    # Shown once: only its hash is kept.
    token: str
    # Where the export is served with it, relative to the API's base URL.
    path: str
