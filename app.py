# -*- coding: utf-8 -*-
"""域名续期聚合面板 —— 插件式后端。

功能：
- 聚合多个免费域名网站（每个网站一个 provider 适配器）
- 一个网站可配置多个账号，每个账号是独立的数据源（独立标签、独立勾选展示）
- 自动拉取域名 + 到期日 + 剩余天数
- 单个域名手动续期
- 每个域名可开启自动续期（后台定时检查，进入续期窗口自动续）
- 续期日志
"""
import hashlib
import hmac
import json
import os
import secrets
import threading
import time
import uuid
from datetime import datetime

from flask import Flask, jsonify, make_response, request, send_from_directory

from providers import all_providers, get_provider

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.environ.get("DATA_DIR", os.path.join(BASE_DIR, "data"))
CONFIG_PATH = os.path.join(DATA_DIR, "config.json")
LOG_PATH = os.path.join(DATA_DIR, "renew.log")
AUTH_PATH = os.path.join(DATA_DIR, "auth.json")
os.makedirs(DATA_DIR, exist_ok=True)

app = Flask(__name__, static_folder="static")

# ---------------- 访问鉴权（自带登录，保护所有业务接口） ----------------
# 密码以 PBKDF2-HMAC-SHA256 + 随机盐存放于本地 data/auth.json，不存明文；
# 登录后签发随机会话令牌并写入 HttpOnly Cookie，所有业务 /api/* 均校验会话。
COOKIE_NAME = "domainhub_session"
SESSION_TTL = 30 * 24 * 3600
AUTH_PUBLIC = {"/api/auth/status", "/api/auth/setup", "/api/auth/login", "/api/auth/logout"}
_auth_lock = threading.Lock()
_login_fails = {}


def _hash_password(password, salt=None):
    salt = salt or secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt), 200000)
    return salt, dk.hex()


def _load_auth():
    if not os.path.exists(AUTH_PATH):
        return {"salt": "", "hash": "", "sessions": {}}
    try:
        with open(AUTH_PATH, encoding="utf-8") as f:
            a = json.load(f)
        a.setdefault("salt", "")
        a.setdefault("hash", "")
        a.setdefault("sessions", {})
        return a
    except Exception:
        return {"salt": "", "hash": "", "sessions": {}}


def _save_auth(a):
    with _auth_lock:
        tmp = AUTH_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(a, f, ensure_ascii=False)
        os.replace(tmp, AUTH_PATH)


def _purge_sessions(a):
    now = time.time()
    for tok in list(a["sessions"].keys()):
        if a["sessions"][tok] <= now:
            a["sessions"].pop(tok, None)


def _current_token():
    return request.cookies.get(COOKIE_NAME) or request.headers.get("X-DomainHub-Token", "")


def _is_authed():
    tok = _current_token()
    if not tok:
        return False
    a = _load_auth()
    exp = a["sessions"].get(tok, 0)
    if exp <= time.time():
        return False
    return bool(a.get("hash"))


def _issue_session(a):
    _purge_sessions(a)
    tok = secrets.token_urlsafe(32)
    a["sessions"][tok] = time.time() + SESSION_TTL
    # 限制并存会话数，避免长期累积
    if len(a["sessions"]) > 20:
        for k in sorted(a["sessions"], key=lambda x: a["sessions"][x])[:-20]:
            a["sessions"].pop(k, None)
    _save_auth(a)
    return tok


def _session_response(tok):
    resp = make_response(jsonify({"ok": True, "initialized": True, "authenticated": True}))
    resp.set_cookie(COOKIE_NAME, tok, max_age=SESSION_TTL, httponly=True,
                    samesite="Lax", path="/", secure=request.is_secure)
    return resp


def _too_many_attempts():
    key = request.remote_addr or "unknown"
    now = time.time()
    cnt, ts = _login_fails.get(key, (0, 0))
    if now - ts > 300:
        cnt, ts = 0, now
    return cnt >= 15


