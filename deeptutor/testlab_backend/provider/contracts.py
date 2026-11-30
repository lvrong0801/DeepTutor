"""Strict, engine-neutral wire contracts shared by the HTTP Provider and Host."""

from datetime import datetime, timezone
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_serializer, field_validator, model_validator

from deeptutor.testlab_backend.schemas.test_case import TestCaseCreate, TestCaseInfo, TestCaseUpdate, TestStepInput


DOMAIN = "testcase"
PLUGIN_ID = "testlab-domain-testcase"
DOMAIN_PROTOCOL = "testlab.domain.v1"
PROVIDER_PROTOCOL = "testlab.provider.v1"
RUNTIME_PROTOCOL = "testlab.runtime.v1"
TESTCASE_SCHEMA = "testcase/chat-turn.v1"
PROJECTION_KEY = "testcase"
PROJECTION_VERSION = 1
PROVIDER_AUDIENCE = "testlab-domain-provider/v1"
BRIDGE_AUDIENCE = "testlab-domain-bridge/v1"
OPERATIONS = ("testcase.case.lookup", "testcase.case.create", "testcase.case.update")
OPERATION_LITERAL = Literal[*OPERATIONS]
MAX_ARGUMENTS_BYTES = 256 * 1024
MAX_EVENT_BYTES = 1024 * 1024


def utc_wire_datetime(value: datetime | str | None) -> str | None:
    """Match TS ``z.string().datetime({ offset: true })`` exactly by using Z."""
    if value is None:
        return None
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


class WireModel(BaseModel):
    @field_serializer("created_at", "updated_at", "recorded_at", check_fields=False, when_used="json")
    def serialize_utc_datetime(self, value: datetime | None) -> str | None:
        return utc_wire_datetime(value)
    model_config = ConfigDict(
        extra="forbid", str_strip_whitespace=True, validate_assignment=True,
        populate_by_name=True, serialize_by_alias=True,
    )


def _json_bytes(value: Any) -> bytes:
    import json

    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def canonical_bytes(value: Any) -> bytes:
    return _json_bytes(value)


def bounded_identifier(value: str) -> str:
    if not 1 <= len(value) <= 128:
        raise ValueError("identifier must contain 1-128 characters")
    return value


class RuntimeBinding(WireModel):
    protocol: Literal[RUNTIME_PROTOCOL] = RUNTIME_PROTOCOL
    domain: Literal[DOMAIN] = DOMAIN
    run_id: str = Field(min_length=1, max_length=128, alias="runId")
    session_id: str = Field(min_length=1, max_length=128, alias="sessionId")
    project_id: UUID = Field(alias="projectId")
    user_id: UUID = Field(alias="userId")


class ProviderRequest(WireModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, populate_by_name=False, serialize_by_alias=True)
    protocol: Literal[PROVIDER_PROTOCOL]
    request_id: UUID = Field(validation_alias="requestId")
    tool_call_id: str = Field(min_length=1, max_length=256, validation_alias="toolCallId")
    idempotency_key: UUID = Field(validation_alias="idempotencyKey")
    binding: RuntimeBinding
    operation: OPERATION_LITERAL
    arguments: dict[str, Any]

    @model_validator(mode="after")
    def validate_arguments_size(self):
        if len(canonical_bytes(self.arguments)) > MAX_ARGUMENTS_BYTES:
            raise ValueError("arguments exceed 256 KiB")
        return self


class CreateArguments(TestCaseCreate):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    @field_validator("name")
    @classmethod
    def non_blank_name(cls, value: str) -> str:
        if not value:
            raise ValueError("name must not be blank")
        return value

    @field_validator("test_case_steps")
    @classmethod
    def validate_steps(cls, value: list[TestStepInput] | None):
        if value is None:
            return value
        if not value:
            raise ValueError("a regular test case requires executable steps")
        if len(value) > 100 or any(not step.step.strip() for step in value):
            raise ValueError("steps must have 1-100 non-empty actions")
        return value

    @model_validator(mode="after")
    def validate_template(self):
        if self.template.value == "test_case":
            if not self.test_case_steps:
                raise ValueError("a regular test case requires executable steps")
            if self.feature is not None or self.scenario is not None or self.background is not None:
                raise ValueError("BDD fields require test_case_bdd")
        elif not self.feature or not self.scenario:
            raise ValueError("BDD requires non-empty feature and scenario")
        return self


class LookupArguments(WireModel):
    id: UUID | None = None
    identifier: str | None = Field(default=None, min_length=1, max_length=128)

    @model_validator(mode="after")
    def exactly_one_id(self):
        if (self.id is None) == (self.identifier is None):
            raise ValueError("supply exactly one of id or identifier")
        return self


