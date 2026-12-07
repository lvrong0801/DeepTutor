"""Owner-scoped secret generations. No function selects an implicit latest value."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import stat
import threading

from deeptutor.multi_user.paths import owner_secrets_dir

_ID = re.compile(r"^[a-f0-9]{32}$")
_LOCK = threading.RLock()


class CredentialError(ValueError):
    pass


def _validate_id(value: str) -> str:
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise CredentialError("secret/generation ID 必须是 32 位小写十六进制")
    return value


def _path(owner_id: str, secret_id: str) -> Path:
    directory = owner_secrets_dir(owner_id) / "shannon"
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(directory, stat.S_IRWXU)
    return directory / f"{_validate_id(secret_id)}.json"


def _load(owner_id: str, secret_id: str) -> dict:
    path = _path(owner_id, secret_id)
    if path.is_symlink() or not path.is_file():
        raise CredentialError("凭据不存在或文件类型被拒绝")
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise CredentialError("凭据存储不可读") from exc
    if (not isinstance(document, dict) or document.get("schema") != "testlab-shannon-secrets/v1"
            or document.get("owner") != owner_id or not isinstance(document.get("generations"), dict)):
        raise CredentialError("凭据属于其他 owner 或格式不受支持")
    if document.get("kind") not in {"form", "provider"}:
        raise CredentialError("凭据类型不受支持")
    return document


def _write(owner_id: str, secret_id: str, generation: str, document: dict) -> None:
    path = _path(owner_id, secret_id)
    if path.is_symlink():
        raise CredentialError("凭据目标不允许是链接")
    temporary = path.with_name(f".{secret_id}.{generation}.tmp")
    try:
        with temporary.open("x", encoding="utf-8", newline="\n") as handle:
            json.dump(document, handle, ensure_ascii=True, separators=(",", ":"))
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, stat.S_IRUSR | stat.S_IWUSR)
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def _public(owner_id: str, secret_id: str, generation: str, record: dict) -> dict:
    fields = sorted(record["values"])
    primary = "password" if record["kind"] == "form" else "api_key"
    return {
        "owner_id": owner_id, "secret_id": secret_id, "generation": generation,
        "kind": record["kind"], "fields": fields, "fingerprints": dict(record["fingerprints"]),
        "fingerprint_sha256": record["fingerprints"][primary],
    }


def put(owner_id: str, secret_id: str, generation: str, values: dict[str, str], *, kind: str) -> dict:
    _validate_id(secret_id)
    _validate_id(generation)
    allowed = {"password", "totp"} if kind == "form" else {"api_key"} if kind == "provider" else set()
    if (not values or set(values) != set(allowed) & set(values)
            or ("password" not in values if kind == "form" else "api_key" not in values)):
        raise CredentialError("凭据类型或字段不受支持")
    for value in values.values():
        if not isinstance(value, str) or not value or len(value) > 16384 or any(char in value for char in "\x00\r\n"):
            raise CredentialError("凭据字段必须是非空单行且不超过 16384 字符")
    with _LOCK:
        # A new secret ID is exclusive. Existing generations of the same type can
        # be extended, while no existing generation can be overwritten.
        existing = _path(owner_id, secret_id)
        if existing.exists():
            document = _load(owner_id, secret_id)
            if document["kind"] != kind:
                raise CredentialError("模型与靶标凭据不能共享 secret id")
        else:
            document = {"schema": "testlab-shannon-secrets/v1", "owner": owner_id,
                        "kind": kind, "generations": {}}
        if generation in document["generations"]:
            raise CredentialError("凭据 generation 已存在，禁止覆盖")
        document["generations"][generation] = {
            "values": dict(values),
            "fingerprints": {field: hashlib.sha256(value.encode()).hexdigest() for field, value in values.items()},
        }
        _write(owner_id, secret_id, generation, document)
    return _public(owner_id, secret_id, generation, {**document["generations"][generation], "kind": kind})


def select_generation(owner_id: str, secret_id: str, generation: str,
                      fingerprint: str | None = None, *, field: str | None = None) -> dict:
    """Read immutable metadata only; never mutates a global 'current' pointer."""
    _validate_id(generation)
    document = _load(owner_id, secret_id)
    record = document["generations"].get(generation)
    if not isinstance(record, dict) or not isinstance(record.get("fingerprints"), dict):
        raise CredentialError("目标凭据 generation 不存在")
    primary = "password" if document["kind"] == "form" else "api_key"
    if fingerprint is not None and record["fingerprints"].get(field or primary) != fingerprint:
        raise CredentialError("凭据 generation 与所选主字段 fingerprint 不匹配")
    return _public(owner_id, secret_id, generation, {**record, "kind": document["kind"]})


def public_metadata(owner_id: str, secret_id: str, generation: str | None = None) -> dict:
    document = _load(owner_id, secret_id)
    if generation is None:
        if len(document["generations"]) != 1:
            raise CredentialError("有多个凭据版本时必须显式选择 generation")
        generation = next(iter(document["generations"]))
    selected = _validate_id(generation)
    return select_generation(owner_id, secret_id, selected)


def read(owner_id: str, secret_id: str, generation: str, field: str,
         expected_fingerprint: str | None = None) -> str:
    document = _load(owner_id, secret_id)
    record = document["generations"].get(_validate_id(generation))
    if not isinstance(record, dict):
        raise CredentialError("不允许读取未声明的凭据 generation")
    kind = document["kind"]
    if field not in ({"password", "totp"} if kind == "form" else {"api_key"}):
        raise CredentialError("该凭据类型不允许读取此字段")
    value = record.get("values", {}).get(field)
    if not isinstance(value, str):
        raise CredentialError("所选 generation 没有该字段")
    if expected_fingerprint and hashlib.sha256(value.encode()).hexdigest() != expected_fingerprint:
        raise CredentialError("凭据内容 fingerprint 不匹配")
    return value


def write_reference_file(owner_id: str, secret_id: str, generation: str, field: str,
                         target: Path, fingerprint: str) -> Path:
    """Trusted launcher materialization, never an API or report-download path."""
    value = read(owner_id, secret_id, generation, field, fingerprint)
    if target.is_symlink() or target.exists():
        raise CredentialError("秘密临时文件禁止覆盖已有内容")
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with target.open("x", encoding="utf-8", newline="\n") as handle:
        handle.write(value)
        handle.flush()
        os.fsync(handle.fileno())
    os.chmod(target, stat.S_IRUSR | stat.S_IWUSR)
    return target