def _note_fail():
    key = request.remote_addr or "unknown"
    now = time.time()
    cnt, ts = _login_fails.get(key, (0, 0))
    if now - ts > 300:
        cnt = 0
    _login_fails[key] = (cnt + 1, now)


@app.before_request
def _auth_guard():
    if not request.path.startswith("/api/"):
        return None
    if request.path in AUTH_PUBLIC:
        return None
    if _is_authed():
        return None
    return jsonify({"ok": False, "error": "未登录或登录已过期，请先登录", "auth_required": True}), 401


@app.route("/api/auth/status")
def api_auth_status():
    a = _load_auth()
    return jsonify({
        "initialized": bool(a.get("hash")),
        "authenticated": _is_authed(),
    })


@app.route("/api/auth/setup", methods=["POST"])
def api_auth_setup():
    a = _load_auth()
    if a.get("hash"):
        return jsonify({"ok": False, "message": "访问密码已设置，请直接登录"}), 409
    data = request.get_json(force=True) or {}
    pw = str(data.get("password", ""))
    if len(pw) < 8:
        return jsonify({"ok": False, "message": "密码至少需要 8 位"}), 400
    salt, h = _hash_password(pw)
    a["salt"], a["hash"], a["sessions"] = salt, h, {}
    tok = _issue_session(a)
    append_log("INFO", "已初始化访问密码")
    return _session_response(tok)


@app.route("/api/auth/login", methods=["POST"])
def api_auth_login():
    if _too_many_attempts():
        return jsonify({"ok": False, "message": "尝试次数过多，请 5 分钟后再试"}), 429
    a = _load_auth()
    if not a.get("hash"):
        return jsonify({"ok": False, "message": "尚未设置访问密码"}), 400
    data = request.get_json(force=True) or {}
    pw = str(data.get("password", ""))
    _, calc = _hash_password(pw, a["salt"])
    if not hmac.compare_digest(calc, a["hash"]):
        _note_fail()
        append_log("WARN", "登录密码校验失败")
        return jsonify({"ok": False, "message": "密码错误"}), 401
    _login_fails.pop(request.remote_addr or "unknown", None)
    tok = _issue_session(a)
    append_log("INFO", "用户登录成功")
    return _session_response(tok)


@app.route("/api/auth/logout", methods=["POST"])
def api_auth_logout():
    tok = _current_token()
    if tok:
        a = _load_auth()
        a["sessions"].pop(tok, None)
        _save_auth(a)
    resp = make_response(jsonify({"ok": True}))
    resp.delete_cookie(COOKIE_NAME, path="/")
    return resp


@app.route("/api/auth/password", methods=["POST"])
def api_auth_password():
    if not _is_authed():
        return jsonify({"ok": False, "message": "请先登录"}), 401
    a = _load_auth()
    data = request.get_json(force=True) or {}
    old_pw = str(data.get("old_password", ""))
    new_pw = str(data.get("new_password", ""))
    _, calc = _hash_password(old_pw, a["salt"])
    if not hmac.compare_digest(calc, a["hash"]):
        return jsonify({"ok": False, "message": "当前密码不正确"}), 400
    if len(new_pw) < 8:
        return jsonify({"ok": False, "message": "新密码至少需要 8 位"}), 400
    salt, h = _hash_password(new_pw)
    a["salt"], a["hash"], a["sessions"] = salt, h, {}
    tok = _issue_session(a)
    append_log("INFO", "访问密码已修改，其他登录已失效")
    return _session_response(tok)

DEFAULT_SETTINGS = {
    "auto_renew_enabled": True,
    "check_interval_hours": 12,
    "renew_before_days": 0,
}

MANUAL_KEY = "manual"
SEP = "__"  # provider 与 account_id 的分隔符

_config_lock = threading.Lock()


# ---------------- 配置存储与迁移 ----------------

def _field_defs(cls):
    return [{"key": f["key"], "label": f["label"],
             "placeholder": f.get("placeholder", ""), "type": f.get("type", "text")}
            for f in cls.fields]


