"""DigitalPlat 免费域名适配器。

依据社区开源续期脚本逆向的官方 Domain API：
  API_BASE = https://domain-api.digitalplat.org/api/v1
  列域名: GET  /domains
  详情:   GET  /domains/{domain}
  续期:   POST /domains/{domain}/renew  {"renewal_type":"free","years":1}
  认证:   Authorization: Bearer <dp_live_... Token>
  API 前有 Cloudflare JS challenge，用 cloudscraper 处理。
  免费续期窗口：到期前 120 天。
"""
import urllib.parse
from datetime import datetime, timezone

import cloudscraper

from .base import BaseProvider

API_BASE = "https://domain-api.digitalplat.org/api/v1"


class DigitalPlatProvider(BaseProvider):
    key = "digitalplat"
    name = "DigitalPlat"
    fields = [
        {"key": "api_token", "label": "API Token", "placeholder": "dp_live_... 开头，在后台 API Keys 页生成", "type": "password"},
    ]
    default_window = 120

    def __init__(self, creds):
        super().__init__(creds)
        self._scraper = None

    def _session(self):
        if self._scraper is None:
            self._scraper = cloudscraper.create_scraper(
                browser={"browser": "chrome", "platform": "windows", "mobile": False}
            )
        return self._scraper

    def _headers(self):
        return {
            "Authorization": f"Bearer {self.creds.get('api_token', '')}",
            "Accept": "application/json",
            "Content-Type": "application/json",
        }

    def _request(self, path, method="GET", payload=None):
        url = f"{API_BASE}{path}"
        r = self._session().request(method, url, json=payload, headers=self._headers(), timeout=40)
        if r.status_code >= 400:
            raise RuntimeError(f"HTTP {r.status_code}: {r.text[:200]}")
        if not r.text:
            return {}
        data = r.json()
        # 兼容 {"success":false} 与 {"data": ...} 包装
        if isinstance(data, dict):
            if data.get("success") is False:
                raise RuntimeError(str(data.get("error") or data.get("message") or data))
            if "data" in data:
                return data["data"]
        return data

    @staticmethod
    def _parse_date(value):
        if not value:
            return None, None
        text = str(value).strip()
        try:
            if len(text) == 8 and text.isdigit():
                dt = datetime.strptime(text, "%Y%m%d").replace(tzinfo=timezone.utc)
            elif len(text) == 10:
                dt = datetime.strptime(text, "%Y-%m-%d").replace(tzinfo=timezone.utc)
            elif text.endswith("Z"):
                dt = datetime.fromisoformat(text[:-1] + "+00:00")
            else:
                dt = datetime.fromisoformat(text)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
            dt = dt.astimezone(timezone.utc)
            days = (dt.date() - datetime.now(timezone.utc).date()).days
            return dt.date().isoformat(), days
        except Exception:
            return None, None

    @staticmethod
    def _pick(raw, keys):
        for k in keys:
            if raw.get(k) not in (None, ""):
                return raw.get(k)
        return None

    def list_domains(self):
        data = self._request("/domains")
        domains = data.get("domains") if isinstance(data, dict) else data
        if not isinstance(domains, list):
            raise RuntimeError(f"域名列表响应异常: {str(data)[:200]}")

        result = []
        for raw in domains:
            if not isinstance(raw, dict):
                continue
            name = self._pick(raw, ("domain", "name", "full_domain"))
            if not name:
                continue
            expiry_raw = self._pick(raw, ("expiry_date", "expires_at", "expiryDate", "expiresAt", "expiration_date"))
            expiry, days = self._parse_date(expiry_raw)
            can_renew = self._pick(raw, ("can_free_renew", "can_renew", "renewable"))
            if isinstance(can_renew, str):
                can_renew = can_renew.strip().lower() in ("1", "true", "yes", "y")
            elif can_renew is not None:
                can_renew = bool(can_renew)
            # 兜底：接口没给 can_renew 时按窗口判断
            if can_renew is None and days is not None:
                can_renew = days <= self.default_window
            result.append({
                "id": name,
                "name": name,
                "expiry_date": expiry,
                "days_remaining": days,
                "status": None if raw.get("status") is None else str(raw.get("status")),
                "can_renew": can_renew,
            })
        return result

    def renew(self, domain_id):
        encoded = urllib.parse.quote(domain_id, safe="")
        data = self._request(
            f"/domains/{encoded}/renew",
            method="POST",
            payload={"renewal_type": "free", "years": 1},
        )
        record = data.get("domain", data) if isinstance(data, dict) else None
        new_expiry = None
        if isinstance(record, dict):
            new_expiry, _ = self._parse_date(
                self._pick(record, ("expiry_date", "expires_at", "expiryDate", "expiresAt"))
            )
        return {"ok": True, "message": "续期成功", "new_expiry": new_expiry}
