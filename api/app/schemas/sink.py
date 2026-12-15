import re
import uuid
from datetime import datetime
from typing import Literal, Optional

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

SinkType = Literal[
    "splunk_hec",
    "gelf",
    "syslog",
    "webhook",
    "sentinel",
    "defender",
    "elastic",
    "flowintel",
]

# What secrets read back as. Sending it back unchanged on update keeps the
# stored secret, so an edit form can round-trip a sink without knowing it.
SECRET_MASK = "********"


def _http_url(value: str) -> str:
    if not value.startswith(("http://", "https://")):
        raise ValueError("must be an http:// or https:// URL")
    return value


class SplunkHecConfig(BaseModel):
    # e.g. https://splunk.example.com:8088/services/collector/event
    url: str
    token: str
    index: Optional[str] = None
    sourcetype: str = "misp:attribute"
    source: str = "misp-workbench"
    verify_tls: bool = True
    # PEM CA certificate to verify a self-signed endpoint against, rather than
    # turning verification off.
    ca_cert: Optional[str] = None

    _check_url = field_validator("url")(_http_url)


class GelfConfig(BaseModel):
    """GELF over TCP (null-byte framed), the transport that suits batches."""

    host: str
    port: int = Field(12201, ge=1, le=65535)
    tls: bool = False
    verify_tls: bool = True
    ca_cert: Optional[str] = None


class SyslogConfig(BaseModel):
    """CEF messages in RFC 5424 syslog envelopes."""

    host: str
    port: int = Field(514, ge=1, le=65535)
    protocol: Literal["udp", "tcp"] = "udp"
    tls: bool = False
    verify_tls: bool = True
    ca_cert: Optional[str] = None
    # HOSTNAME field of the syslog header.
    hostname: str = "misp-workbench"

    @model_validator(mode="after")
    def _tls_needs_tcp(self):
        if self.tls and self.protocol != "tcp":
            raise ValueError("TLS needs protocol tcp")
        return self


class WebhookConfig(BaseModel):
    url: str
    # When set, each request is signed: X-Misp-Workbench-Signature: sha256=<hmac>.
    secret: Optional[str] = None
    verify_tls: bool = True
    ca_cert: Optional[str] = None

    _check_url = field_validator("url")(_http_url)


# A Microsoft Entra tenant: its id (a GUID) or a domain. Goes into the token
# URL's path, so nothing else.
_TENANT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.-]{0,252}$")


class _EntraApp(BaseModel):
    """An app registration with a client secret, for app-only tokens."""

    tenant_id: str
    client_id: str = Field(min_length=1, max_length=255)
    client_secret: str
    login_url: str = "https://login.microsoftonline.com"
    verify_tls: bool = True
    ca_cert: Optional[str] = None

    _check_login_url = field_validator("login_url")(_http_url)

    @field_validator("tenant_id")
    @classmethod
    def _check_tenant(cls, value: str) -> str:
        if not _TENANT.match(value):
            raise ValueError("must be a tenant id (GUID) or domain")
        return value


class SentinelConfig(_EntraApp):
    """Microsoft Sentinel's threat intelligence upload API (STIX)."""

    workspace_id: uuid.UUID
    # Shown as the indicators' source in Sentinel ("Microsoft Sentinel" is
    # reserved).
    source_system: str = Field("misp-workbench", min_length=1, max_length=255)
    # An indicator stays valid this many days after its value was last seen.
    valid_days: int = Field(30, ge=1, le=365)
    api_url: str = "https://api.ti.sentinel.azure.com"
    api_version: str = "2024-02-01-preview"
    scope: str = "https://management.azure.com/.default"

    _check_api_url = field_validator("api_url")(_http_url)

    @field_validator("source_system")
    @classmethod
    def _not_reserved(cls, value: str) -> str:
        if value.strip().lower() == "microsoft sentinel":
            raise ValueError("Microsoft Sentinel is reserved")
        return value