def _migrate(cfg):
    """旧版单份凭证 -> 账号列表；旧索引键 -> 账号源键。幂等。"""
    accounts = cfg.setdefault("accounts", {})
    creds = cfg.setdefault("credentials", {})
    providers = all_providers()
    for key, cls in providers.items():
        if key == MANUAL_KEY:
            continue
        old = creds.pop(key, None)
        if old and isinstance(old, dict) and not accounts.get(key):
            accounts[key] = [{"id": "default", "label": "默认账号", "creds": dict(old)}]
        accounts.setdefault(key, [])

    ar = cfg.setdefault("auto_renew", {})
    for key in list(ar.keys()):
        if key != MANUAL_KEY and SEP not in key and key in providers:
            ar.setdefault(f"{key}{SEP}default", {}).update(ar.pop(key))
    notes = cfg.setdefault("notes", {})
    for nk in list(notes.keys()):
        if "::" in nk:
            p, rest = nk.split("::", 1)
            if p != MANUAL_KEY and SEP not in p and p in providers:
                notes.setdefault(f"{p}{SEP}default::{rest}", notes.pop(nk))
    st = cfg.setdefault("settings", dict(DEFAULT_SETTINGS))
    if "visible_sources" not in st and isinstance(st.get("visible_providers"), list):
        st["visible_sources"] = [
            (f"{k}{SEP}default" if SEP not in k and k != MANUAL_KEY else k)
            for k in st["visible_providers"]
        ]
    return cfg


def load_config():
    if not os.path.exists(CONFIG_PATH):
        cfg = {"accounts": {}, "credentials": {}, "auto_renew": {},
               "manual_domains": [], "notes": {}, "settings": dict(DEFAULT_SETTINGS)}
    else:
        try:
            with open(CONFIG_PATH, encoding="utf-8") as f:
                cfg = json.load(f)
        except Exception:
            cfg = {}
        cfg.setdefault("accounts", {})
        cfg.setdefault("credentials", {})
        cfg.setdefault("auto_renew", {})
        cfg.setdefault("manual_domains", [])
        cfg.setdefault("notes", {})
        cfg.setdefault("settings", dict(DEFAULT_SETTINGS))
    for k, v in DEFAULT_SETTINGS.items():
        cfg["settings"].setdefault(k, v)
    return _migrate(cfg)


def save_config(cfg):
    with _config_lock:
        tmp = CONFIG_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
        os.replace(tmp, CONFIG_PATH)


# ---------------- 账号 / 数据源 ----------------

def accounts_of(cfg, provider):
    return cfg["accounts"].get(provider, [])


def find_account(cfg, provider, acct_id):
    for a in accounts_of(cfg, provider):
        if a.get("id") == acct_id:
            return a
    return None


def account_creds(cfg, provider, acct_id):
    a = find_account(cfg, provider, acct_id)
    return dict(a.get("creds", {})) if a else {}


def source_list(cfg):
    """所有数据源：每个账号一个，外加未配账号网站的占位源与手工录入。"""
    providers = all_providers()
    out = []
    for key, cls in providers.items():
        if key == MANUAL_KEY:
            continue
        accts = accounts_of(cfg, key)
        for a in accts:
            c = a.get("creds", {})
            configured = all(bool(c.get(f["key"])) for f in cls.fields) if cls.fields else True
            label = a.get("label") or a["id"]
            out.append({
                "key": f"{key}{SEP}{a['id']}",
                "provider": key, "provider_name": cls.name,
                "account_id": a["id"], "label": label,
                "name": (f"{cls.name} · {label}" if len(accts) > 1 else cls.name),
                "fields": _field_defs(cls), "configured": configured,
                "default_window": cls.default_window,
                "is_manual": False, "placeholder": False,
            })
        if not accts:
            out.append({
                "key": key, "provider": key, "provider_name": cls.name,
                "account_id": None, "label": "", "name": cls.name,
                "fields": _field_defs(cls), "configured": False,
                "default_window": cls.default_window,
                "is_manual": False, "placeholder": True,
            })
    m = providers.get(MANUAL_KEY)
    if m:
        out.append({
            "key": MANUAL_KEY, "provider": MANUAL_KEY, "provider_name": m.name,
            "account_id": None, "label": "", "name": m.name,
            "fields": [], "configured": True, "default_window": m.default_window,
            "is_manual": True, "placeholder": False,
        })
    return out