class UpdateArguments(TestCaseUpdate):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, populate_by_name=False, serialize_by_alias=True)
    id: UUID
    expected_version: int = Field(ge=1)
    folder_id: UUID | None = Field(default=None, exclude=True)

    @field_validator("name")
    @classmethod
    def non_blank_name(cls, value: str | None):
        if value is not None and not value:
            raise ValueError("name must not be blank")
        return value

    @model_validator(mode="before")
    @classmethod
    def immutable_fields(cls, value: Any):
        if isinstance(value, dict):
            if "folder_id" in value:
                raise ValueError("test cases cannot be moved by update")
            if "template" in value:
                raise ValueError("template cannot be changed")
        return value

    @model_validator(mode="after")
    def validate_changes(self):
        changes = self.model_fields_set.difference({"id", "expected_version"})
        if not changes:
            raise ValueError("at least one replacement field is required")
        if "test_case_steps" in changes:
            steps = self.test_case_steps
            if not steps or len(steps) > 100 or any(not step.step.strip() for step in steps):
                raise ValueError("replacement steps must have 1-100 non-empty actions")
        if "feature" in changes and self.feature is not None and not self.feature:
            raise ValueError("feature must not be blank")
        if "scenario" in changes and self.scenario is not None and not self.scenario:
            raise ValueError("scenario must not be blank")
        return self

    def to_service(self) -> TestCaseUpdate:
        values = self.model_dump(exclude={"id", "expected_version", "folder_id"}, exclude_unset=True, by_alias=False)
        return TestCaseUpdate.model_validate(values)


class TestcaseView(WireModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["testcase-case"]
    event_type: Literal["testcase/case.read", "testcase/case.saved"] = Field(alias="eventType")
    operation: OPERATION_LITERAL
    test_case: TestCaseInfo = Field(alias="testCase")
    source_of_truth: Literal["postgresql"] = Field(alias="sourceOfTruth")
    recorded: Literal["in_memory_committed"]


class TestcaseData(WireModel):
    test_case: TestCaseInfo = Field(alias="testCase")


class DomainRecord(WireModel):
    protocol: Literal[DOMAIN_PROTOCOL]
    domain: Literal[DOMAIN]
    plugin: Literal[PLUGIN_ID]
    run_id: str = Field(min_length=1, max_length=128, alias="runId")
    event_type: Literal["testcase/case.read", "testcase/case.saved"] = Field(alias="eventType")
    schema_: Literal[TESTCASE_SCHEMA] = Field(alias="schema")
    tool_call_id: str = Field(min_length=1, max_length=128, alias="toolCallId")
    correlation_id: str = Field(min_length=1, max_length=128, alias="correlationId")
    root_call_id: str = Field(min_length=1, max_length=128, alias="rootCallId")
    operation: OPERATION_LITERAL
    argument_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    session_seq: Literal[-1] = Field(alias="sessionSeq")
    recorded_at: datetime = Field(alias="recordedAt")
    data: TestcaseData
    view: TestcaseView


class DomainEnvelope(DomainRecord):
    seq: int = Field(ge=0)
    projection_key: Literal[PROJECTION_KEY] = Field(alias="projectionKey")
    state_version: Literal[PROJECTION_VERSION] = Field(alias="stateVersion")
    session_id: str = Field(min_length=1, max_length=128, alias="sessionId")

    @model_validator(mode="after")
    def validate_attribution(self):
        if self.correlation_id != self.root_call_id or self.data.test_case != self.view.test_case:
            raise ValueError("domain record data and view must agree")
        if self.view.event_type != self.event_type or self.view.operation != self.operation:
            raise ValueError("domain record operation and view must agree")
        saved = self.event_type == "testcase/case.saved"
        if saved == (self.operation == "testcase.case.lookup"):
            raise ValueError("domain operation and event type must agree")
        if self.data.test_case.template.value == "test_case":
            steps = self.data.test_case.steps
            if not steps or any(not step.action.strip() for step in steps):
                raise ValueError("a regular TestCase requires non-empty action steps")
        elif not self.data.test_case.feature or not self.data.test_case.scenario:
            raise ValueError("a BDD TestCase requires feature and scenario")
        if len(canonical_bytes(self.model_dump(mode="json", by_alias=False))) > MAX_EVENT_BYTES:
            raise ValueError("domain event exceeds 1 MiB")
        return self


class DomainAck(WireModel):
    protocol: Literal[DOMAIN_PROTOCOL] = DOMAIN_PROTOCOL
    accepted: Literal[True] = True
    run_id: str = Field(alias="runId")
    session_id: str = Field(alias="sessionId")
    seq: int = Field(ge=0)
