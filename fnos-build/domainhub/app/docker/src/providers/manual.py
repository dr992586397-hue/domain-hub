"""手工录入 Provider —— 用于无法自动获取 API 的域名网站。

数据由用户手工录入，保存在 config.json 的 manual_domains 列表里，
不请求任何网站接口。续期操作把到期日顺延一年并记录续期日期，
由用户去对应网站真正续期后回来点一下"已续期"。
"""
from datetime import datetime, timedelta, timezone

from .base import BaseProvider


def _days_left(expiry):
    """根据 YYYY-MM-DD 计算剩余天数（按 UTC 日期差）。"""
    if not expiry:
        return None
    try:
        dt = datetime.strptime(str(expiry)[:10], "%Y-%m-%d").replace(tzinfo=timezone.utc)
        return (dt.date() - datetime.now(timezone.utc).date()).days
    except Exception:
        return None


class ManualProvider(BaseProvider):
    key = "manual"
    name = "手工录入"
    fields = []          # 不需要凭证
    default_window = 180

    def list_domains(self):
        # domains 由 app.py 从 config["manual_domains"] 注入（同一引用）
        out = []
        for d in self.creds.get("domains", []):
            expiry = d.get("expiry_date")
            out.append({
                "id": str(d.get("id", "")),
                "name": d.get("name", ""),
                "expiry_date": expiry,
                "days_remaining": _days_left(expiry),
                "status": "active",
                "can_renew": True,   # 手工域名随时可标记"已续期"
                "site": d.get("site", ""),
                "note": d.get("note", ""),
                "renewed_at": d.get("renewed_at"),
            })
        return out

    def renew(self, domain_id):
        """把到期日顺延一年；若已过期则从今天起算一年。"""
        for d in self.creds.get("domains", []):
            if str(d.get("id")) != str(domain_id):
                continue
            old = d.get("expiry_date")
            try:
                base = datetime.strptime(str(old)[:10], "%Y-%m-%d").date()
            except Exception:
                base = None
            today = datetime.now(timezone.utc).date()
            if base is None or base < today:
                base = today
            new_expiry = (base + timedelta(days=365)).isoformat()
            d["expiry_date"] = new_expiry
            d["renewed_at"] = today.isoformat()
            return {
                "ok": True,
                "message": f"已续期至 {new_expiry}",
                "new_expiry": new_expiry,
            }
        return {"ok": False, "message": "域名不存在"}