def source_map(cfg):
    return {s["key"]: s for s in source_list(cfg)}


def visible_source_keys(cfg):
    keys = cfg["settings"].get("visible_sources")
    if not isinstance(keys, list):
        return [s["key"] for s in source_list(cfg)]
    valid = {s["key"] for s in source_list(cfg)}
    return [k for k in keys if k in valid]


def make_provider(key, cfg):
    """按数据源 key 实例化对应账号的 provider。"""
    providers = all_providers()
    if key == MANUAL_KEY:
        return providers[MANUAL_KEY]({"domains": cfg["manual_domains"]})
    s = source_map(cfg).get(key)
    if not s or s.get("placeholder"):
        return None
    cls = providers.get(s["provider"])
    if not cls:
        return None
    return cls(account_creds(cfg, s["provider"], s["account_id"]))


def parse_source(key):
    """返回 (provider, account_id)；占位源/手工录入的 account_id 为 None。"""
    if key == MANUAL_KEY:
        return MANUAL_KEY, None
    if SEP in key:
        p, a = key.split(SEP, 1)
        return p, a
    return key, None


def append_log(level, msg):
    line = f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] [{level}] {msg}\n"
    with open(LOG_PATH, "a", encoding="utf-8") as f:
        f.write(line)
    print(line, end="")


# ---------------- 前端 ----------------

@app.route("/")
def index():
    return send_from_directory(os.path.join(BASE_DIR, "templates"), "index.html")


# ---------------- 数据源元信息 ----------------

@app.route("/api/providers")
def api_providers():
    """返回所有账号源（前端标签、勾选、配置入口都基于它）。"""
    return jsonify(source_list(load_config()))


@app.route("/api/provider-types")
def api_provider_types():
    """真实网站类型（新增账号时用）。"""
    out = []
    for key, cls in all_providers().items():
        if key == MANUAL_KEY:
            continue
        out.append({"key": key, "name": cls.name, "fields": _field_defs(cls)})
    return jsonify(out)


# ---------------- 账号管理 ----------------

@app.route("/api/accounts", methods=["GET", "POST"])
def api_accounts():
    cfg = load_config()
    if request.method == "GET":
        out = []
        for key, cls in all_providers().items():
            if key == MANUAL_KEY:
                continue
            for a in accounts_of(cfg, key):
                c = a.get("creds", {})
                out.append({
                    "key": f"{key}{SEP}{a['id']}",
                    "provider": key, "provider_name": cls.name,
                    "account_id": a["id"], "label": a.get("label") or a["id"],
                    "configured": all(bool(c.get(f["key"])) for f in cls.fields) if cls.fields else True,
                })
        return jsonify(out)

    data = request.get_json(force=True) or {}
    provider = str(data.get("provider", "")).strip()
    cls = all_providers().get(provider)
    if not cls or provider == MANUAL_KEY:
        return jsonify({"ok": False, "message": "未知的网站类型"}), 400
    label = str(data.get("label", "")).strip() or f"账号{len(accounts_of(cfg, provider)) + 1}"
    if any(a.get("label") == label for a in accounts_of(cfg, provider)):
        return jsonify({"ok": False, "message": "该网站下已有同名账号，请换个名称"}), 400
    creds = {f["key"]: str(data.get(f["key"], "")).strip() for f in cls.fields}
    if not all(creds.get(f["key"]) for f in cls.fields):
        return jsonify({"ok": False, "message": "请填写完整的凭证字段"}), 400
    acct_id = uuid.uuid4().hex[:8]
    cfg["accounts"].setdefault(provider, []).append(
        {"id": acct_id, "label": label, "creds": creds})
    save_config(cfg)
    append_log("INFO", f"新增账号 {cls.name} · {label}")
    return jsonify({"ok": True, "key": f"{provider}{SEP}{acct_id}"})


