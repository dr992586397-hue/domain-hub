# -*- coding: utf-8 -*-
"""域名续期聚合面板 —— 插件式后端。

功能：
- 聚合多个免费域名网站（每个网站一个 provider 适配器）
- 自动拉取域名 + 到期日 + 剩余天数
- 单个域名手动续期
- 每个域名可开启自动续期（后台定时检查，进入续期窗口自动续）
- 续期日志
"""
import json
import os
import threading
import time
from datetime import datetime

from flask import Flask, jsonify, request, send_from_directory

from providers import all_providers, get_provider

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.environ.get("DATA_DIR", os.path.join(BASE_DIR, "data"))
CONFIG_PATH = os.path.join(DATA_DIR, "config.json")
LOG_PATH = os.path.join(DATA_DIR, "renew.log")
os.makedirs(DATA_DIR, exist_ok=True)

app = Flask(__name__, static_folder="static")

# 自动续期默认配置
DEFAULT_SETTINGS = {
    "auto_renew_enabled": True,
    "check_interval_hours": 12,
    "renew_before_days": 0,  # 0 = 用各 provider 默认窗口；>0 = 全局覆盖
}

_config_lock = threading.Lock()


# ---------------- 配置存储 ----------------

def load_config():
    if not os.path.exists(CONFIG_PATH):
        return {"credentials": {}, "auto_renew": {}, "manual_domains": [], "notes": {}, "settings": dict(DEFAULT_SETTINGS)}
    try:
        with open(CONFIG_PATH, encoding="utf-8") as f:
            cfg = json.load(f)
    except Exception:
        cfg = {}
    cfg.setdefault("credentials", {})
    cfg.setdefault("auto_renew", {})
    cfg.setdefault("manual_domains", [])
    cfg.setdefault("notes", {})
    cfg.setdefault("settings", dict(DEFAULT_SETTINGS))
    for k, v in DEFAULT_SETTINGS.items():
        cfg["settings"].setdefault(k, v)
    return cfg


def save_config(cfg):
    with _config_lock:
        tmp = CONFIG_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
        os.replace(tmp, CONFIG_PATH)


def visible_provider_keys(cfg):
    """用户选择展示的 provider；未设置（None）时默认全部展示。"""
    keys = cfg.get("settings", {}).get("visible_providers")
    if not isinstance(keys, list):
        return list(all_providers().keys())
    valid = set(all_providers().keys())
    return [k for k in keys if k in valid]


def append_log(level, msg):
    line = f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] [{level}] {msg}\n"
    with open(LOG_PATH, "a", encoding="utf-8") as f:
        f.write(line)
    print(line, end="")


# ---------------- 前端 ----------------

@app.route("/")
def index():
    return send_from_directory(os.path.join(BASE_DIR, "templates"), "index.html")


# ---------------- Provider 元信息 ----------------

@app.route("/api/providers")
def api_providers():
    cfg = load_config()
    result = []
    for key, cls in all_providers().items():
        creds = cfg["credentials"].get(key, {})
        configured = all(bool(creds.get(f["key"])) for f in cls.fields) if cls.fields else True
        result.append({
            "key": key,
            "name": cls.name,
            "fields": [{"key": f["key"], "label": f["label"], "placeholder": f.get("placeholder", ""), "type": f.get("type", "text")} for f in cls.fields],
            "configured": configured,
            "default_window": cls.default_window,
        })
    return jsonify(result)


@app.route("/api/config/<key>", methods=["GET", "POST"])
def api_config(key):
    cfg = load_config()
    if request.method == "GET":
        creds = cfg["credentials"].get(key, {})
        # 密钥脱敏返回
        masked = {}
        for k, v in creds.items():
            masked[k] = (v[:4] + "****" + v[-4:]) if len(v) > 8 else ("****" if v else "")
        return jsonify(masked)
    data = request.get_json(force=True) or {}
    cfg["credentials"].setdefault(key, {}).update(data)
    save_config(cfg)
    append_log("INFO", f"更新 {key} 凭证配置")
    return jsonify({"ok": True})


@app.route("/api/config/<key>/test", methods=["POST"])
def api_config_test(key):
    cfg = load_config()
    creds = cfg["credentials"].get(key, {})
    if key == "manual":
        return jsonify({"ok": True, "message": f"手工录入模式，共 {len(cfg['manual_domains'])} 个域名，无需密钥"})
    try:
        provider = get_provider(key, creds)
        res = provider.check()
        return jsonify(res)
    except Exception as e:
        return jsonify({"ok": False, "message": str(e)})


