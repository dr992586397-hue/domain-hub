"""DNSHE 免费二级域名适配器。

依据官方 Workers 续期脚本逆向的接口：
  API_HOST  = https://api005.dnshe.com
  列域名: GET  /index.php?m=domain_hub&endpoint=subdomains&action=list
  续期:   POST /index.php?m=domain_hub&endpoint=subdomains&action=renew
  认证头: X-API-Key / X-API-Secret
  有效期 365 天，updated_at 为北京时间（UTC+8）。
"""
import time
from datetime import datetime, timedelta, timezone

import requests

from .base import BaseProvider

API_HOST = "https://api005.dnshe.com"
VALID_DAYS = 365
UA = "Mozilla/5.0"


class DNSHEProvider(BaseProvider):
    key = "dnshe"
    name = "DNSHE"
    fields = [
        {"key": "api_key", "label": "API Key", "placeholder": "在 DNSHE 头像→API密钥管理 生成", "type": "password"},
        {"key": "api_secret", "label": "API Secret", "placeholder": "同上", "type": "password"},
    ]
    default_window = 180

    def _headers(self):
        return {
            "X-API-Key": self.creds.get("api_key", ""),
            "X-API-Secret": self.creds.get("api_secret", ""),
            "User-Agent": UA,
        }

    def _remaining(self, updated_at_str):
        """返回 (剩余天数, 到期日字符串)。updated_at 是北京时间。"""
        dt = datetime.fromisoformat(updated_at_str.replace("Z", "+00:00"))
        cn_tz = timezone(timedelta(hours=8))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=cn_tz)  # 接口时间按北京时间解读
        # 接口时间是北京时间，转 UTC
        dt_utc = dt.astimezone(timezone.utc)
        now = datetime.now(timezone.utc)
        elapsed = (now - dt_utc).days
        remaining = VALID_DAYS - elapsed
        expiry = (dt.astimezone(cn_tz) + timedelta(days=VALID_DAYS)).date().isoformat()
        return remaining, expiry

    def list_domains(self):
        r = requests.get(
            f"{API_HOST}/index.php",
            params={"m": "domain_hub", "endpoint": "subdomains", "action": "list"},
            headers=self._headers(),
            timeout=30,
        )
        if r.status_code != 200:
            raise RuntimeError(f"HTTP {r.status_code}: {r.text[:200]}")
        data = r.json()
        if not data.get("success"):
            raise RuntimeError(data.get("message") or "接口返回失败")

        result = []
        for item in data.get("subdomains", []):
            # 保留全部域名（含非 active），让面板能看见状态
            name = item.get("full_domain") or item.get("domain") or ""
            remaining, expiry = None, None
            if item.get("updated_at"):
                try:
                    remaining, expiry = self._remaining(item["updated_at"])
                except Exception:
                    pass
            status = item.get("status")
            # DNSHE 正常域名状态可能是 active / Registered 等，只要没进禁用态且
            # 落在续期窗口内就允许续期，不能只认 "active"。
            status_norm = str(status or "").strip().lower()
            blocked = status_norm in ("expired", "suspended", "pending", "deleted", "inactive")
            in_window = remaining is not None and remaining <= self.default_window
            result.append({
                "id": str(item.get("id", "")),
                "name": name,
                "expiry_date": expiry,
                "days_remaining": remaining,
                "status": status,
                "can_renew": in_window and not blocked,
            })
        return result

    def renew(self, domain_id):
        r = requests.post(
            f"{API_HOST}/index.php",
            params={"m": "domain_hub", "endpoint": "subdomains", "action": "renew"},
            headers={**self._headers(), "Content-Type": "application/json"},
            json={"subdomain_id": domain_id},
            timeout=30,
        )
        if r.status_code != 200:
            return {"ok": False, "message": f"HTTP {r.status_code}: {r.text[:200]}"}
        data = r.json()
        return {
            "ok": bool(data.get("success")),
            "message": data.get("message") or ("续期成功" if data.get("success") else "续期失败"),
            "new_expiry": None,
        }