@app.route("/api/accounts/delete", methods=["POST"])
def api_account_delete():
    data = request.get_json(force=True) or {}
    provider = str(data.get("provider", "")).strip()
    acct_id = str(data.get("account_id", "")).strip()
    cfg = load_config()
    before = len(accounts_of(cfg, provider))
    cfg["accounts"][provider] = [a for a in accounts_of(cfg, provider) if a.get("id") != acct_id]
    if len(cfg["accounts"][provider]) == before:
        return jsonify({"ok": False, "message": "账号不存在"}), 404
    key = f"{provider}{SEP}{acct_id}"
    cfg["auto_renew"].pop(key, None)
    for nk in list(cfg["notes"].keys()):
        if nk.startswith(f"{key}::"):
            cfg["notes"].pop(nk, None)
    if isinstance(cfg["settings"].get("visible_sources"), list):
        cfg["settings"]["visible_sources"] = [k for k in cfg["settings"]["visible_sources"] if k != key]
    invalidate_domain_cache(key)
    save_config(cfg)
    append_log("INFO", f"删除账号 {provider}/{acct_id}")
    return jsonify({"ok": True})


@app.route("/api/config/<key>", methods=["GET", "POST"])
def api_config(key):
    """查看/更新某个账号源的凭证。占位源 POST 时创建该站第一个账号。"""
    cfg = load_config()
    provider, acct_id = parse_source(key)
    cls = all_providers().get(provider)
    if not cls or provider == MANUAL_KEY:
        return jsonify({"ok": False, "message": "该数据源无需配置密钥"}), 400

    if request.method == "GET":
        creds = account_creds(cfg, provider, acct_id)
        masked = {k: (v[:4] + "****" + v[-4:]) if len(v) > 8 else ("****" if v else "")
                  for k, v in creds.items()}
        a = find_account(cfg, provider, acct_id)
        return jsonify({"label": (a or {}).get("label", ""), "credentials": masked})

    data = request.get_json(force=True) or {}
    label = str(data.get("label", "")).strip()
    fields = {f["key"]: str(data.get(f["key"], "")).strip() for f in cls.fields}
    if acct_id is None:  # 占位源：创建第一个账号
        if not all(fields.get(f["key"]) for f in cls.fields):
            return jsonify({"ok": False, "message": "请填写完整的凭证字段"}), 400
        acct_id = uuid.uuid4().hex[:8]
        cfg["accounts"].setdefault(provider, []).append({
            "id": acct_id, "label": label or "默认账号", "creds": fields})
        new_key = f"{provider}{SEP}{acct_id}"
    else:
        a = find_account(cfg, provider, acct_id)
        if not a:
            return jsonify({"ok": False, "message": "账号不存在"}), 404
        if label and any(a.get("label") == label and a["id"] != acct_id
                         for a in accounts_of(cfg, provider)):
            return jsonify({"ok": False, "message": "该网站下已有同名账号，请换个名称"}), 400
        for k, v in fields.items():
            if v:
                a["creds"][k] = v
        if label:
            a["label"] = label
        new_key = key
    save_config(cfg)
    invalidate_domain_cache(new_key)
    append_log("INFO", f"更新 {provider}/{acct_id} 凭证配置")
    return jsonify({"ok": True, "key": new_key})


@app.route("/api/config/<key>/test", methods=["POST"])
def api_config_test(key):
    cfg = load_config()
    if key == MANUAL_KEY:
        return jsonify({"ok": True, "message": f"手工录入模式，共 {len(cfg['manual_domains'])} 个域名，无需密钥"})
    try:
        p = make_provider(key, cfg)
        if p is None:
            return jsonify({"ok": False, "message": "该账号尚未配置密钥"})
        return jsonify(p.check())
    except Exception as e:
        return jsonify({"ok": False, "message": str(e)})