class DefenderConfig(_EntraApp):
    """Microsoft Defender for Endpoint's indicators API."""

    # audit: record only; alert: audit and raise an alert; block: block (and
    # remediate files) and raise an alert.
    action: Literal["audit", "alert", "block"] = "alert"
    # An indicator expires this many days after its value was last seen.
    expiry_days: int = Field(30, ge=1, le=365)
    # Marks the indicators this sink creates: removals only ever delete those.
    application: str = Field("misp-workbench", min_length=1, max_length=100)
    # Device groups the indicators apply to; empty means all devices.
    rbac_group_names: list[str] = []
    api_url: str = "https://api.security.microsoft.com"
    # The API takes tokens issued for its legacy resource only.
    scope: str = "https://api.securitycenter.microsoft.com/.default"

    _check_api_url = field_validator("api_url")(_http_url)


class ElasticConfig(BaseModel):
    """ECS threat indicators, bulk-indexed into an index of your own."""

    # The Elasticsearch URL, e.g. https://elastic.example.com:9200
    url: str
    index: str = "misp-workbench-indicators"
    # An API key (the base64 "encoded" form), or a username and password.
    api_key: Optional[str] = None
    username: Optional[str] = None
    password: Optional[str] = None
    verify_tls: bool = True
    ca_cert: Optional[str] = None

    _check_url = field_validator("url")(_http_url)

    @field_validator("index")
    @classmethod
    def _check_index(cls, value: str) -> str:
        # Elasticsearch's own rules, and no wildcard or comma that would
        # write somewhere else.
        if not re.match(r"^[a-z0-9][a-z0-9._-]{0,254}$", value):
            raise ValueError(
                "must be lowercase letters, digits, '.', '_' or '-', "
                "starting with a letter or digit"
            )
        return value


class FlowintelConfig(BaseModel):
    """Flowintel cases, one per event (see ``app.services.sinks.flowintel``)."""

    # Flowintel's URL, e.g. https://flowintel.example.com
    url: str
    # A Flowintel user's API key (Account -> API key). Its user needs the
    # MISP editor permission to add attributes to cases.
    api_key: str
    verify_tls: bool = True
    ca_cert: Optional[str] = None
    # Tasks added to each new case, e.g. Triage, Block, Hunt.
    tasks: list[str] = Field([], max_length=20)
    # A Flowintel case template to create cases from (its tasks included).
    template_id: Optional[int] = Field(None, ge=1)
    # Cases are private to the API key user's organisation.
    private: bool = False
    # misp-workbench's own URL, for the link from a case back to its event.
    workbench_url: Optional[str] = None
    # Completed cases' verdicts come back as sightings.
    feedback: bool = True
    # On completion, attributes still flagged for IDS (and given no verdict)
    # count as confirmed malicious too, not only those marked so.
    confirm_flagged: bool = False

    _check_url = field_validator("url")(_http_url)

    @field_validator("workbench_url")
    @classmethod
    def _check_workbench_url(cls, value: Optional[str]) -> Optional[str]:
        return _http_url(value) if value else None

    @field_validator("tasks")
    @classmethod
    def _check_tasks(cls, value: list[str]) -> list[str]:
        tasks = [t.strip() for t in value if t and t.strip()]
        if any(len(t) > 255 for t in tasks):
            raise ValueError("a task title is at most 255 characters")
        return list(dict.fromkeys(tasks))


CONFIG_MODELS: dict[str, type[BaseModel]] = {
    "splunk_hec": SplunkHecConfig,
    "gelf": GelfConfig,
    "syslog": SyslogConfig,
    "webhook": WebhookConfig,
    "sentinel": SentinelConfig,
    "defender": DefenderConfig,
    "elastic": ElasticConfig,
    "flowintel": FlowintelConfig,
}

# Config fields holding credentials, masked on read.
SECRET_FIELDS: dict[str, tuple[str, ...]] = {
    "splunk_hec": ("token",),
    "webhook": ("secret",),
    "sentinel": ("client_secret",),
    "defender": ("client_secret",),
    "elastic": ("api_key", "password"),
    "flowintel": ("api_key",),
}