@app.route("/api/config/<key>/delete", methods=["POST"])
def api_config_delete(key):
    cfg = load_config()
    cfg["credentials"].pop(key, None)
    cfg["auto_renew"].pop(key, None)
    save_config(cfg)
    append_log("INFO", f"删除 {key} 凭证配置")
    return jsonify({"ok": True})


# ---------------- 域名列表（缓存） ----------------

_domain_cache = {}  # key -> {"time": ts, "domains": [...], "error": str|None}


def invalidate_domain_cache(key=None):
    """数据变更后清缓存，避免前端拿到旧列表。key=None 清全部。"""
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
    creds = cfg["credentials"].get(key, {})
    # 手工录入：不请求网络，直接把本地域名列表注入 provider
    if key == "manual":
        creds = {**creds, "domains": cfg["manual_domains"]}
    try:
        provider = get_provider(key, creds)
        domains = provider.list_domains()
        entry = {"time": now, "domains": domains, "error": None}
    except Exception as e:
        entry = {"time": now, "domains": cached["domains"] if cached else [], "error": str(e)}
        append_log("ERROR", f"{key} 拉取域名失败: {e}")
    _domain_cache[key] = entry
    return entry


@app.route("/api/domains")
def api_domains():
    key = request.args.get("provider")
    force = request.args.get("force") == "1"
    if not key:
        return jsonify({"error": "缺少 provider 参数"}), 400
    cfg = load_config()
    entry = fetch_domains(key, force=force)
    auto = cfg["auto_renew"].get(key, {})
    notes = cfg.get("notes", {})
    domains = []
    for d in entry["domains"]:
        domains.append({
            **d,
            "auto_renew": bool(auto.get(d["id"], False)),
            "note": notes.get(f"{key}::{d['id']}", d.get("note", "")),
        })
    return jsonify({"provider": key, "domains": domains, "error": entry["error"], "updated_at": entry["time"]})


@app.route("/api/domains/all")
def api_domains_all():
    """聚合所有已配置网站的域名，统一在一页展示。"""
    cfg = load_config()
    force = request.args.get("force") == "1"
    all_domains = []
    errors = []
    notes = cfg.get("notes", {})
    visible = visible_provider_keys(cfg)
    for key, cls in all_providers().items():
        if key not in visible:
            continue
        creds = cfg["credentials"].get(key, {})
        # 需要凭证但没配齐的网站跳过（无字段的 provider 视为已配置）
        if cls.fields and not all(creds.get(f["key"]) for f in cls.fields):
            continue
        entry = fetch_domains(key, force=force)
        if entry["error"]:
            errors.append({"provider": key, "name": cls.name, "error": entry["error"]})
        auto = cfg["auto_renew"].get(key, {})
        for d in entry["domains"]:
            all_domains.append({
                **d,
                "provider": key,
                "provider_name": cls.name,
                "auto_renew": bool(auto.get(d["id"], False)),
                "note": notes.get(f"{key}::{d['id']}", d.get("note", "")),
            })
    return jsonify({
        "domains": all_domains,
        "errors": errors,
        "updated_at": time.time(),
    })


# ---------------- 手动续期 ----------------

@app.route("/api/renew", methods=["POST"])
def api_renew():
    data = request.get_json(force=True) or {}
    key = data.get("provider")
    domain_id = data.get("id")
    domain_name = data.get("name", domain_id)
    if not key or not domain_id:
        return jsonify({"ok": False, "message": "缺少参数"}), 400
    cfg = load_config()
    creds = cfg["credentials"].get(key, {})
    if key == "manual":
        creds = {**creds, "domains": cfg["manual_domains"]}
    try:
        provider = get_provider(key, creds)
        res = provider.renew(domain_id)
        if key == "manual":
            save_config(cfg)  # 手工续期改动了到期日，持久化
        append_log("INFO" if res.get("ok") else "WARN",
                   f"手动续期 {key}/{domain_name}: {res.get('message')}")
        fetch_domains(key, force=True)  # 刷新缓存
        return jsonify(res)
    except Exception as e:
        append_log("ERROR", f"手动续期 {key}/{domain_name} 异常: {e}")
        return jsonify({"ok": False, "message": str(e)})


# ---------------- 自动续期开关（按域名） ----------------