@app.route("/api/config/<key>/delete", methods=["POST"])
def api_config_delete(key):
    provider, acct_id = parse_source(key)
    if acct_id is None:
        return jsonify({"ok": False, "message": "该数据源没有可删除的账号"}), 400
    return api_account_delete_impl(provider, acct_id)


def api_account_delete_impl(provider, acct_id):
    cfg = load_config()
    before = len(accounts_of(cfg, provider))
    cfg["accounts"][provider] = [a for a in accounts_of(cfg, provider) if a.get("id") != acct_id]
    if len(cfg["accounts"][provider]) == before:
        return jsonify({"ok": False, "message": "账号不存在"}), 404
    key = f"{provider}{SEP}{acct_id}"
    cfg["auto_renew"].pop(key, None)
    for nk in list(cfg["notes"].keys()):
        if nk.startswith(f"{key}::"):
            cfg["notes"].pop(nk, None)
    invalidate_domain_cache(key)
    save_config(cfg)
    append_log("INFO", f"删除 {key} 凭证配置")
    return jsonify({"ok": True})


# ---------------- 域名列表（缓存） ----------------

_domain_cache = {}  # source key -> {"time": ts, "domains": [...], "error": str|None}


def invalidate_domain_cache(key=None):
    if key is None:
        _domain_cache.clear()
    else:
        _domain_cache.pop(key, None)


def fetch_domains(key, force=False):
    cfg = load_config()
    now = time.time()
    cached = _domain_cache.get(key)
    if not force and cached and now - cached["time"] < 300:
        return cached
    try:
        provider = make_provider(key, cfg)
        domains = provider.list_domains() if provider else []
        entry = {"time": now, "domains": domains, "error": None}
    except Exception as e:
        entry = {"time": now, "domains": cached["domains"] if cached else [], "error": str(e)}
        append_log("ERROR", f"{key} 拉取域名失败: {e}")
    _domain_cache[key] = entry
    return entry


@app.route("/api/domains")
def api_domains():
    key = request.args.get("provider") or request.args.get("source")
    force = request.args.get("force") == "1"
    if not key:
        return jsonify({"error": "缺少 provider 参数"}), 400
    cfg = load_config()
    entry = fetch_domains(key, force=force)
    auto = cfg["auto_renew"].get(key, {})
    notes = cfg.get("notes", {})
    s = source_map(cfg).get(key, {})
    domains = []
    for d in entry["domains"]:
        domains.append({
            **d,
            "source": key,
            "provider": key,
            "provider_name": s.get("name") or s.get("provider_name", ""),
            "auto_renew": bool(auto.get(d["id"], False)),
            "note": notes.get(f"{key}::{d['id']}", d.get("note", "")),
        })
    return jsonify({"provider": key, "domains": domains, "error": entry["error"], "updated_at": entry["time"]})


@app.route("/api/domains/all")
def api_domains_all():
    cfg = load_config()
    force = request.args.get("force") == "1"
    all_domains = []
    errors = []
    notes = cfg.get("notes", {})
    visible = visible_source_keys(cfg)
    for s in source_list(cfg):
        key = s["key"]
        if key not in visible or s.get("placeholder") or not s["configured"]:
            continue
        entry = fetch_domains(key, force=force)
        if entry["error"]:
            errors.append({"provider": key, "name": s["name"], "error": entry["error"]})
        auto = cfg["auto_renew"].get(key, {})
        for d in entry["domains"]:
            all_domains.append({
                **d,
                "source": key,
                "provider": key,
                "provider_name": s["provider_name"],
                "account_label": s["label"],
                "source_name": s["name"],
                "auto_renew": bool(auto.get(d["id"], False)),
                "note": notes.get(f"{key}::{d['id']}", d.get("note", "")),
            })
    return jsonify({"domains": all_domains, "errors": errors, "updated_at": time.time()})


