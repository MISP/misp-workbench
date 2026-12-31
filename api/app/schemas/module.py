from typing import Optional, Union

from pydantic import BaseModel, ConfigDict, field_validator


class ModuleAttributes(BaseModel):
    input: Optional[list[str]]
    output: Optional[list[str]]
    format: Optional[str]
    user_config: Optional[dict]

    model_config = ConfigDict(from_attributes=True)


class ModuleMeta(BaseModel):
    version: Optional[str]
    author: str
    description: str
    module_type: list[str]
    config: Union[Optional[list[str]], Optional[dict]]


class ModuleBase(BaseModel):
    name: str
    type: str
    misp_attributes: ModuleAttributes
    meta: ModuleMeta
    enabled: bool
    config: Optional[dict]
    # Names of the settings users may have of their own: credentials.
    user_settings: list[str] = []


class ModuleSettingsUpdate(BaseModel):
    enabled: Optional[bool] = None
    config: Optional[dict] = None


class UserModuleSettingsUpdate(BaseModel):
    """All of the caller's own credentials for a module; empty ones are left out."""

    config: dict[str, str]

    @field_validator("config")
    @classmethod
    def _drop_empty(cls, config: dict[str, str]) -> dict[str, str]:
        config = {key: value for key, value in config.items() if value.strip()}
        if not config:
            raise ValueError("at least one setting is needed")
        return config


class UserModuleSettings(BaseModel):
    """Which settings the caller has of their own. The values, API keys mostly,
    are never sent back."""

    module_name: str
    keys: list[str]


class Module(ModuleBase):
    model_config = ConfigDict(from_attributes=True)


class ObjectEnrichment(BaseModel):
    """The enabled module to send an object to."""

    module: str


class ModuleQuery(BaseModel):
    module: str
    attribute: dict
    config: Optional[dict] = None
    model_config = ConfigDict(from_attributes=True)
