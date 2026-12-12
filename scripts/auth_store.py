#!/usr/bin/env python3
"""Per-account authentication, signed session cookies, and isolated API key storage.

All sensitive user records, password hashes, and API keys live under data/accounts/ (git-ignored).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import time
import zlib
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = Path("/tmp/applybot_data") if os.environ.get("VERCEL") else (ROOT / "data")
ACCOUNTS_DIR = DATA_DIR / "accounts"
WORKSPACES_DIR = DATA_DIR / "workspaces"

KEY_NAMES = (
    "NOTION_TOKEN",
    "NVIDIA_API_KEY",
    "GROQ_API_KEY",
    "SERPAPI_API_KEY",
    "TELEGRAM_BOT_TOKEN",
    "TELEGRAM_CHAT_ID",
)
SESSION_TTL_SECONDS = 60 * 60 * 24 * 7  # 7 days
USERNAME_RE = re.compile(r"^[a-zA-Z0-9_-]{3,32}$")


def _accounts_dir() -> Path:
    return ACCOUNTS_DIR


def _workspaces_dir() -> Path:
    return WORKSPACES_DIR


def _session_secret() -> bytes:
    env_sec = (os.environ.get("APPLYBOT_SECRET") or "").strip()
    if env_sec:
        return hashlib.sha256(env_sec.encode("utf-8")).digest()
    if os.environ.get("VERCEL"):
        seed = os.environ.get("VERCEL_PROJECT_ID") or os.environ.get("VERCEL_URL") or "applybot-vercel-default"
        return hashlib.sha256(f"applybot:{seed}".encode("utf-8")).digest()
    d = _accounts_dir()
    d.mkdir(parents=True, exist_ok=True)
    sec_file = d / ".session_secret"
    if sec_file.is_file():
        return sec_file.read_bytes().strip()
    secret = secrets.token_hex(32).encode("utf-8")
    sec_file.write_bytes(secret)
    try:
        os.chmod(sec_file, 0o600)
    except OSError:
        pass
    return secret


def hash_password(password: str, salt_hex: str | None = None) -> tuple[str, str]:
    """Hash a password using scrypt with a random 16-byte salt."""
    if len(password) < 6:
        raise ValueError("Password must be at least 6 characters")
    salt = bytes.fromhex(salt_hex) if salt_hex else secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return salt.hex(), digest.hex()


def verify_password(password: str, salt_hex: str, expected_hex: str) -> bool:
    try:
        _, got = hash_password(password, salt_hex=salt_hex)
    except ValueError:
        return False
    return hmac.compare_digest(got, expected_hex)


def _user_path(username: str) -> Path:
    clean = username.strip().lower()
    if not USERNAME_RE.match(clean):
        raise ValueError("Username must be 3-32 chars (letters, numbers, _ or -)")
    return _accounts_dir() / f"{clean}.json"


def mask_keys(keys: dict[str, str]) -> dict[str, dict]:
    """Return non-secret masked status for UI rendering (never expose full secret values)."""
    out = {}
    for k in KEY_NAMES:
        val = (keys.get(k) or "").strip()
        preview = f"••••{val[-4:]}" if len(val) >= 6 else ("••••" if val else "")
        out[k] = {"configured": bool(val), "preview": preview}
    return out


def workspace_paths(username: str) -> dict[str, Path]:
    """Isolated per-account directories and files."""
    base = _workspaces_dir() / username.strip().lower()
    return {
        "base": base,
        "notion_ids": base / "notion_ids.json",
        "seen": base / "seen.json",
        "runs_jsonl": base / "runs.jsonl",
        "ideas_dir": base / "ideas",
        "cache_dir": base / "ui_cache",
        "packets_dir": base / "packets",
        "profile_dir": base / "profile",
        "cards_md": base / "profile" / "cards.md",
        "resume_tex": base / "profile" / "resume.tex",
        "profile_index": base / "profile_index",
        "filters_json": base / "filters.json",
        "shortlist_json": base / "shortlist.json",
        "tracker_json": base / "tracker.json",
        "attention_json": base / "attention.json",
    }


def _seed_teja_workspace(ws: dict[str, Path]) -> None:
    """Migrate existing root data/ and profile/ into teja's isolated workspace on first boot."""
    ws["base"].mkdir(parents=True, exist_ok=True)
    ws["profile_dir"].mkdir(parents=True, exist_ok=True)
    copies = [
        (DATA_DIR / "notion_ids.json", ws["notion_ids"]),
        (DATA_DIR / "seen.json", ws["seen"]),
        (DATA_DIR / "runs.jsonl", ws["runs_jsonl"]),
        (ROOT / "profile" / "cards.md", ws["cards_md"]),
        (ROOT / "profile" / "resume.tex", ws["resume_tex"]),
    ]
    for src, dst in copies:
        if src.is_file() and not dst.exists():
            shutil.copy2(src, dst)
    dir_copies = [
        (DATA_DIR / "ideas", ws["ideas_dir"]),
        (DATA_DIR / "ui_cache", ws["cache_dir"]),
        (ROOT / "out" / "packets", ws["packets_dir"]),
        (DATA_DIR / "profile_index", ws["profile_index"]),
    ]
    for src, dst in dir_copies:
        if src.is_dir() and not dst.exists():
            shutil.copytree(src, dst)