class SinkFilters(BaseModel):
    """Which attributes of a published event are sent.

    Tag patterns are shell-style (``tlp:*``) and match attribute tags and the
    event's tags alike.
    """

    to_ids_only: bool = True
    # Attribute types to send; empty means all.
    types: list[str] = []
    # Send only attributes carrying at least one of these tags; empty means all.
    tags: list[str] = []
    # Never send attributes carrying any of these tags.
    exclude_tags: list[str] = ["tlp:red"]
    # Never send attributes on an enabled warninglist.
    exclude_warninglisted: bool = True
    # Send one record per type + value with its consolidated context (sources,
    # seen dates, sightings, merged tags) instead of one per attribute. Tag
    # filters then see the merged tags: a value that is tlp:red in any event
    # is excluded by a tlp:red exclusion.
    indicator_mode: bool = False
    # Leave out values whose consolidated indicator scores below this (0-100;
    # 0 sends regardless). Values too new to have an indicator are sent.
    min_score: int = Field(0, ge=0, le=100)
    # A detection profile that replaces every filter above: its rules select
    # what is sent, its granularity decides between attributes and
    # consolidated indicators.
    profile_id: Optional[int] = None
    # With a profile of indicators: keep the destination in step with the
    # profile's members (adds, and removals with action "remove") every few
    # minutes, instead of pushing each published event.
    sync_membership: bool = False


class InvalidSinkConfig(ValueError):
    pass


def validate_config(sink_type: str, config: dict) -> dict:
    """Validate a sink's config, reporting fields and reasons only.

    Pydantic's own message embeds the input, which on update already holds
    the stored secret merged back in; it must never reach a response.
    """
    try:
        return CONFIG_MODELS[sink_type].model_validate(config).model_dump(mode="json")
    except ValidationError as error:
        problems = "; ".join(
            f"{'.'.join(str(p) for p in e['loc']) or 'config'}: {e['msg']}"
            for e in error.errors(include_input=False, include_url=False)
        )
        raise InvalidSinkConfig(f"invalid {sink_type} config: {problems}") from None


class SinkBase(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    type: SinkType
    enabled: bool = True
    config: dict
    filters: SinkFilters = SinkFilters()


class SinkCreate(SinkBase):
    @model_validator(mode="after")
    def _validate_config(self):
        self.config = validate_config(self.type, self.config)
        return self


class SinkUpdate(BaseModel):
    # The type is fixed at creation: its config would no longer fit.
    name: Optional[str] = Field(None, min_length=1, max_length=255)
    enabled: Optional[bool] = None
    config: Optional[dict] = None
    filters: Optional[SinkFilters] = None


class Sink(SinkBase):
    id: int
    created_at: datetime
    updated_at: Optional[datetime] = None
    last_attempt_at: Optional[datetime] = None
    last_success_at: Optional[datetime] = None
    last_error: Optional[str] = None
    last_error_at: Optional[datetime] = None
    delivered_count: int = 0
    failed_count: int = 0
    model_config = ConfigDict(from_attributes=True)

    @model_validator(mode="after")
    def _mask_secrets(self):
        config = dict(self.config or {})
        for field in SECRET_FIELDS.get(self.type, ()):
            if config.get(field):
                config[field] = SECRET_MASK
        self.config = config
        return self


class SinkTestResult(BaseModel):
    ok: bool
    error: Optional[str] = None


class SinkDeliveryQueued(BaseModel):
    task_id: str


class FlowintelCaseLink(BaseModel):
    """An event's case in Flowintel, as one Flowintel sink keeps it."""

    sink_id: int
    sink_name: str
    case_id: int
    url: str
    title: str
    completed: bool
    # How many of the event's attributes went into the case.
    attributes: int
    # The verdicts reported back as sightings: "type|value" -> sighting type.
    outcome: dict[str, str]
    updated_at: Optional[datetime] = None