# ---------------- 手动续期 ----------------

@app.route("/api/renew", methods=["POST"])
def api_renew():
    data = request.get_json(force=True) or {}
    key = data.get("provider") or data.get("source")
    domain_id = data.get("id")
    domain_name = data.get("name", domain_id)
    if not key or not domain_id:
        return jsonify({"ok": False, "message": "缺少参数"}), 400
    cfg = load_config()
    try:
        provider = make_provider(key, cfg)
        if provider is None:
            return jsonify({"ok": False, "message": "该数据源未配置"})
        res = provider.renew(domain_id)
        if key == MANUAL_KEY:
            save_config(cfg)
        append_log("INFO" if res.get("ok") else "WARN",
                   f"手动续期 {key}/{domain_name}: {res.get('message')}")
        fetch_domains(key, force=True)
        return jsonify(res)
    except Exception as e:
        append_log("ERROR", f"手动续期 {key}/{domain_name} 异常: {e}")
        return jsonify({"ok": False, "message": str(e)})


# ---------------- 自动续期开关 ----------------

@app.route("/api/autorenew", methods=["GET", "POST"])
def api_autorenew():
    cfg = load_config()
    if request.method == "GET":
        return jsonify({"domains": cfg["auto_renew"], "settings": cfg["settings"]})
    data = request.get_json(force=True) or {}
    key = data.get("provider") or data.get("source")
    domain_id = data.get("id")
    enabled = bool(data.get("enabled"))
    if not key or not domain_id:
        return jsonify({"ok": False, "message": "缺少参数"}), 400
    cfg["auto_renew"].setdefault(key, {})[domain_id] = enabled
    save_config(cfg)
    append_log("INFO", f"自动续期开关 {key}/{domain_id} = {enabled}")
    return jsonify({"ok": True})


# ---------------- 域名备注 ----------------

@app.route("/api/note", methods=["POST", "DELETE"])
def api_note():
    data = request.get_json(force=True) or {}
    key = data.get("provider") or data.get("source")
    domain_id = data.get("id")
    if not key or not domain_id:
        return jsonify({"ok": False, "message": "缺少参数"}), 400
    cfg = load_config()
    note_key = f"{key}::{domain_id}"
    if request.method == "DELETE":
        cfg["notes"].pop(note_key, None)
    else:
        note = str(data.get("note", "")).strip()
        if note:
            cfg["notes"][note_key] = note
        else:
            cfg["notes"].pop(note_key, None)
    save_config(cfg)
    invalidate_domain_cache(key)
    return jsonify({"ok": True})


# ---------------- 手工录入域名管理 ----------------