@app.route("/api/autorenew", methods=["GET", "POST"])
def api_autorenew():
    cfg = load_config()
    if request.method == "GET":
        return jsonify({"domains": cfg["auto_renew"], "settings": cfg["settings"]})
    data = request.get_json(force=True) or {}
    key = data.get("provider")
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
    """给任意域名（含自动获取的）加备注，key = 网站::域名ID。"""
    data = request.get_json(force=True) or {}
    key = data.get("provider")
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
    invalidate_domain_cache(key)  # 备注变了要刷新列表
    return jsonify({"ok": True})


# ---------------- 手工录入域名管理 ----------------

@app.route("/api/manual", methods=["GET", "POST", "PUT", "DELETE"])
def api_manual():
    cfg = load_config()
    if request.method == "GET":
        return jsonify({"domains": cfg["manual_domains"]})
    data = request.get_json(force=True) or {}

    if request.method == "POST":  # 新增
        name = str(data.get("name", "")).strip()
        if not name:
            return jsonify({"ok": False, "message": "域名不能为空"}), 400
        import uuid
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
        invalidate_domain_cache("manual")
        append_log("INFO", f"手工录入域名: {name}")
        return jsonify({"ok": True, "domain": item})

    domain_id = data.get("id")
    if request.method == "PUT":  # 编辑
        found = False
        for d in cfg["manual_domains"]:
            if str(d.get("id")) == str(domain_id):
                for f in ("name", "site", "expiry_date", "note"):
                    if f in data:
                        d[f] = str(data[f]).strip()
                # 备注同步到统一 notes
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
        invalidate_domain_cache("manual")
        append_log("INFO", f"编辑手工域名: {domain_id}")
        return jsonify({"ok": True})

    if request.method == "DELETE":  # 删除
        before = len(cfg["manual_domains"])
        cfg["manual_domains"] = [d for d in cfg["manual_domains"] if str(d.get("id")) != str(domain_id)]
        if len(cfg["manual_domains"]) == before:
            return jsonify({"ok": False, "message": "域名不存在"}), 404
        cfg["auto_renew"].pop("manual", {}).pop(str(domain_id), None)
        cfg["notes"].pop(f"manual::{domain_id}", None)
        save_config(cfg)
        invalidate_domain_cache("manual")
        append_log("INFO", f"删除手工域名: {domain_id}")
        return jsonify({"ok": True})


@app.route("/api/settings", methods=["POST"])
def api_settings():
    data = request.get_json(force=True) or {}
    cfg = load_config()
    for k in DEFAULT_SETTINGS:
        if k in data:
            cfg["settings"][k] = data[k]
    if "visible_providers" in data and isinstance(data["visible_providers"], list):
        valid = set(all_providers().keys())
        cfg["settings"]["visible_providers"] = [str(k) for k in data["visible_providers"] if str(k) in valid]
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
                # 检查每个已配置且开启自动续期的域名
                for key, domain_map in cfg["auto_renew"].items():
                    enabled_ids = [did for did, on in domain_map.items() if on]
                    if not enabled_ids:
                        continue
                    entry = fetch_domains(key, force=True)
                    if entry["error"]:
                        continue
                    pcreds = cfg["credentials"].get(key, {})
                    if key == "manual":
                        pcreds = {**pcreds, "domains": cfg["manual_domains"]}
                    provider = get_provider(key, pcreds)
                    window = settings.get("renew_before_days") or provider.default_window
                    manual_changed = False
                    for d in entry["domains"]:
                        if d["id"] not in enabled_ids:
                            continue
                        days = d.get("days_remaining")
                        if days is None:
                            continue
                        if days > window:
                            continue
                        # 进入窗口，执行续期
                        res = provider.renew(d["id"])
                        if key == "manual" and res.get("ok"):
                            manual_changed = True
                        append_log("AUTO" if res.get("ok") else "WARN",
                                   f"自动续期 {key}/{d['name']} (剩余{days}天): {res.get('message')}")
                    if manual_changed:
                        save_config(cfg)  # 手工域名的自动续期改动需持久化
                    fetch_domains(key, force=True)
            else:
                interval = 6  # 关闭时低频检查配置变化
            time.sleep(interval * 3600)
        except Exception as e:
            append_log("ERROR", f"调度器异常: {e}")
            time.sleep(300)


if __name__ == "__main__":
    threading.Thread(target=_auto_renew_worker, daemon=True).start()
    app.run(host="0.0.0.0", port=5000, debug=False)