def _read_dotenv_keys() -> dict[str, str]:
    env_file = ROOT / ".env"
    found: dict[str, str] = {}
    if not env_file.exists():
        return found
    for line in env_file.read_text(encoding="utf-8").splitlines():
        s = line.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        k, v = s.split("=", 1)
        k = k.strip()
        v = v.strip().strip('"').strip("'")
        if k in KEY_NAMES and v:
            found[k] = v
    return found


def create_account(username: str, password: str, initial_keys: dict[str, str] | None = None) -> dict:
    clean = username.strip().lower()
    path = _user_path(clean)
    if path.exists():
        raise ValueError(f"Account '{clean}' already exists")
    salt, digest = hash_password(password)
    keys = {k: (initial_keys or {}).get(k, "").strip() for k in KEY_NAMES if (initial_keys or {}).get(k, "").strip()}
    now_ts = int(time.time())
    record = {
        "username": clean,
        "salt": salt,
        "password_hash": digest,
        "keys": keys,
        "keys_updated_at": now_ts if keys else 0,
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record, indent=2), encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    ws = workspace_paths(clean)
    ws["base"].mkdir(parents=True, exist_ok=True)
    ws["profile_dir"].mkdir(parents=True, exist_ok=True)
    return record


def get_account(username: str) -> dict | None:
    try:
        path = _user_path(username)
    except ValueError:
        return None
    if not path.is_file():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def authenticate(username: str, password: str) -> dict | None:
    acc = get_account(username)
    if not acc:
        return None
    if not verify_password(password, acc["salt"], acc["password_hash"]):
        return None
    return acc


def _clean_key_input(key_name: str, raw: str | None) -> str | None:
    """Normalize pasted API keys (strip Bearer prefix, KEY= prefix, quotes, spaces; ignore masked UI previews)."""
    if raw is None:
        return None
    val = str(raw).strip()
    if val == "":
        return ""
    if "••••" in val or val.startswith("***"):
        return None
    val = val.strip().strip('"').strip("'").strip()
    if val.upper().startswith(f"{key_name}="):
        val = val.split("=", 1)[1].strip().strip('"').strip("'").strip()
    if val.lower().startswith("bearer "):
        val = val[7:].strip()
    return val.strip().strip('"').strip("'").strip()