@app.route("/api/manual", methods=["GET", "POST", "PUT", "DELETE"])
def api_manual():
    cfg = load_config()
    if request.method == "GET":
        return jsonify({"domains": cfg["manual_domains"]})
    data = request.get_json(force=True) or {}

    if request.method == "POST":
        name = str(data.get("name", "")).strip()
        if not name:
            return jsonify({"ok": False, "message": "域名不能为空"}), 400
        item = {
            "id": uuid.uuid4().hex[:12],
            "name": name,
            "site": str(data.get("site", "")).strip(),
            "expiry_date": str(data.get("expiry_date", "")).strip(),
            "note": str(data.get("note", "")).strip(),
            "renewed_at": None,
        }
        cfg["manual_domains"].append(item)
        if item["note"]:
            cfg["notes"][f"manual::{item['id']}"] = item["note"]
        save_config(cfg)
        invalidate_domain_cache(MANUAL_KEY)
        append_log("INFO", f"手工录入域名: {name}")
        return jsonify({"ok": True, "domain": item})

    domain_id = data.get("id")
    if request.method == "PUT":
        found = False
        for d in cfg["manual_domains"]:
            if str(d.get("id")) == str(domain_id):
                for f in ("name", "site", "expiry_date", "note"):
                    if f in data:
                        d[f] = str(data[f]).strip()
                if "note" in data:
                    nk = f"manual::{d['id']}"
                    if d["note"]:
                        cfg["notes"][nk] = d["note"]
                    else:
                        cfg["notes"].pop(nk, None)
                found = True
                break
        if not found:
            return jsonify({"ok": False, "message": "域名不存在"}), 404
        save_config(cfg)
        invalidate_domain_cache(MANUAL_KEY)
        append_log("INFO", f"编辑手工域名: {domain_id}")
        return jsonify({"ok": True})

    if request.method == "DELETE":
        before = len(cfg["manual_domains"])
        cfg["manual_domains"] = [d for d in cfg["manual_domains"] if str(d.get("id")) != str(domain_id)]
        if len(cfg["manual_domains"]) == before:
            return jsonify({"ok": False, "message": "域名不存在"}), 404
        cfg["auto_renew"].pop(MANUAL_KEY, {}).pop(str(domain_id), None)
        cfg["notes"].pop(f"manual::{domain_id}", None)
        save_config(cfg)
        invalidate_domain_cache(MANUAL_KEY)
        append_log("INFO", f"删除手工域名: {domain_id}")
        return jsonify({"ok": True})


# ---------------- 全局设置 ----------------

@app.route("/api/settings", methods=["POST"])
def api_settings():
    data = request.get_json(force=True) or {}
    cfg = load_config()
    for k in DEFAULT_SETTINGS:
        if k in data:
            cfg["settings"][k] = data[k]
    if "visible_sources" in data and isinstance(data["visible_sources"], list):
        valid = {s["key"] for s in source_list(cfg)}
        cfg["settings"]["visible_sources"] = [str(k) for k in data["visible_sources"] if str(k) in valid]
    save_config(cfg)
    append_log("INFO", f"更新全局设置: {data}")
    return jsonify({"ok": True, "settings": cfg["settings"]})


# ---------------- 日志 ----------------

@app.route("/api/logs")
def api_logs():
    lines = []
    if os.path.exists(LOG_PATH):
        with open(LOG_PATH, encoding="utf-8") as f:
            lines = f.readlines()
    return jsonify({"lines": lines[-200:]})


# ---------------- 自动续期调度器 ----------------

def _auto_renew_worker():
    append_log("INFO", "自动续期调度器已启动")
    while True:
        try:
            cfg = load_config()
            settings = cfg["settings"]
            if settings.get("auto_renew_enabled", True):
                interval = max(1, int(settings.get("check_interval_hours", 12)))
                for key, domain_map in cfg["auto_renew"].items():
                    enabled_ids = [did for did, on in domain_map.items() if on]
                    if not enabled_ids:
                        continue
                    entry = fetch_domains(key, force=True)
                    if entry["error"]:
                        continue
                    provider = make_provider(key, cfg)
                    if provider is None:
                        continue
                    window = settings.get("renew_before_days") or provider.default_window
                    manual_changed = False
                    for d in entry["domains"]:
                        if d["id"] not in enabled_ids or d.get("days_remaining") is None:
                            continue
                        if d["days_remaining"] > window:
                            continue
                        res = provider.renew(d["id"])
                        if key == MANUAL_KEY and res.get("ok"):
                            manual_changed = True
                        append_log("AUTO" if res.get("ok") else "WARN",
                                   f"自动续期 {key}/{d['name']} (剩余{d['days_remaining']}天): {res.get('message')}")
                    if manual_changed:
                        save_config(cfg)
                    fetch_domains(key, force=True)
            else:
                interval = 6
            time.sleep(interval * 3600)
        except Exception as e:
            append_log("ERROR", f"调度器异常: {e}")
            time.sleep(300)


if __name__ == "__main__":
    threading.Thread(target=_auto_renew_worker, daemon=True).start()
    app.run(host="0.0.0.0", port=5000, debug=False)