def update_account_keys(username: str, updates: dict[str, str]) -> dict:
    acc = get_account(username)
    if not acc:
        raise ValueError("Account not found")
    keys = dict(acc.get("keys") or {})
    for k in KEY_NAMES:
        if k not in updates:
            continue
        cleaned = _clean_key_input(k, updates[k])
        if cleaned is None:
            continue
        if cleaned:
            keys[k] = cleaned
        else:
            keys.pop(k, None)
    acc["keys"] = keys
    acc["keys_updated_at"] = int(time.time())
    acc["updated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    _user_path(username).write_text(json.dumps(acc, indent=2), encoding="utf-8")
    return acc


def list_accounts() -> list[str]:
    d = _accounts_dir()
    if not d.is_dir():
        return []
    return sorted(p.stem for p in d.glob("*.json"))


SEEDED_ACCOUNTS = {
    "teja": ("b6cb96341248f5e41e0c66f9ccbe5871", "68d5e057f2a6f4320aac405235e4c29c80cb3c68509d85b8d9469185428fb406"),
    "sathwik": ("64e5554ad9b337d85359cca4b3c069db", "411b1beb638fa6e33ae73f1e72aaccc7a21d962f321139807baff7946c49ef82"),
    "kanchi": ("e038054d3b20c21a7065132439b95860", "e8eb4afd86e8cab30e5ffda3f85eeaa2e8267b90746abac18f1b24d96131b2ec"),
}


def ensure_default_accounts() -> list[str]:
    """Ensure the 3 configured accounts (teja, sathwik, kanchi) exist without overwriting saved keys."""
    created: list[str] = []
    dotenv_keys = _read_dotenv_keys()
    for uname, (salt, pw_hash) in SEEDED_ACCOUNTS.items():
        if get_account(uname) is not None:
            continue
        init_keys = dotenv_keys if uname == "teja" else {}
        record = {
            "username": uname,
            "salt": salt,
            "password_hash": pw_hash,
            "keys": dict(init_keys),
            "keys_updated_at": int(time.time()) if init_keys else 0,
            "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        path = _user_path(uname)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(record, indent=2), encoding="utf-8")
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        ws = workspace_paths(uname)
        ws["base"].mkdir(parents=True, exist_ok=True)
        ws["profile_dir"].mkdir(parents=True, exist_ok=True)
        if uname == "teja":
            _seed_teja_workspace(ws)
        created.append(uname)
    return created


def sign_session(username: str) -> str:
    exp = int(time.time()) + SESSION_TTL_SECONDS
    payload = json.dumps({"u": username.strip().lower(), "exp": exp}, separators=(",", ":")).encode("utf-8")
    b64 = base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")
    sig = hmac.new(_session_secret(), b64.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{b64}.{sig}"


def _xor_stream(data: bytes, key: bytes, nonce: bytes) -> bytes:
    out = bytearray(len(data))
    counter = 0
    pos = 0
    while pos < len(data):
        block = hashlib.sha256(key + nonce + counter.to_bytes(4, "big")).digest()
        take = min(len(block), len(data) - pos)
        for i in range(take):
            out[pos + i] = data[pos + i] ^ block[i]
        pos += take
        counter += 1
    return bytes(out)


def encrypt_vault(acc: dict) -> str:
    """Encrypt+MAC account record into a compact token so Vercel cold starts preserve logins & keys."""
    key = hashlib.sha256(b"vault:" + _session_secret()).digest()
    nonce = secrets.token_bytes(12)
    payload = json.dumps(
        {
            "u": acc["username"],
            "s": acc["salt"],
            "h": acc["password_hash"],
            "k": acc.get("keys") or {},
            "ts": int(acc.get("keys_updated_at") or 0),
        },
        separators=(",", ":"),
    ).encode("utf-8")
    ct = _xor_stream(payload, key, nonce)
    mac = hmac.new(key, nonce + ct, hashlib.sha256).digest()[:16]
    return base64.urlsafe_b64encode(nonce + mac + ct).decode("ascii").rstrip("=")


def decrypt_vault(token: str | None) -> dict | None:
    if not token:
        return None
    try:
        key = hashlib.sha256(b"vault:" + _session_secret()).digest()
        raw = base64.urlsafe_b64decode(token + "=" * (-len(token) % 4))
        if len(raw) < 28:
            return None
        nonce, mac, ct = raw[:12], raw[12:28], raw[28:]
        expected = hmac.new(key, nonce + ct, hashlib.sha256).digest()[:16]
        if not hmac.compare_digest(mac, expected):
            return None
        data = json.loads(_xor_stream(ct, key, nonce).decode("utf-8"))
        username = (data.get("u") or "").strip().lower()
        if not USERNAME_RE.match(username):
            return None
        return {
            "username": username,
            "salt": data["s"],
            "password_hash": data["h"],
            "keys": data.get("k") or {},
            "keys_updated_at": int(data.get("ts") or 0),
        }
    except Exception:
        return None


def restore_from_vault(token: str | None) -> dict | None:
    """Restore or merge saved account keys from a verified vault cookie after ephemeral /tmp reset."""
    rec = decrypt_vault(token)
    if not rec:
        return None
    existing = get_account(rec["username"])
    if existing:
        vault_keys = rec.get("keys") or {}
        existing_keys = existing.get("keys") or {}
        vault_ts = int(rec.get("keys_updated_at") or 0)
        existing_ts = int(existing.get("keys_updated_at") or 0)
        if (vault_keys and not existing_keys) or (vault_ts > existing_ts):
            existing["keys"] = dict(vault_keys)
            existing["keys_updated_at"] = max(vault_ts, 1 if vault_keys else 0)
            _user_path(rec["username"]).write_text(json.dumps(existing, indent=2), encoding="utf-8")
        return existing
    path = _user_path(rec["username"])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(rec, indent=2), encoding="utf-8")
    ws = workspace_paths(rec["username"])
    ws["base"].mkdir(parents=True, exist_ok=True)
    ws["profile_dir"].mkdir(parents=True, exist_ok=True)
    return rec


def _seal_compressed(purpose: bytes, obj: dict) -> str:
    key = hashlib.sha256(purpose + _session_secret()).digest()
    nonce = secrets.token_bytes(12)
    raw = zlib.compress(json.dumps(obj, separators=(",", ":")).encode("utf-8"), level=9)
    ct = _xor_stream(raw, key, nonce)
    mac = hmac.new(key, nonce + ct, hashlib.sha256).digest()[:16]
    return base64.urlsafe_b64encode(nonce + mac + ct).decode("ascii").rstrip("=")


def _open_compressed(purpose: bytes, token: str | None) -> dict | None:
    if not token:
        return None
    try:
        key = hashlib.sha256(purpose + _session_secret()).digest()
        raw = base64.urlsafe_b64decode(token + "=" * (-len(token) % 4))
        if len(raw) < 28:
            return None
        nonce, mac, ct = raw[:12], raw[12:28], raw[28:]
        expected = hmac.new(key, nonce + ct, hashlib.sha256).digest()[:16]
        if not hmac.compare_digest(mac, expected):
            return None
        return json.loads(zlib.decompress(_xor_stream(ct, key, nonce)).decode("utf-8"))
    except Exception:
        return None


def encrypt_profile_vault(username: str, prof: dict) -> str:
    """Compress & encrypt per-account LaTeX + metadata into <= 3800-char cookie token when possible."""
    clean = username.strip().lower()
    meta = dict(prof.get("meta") or {})
    ts = int(meta.get("updated_at") or time.time())
    full_obj = {
        "u": clean,
        "ts": ts,
        "m": meta,
        "tx": prof.get("latex") or "",
        "cm": prof.get("text") or "",
    }
    tok = _seal_compressed(b"profile:", full_obj)
    if len(tok) <= 3800:
        return tok
    # Fall back to metadata-only cookie if full LaTeX exceeds HTTP cookie size (Notion holds the full body)
    meta_only = {"u": clean, "ts": ts, "m": meta}
    tok_meta = _seal_compressed(b"profile:", meta_only)
    return tok_meta if len(tok_meta) <= 3800 else ""


def decrypt_profile_vault(token: str | None, expected_username: str | None = None) -> dict | None:
    data = _open_compressed(b"profile:", token)
    if not isinstance(data, dict):
        return None
    u = (data.get("u") or "").strip().lower()
    if expected_username and u != expected_username.strip().lower():
        return None
    return data


def encrypt_filters_vault(username: str, filters: dict) -> str:
    """Compress & encrypt per-account job filters into a compact cookie token."""
    obj = {"u": username.strip().lower(), "f": filters}
    tok = _seal_compressed(b"filters:", obj)
    return tok if len(tok) <= 3800 else ""


def decrypt_filters_vault(token: str | None, expected_username: str | None = None) -> dict | None:
    data = _open_compressed(b"filters:", token)
    if not isinstance(data, dict):
        return None
    u = (data.get("u") or "").strip().lower()
    if expected_username and u != expected_username.strip().lower():
        return None
    f = data.get("f")
    return f if isinstance(f, dict) else None


def verify_session(token: str | None) -> str | None:
    if not token or "." not in token:
        return None
    b64, sig = token.split(".", 1)
    expected = hmac.new(_session_secret(), b64.encode("ascii"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected):
        return None
    try:
        padded = b64 + "=" * (-len(b64) % 4)
        data = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
        if int(data.get("exp", 0)) < int(time.time()):
            return None
        return data.get("u") or None
    except Exception:
        return None
