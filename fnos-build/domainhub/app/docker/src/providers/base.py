"""Provider 抽象基类。

新增一个免费域名网站，只需：
1. 在 providers/ 下新建一个 .py 文件，继承 BaseProvider；
2. 填好 key / name / fields()，实现 list_domains() 和 renew()；
3. 无需改动主程序 —— 注册表会自动发现。
"""
from abc import ABC, abstractmethod


class BaseProvider(ABC):
    # 唯一标识（英文，做 API 路径和配置键）
    key = "base"
    # 展示名
    name = "基础 Provider"

    # 该网站需要用户填的凭证字段。
    # 每项: {"key": 配置键, "label": 中文标签, "placeholder": 提示, "type": text/password}
    fields = []

    # 默认续期窗口（到期前多少天可续）
    default_window = 120

    def __init__(self, creds: dict):
        self.creds = creds or {}

    @abstractmethod
    def list_domains(self) -> list:
        """返回域名列表，每项为 dict:
        {
          "id": 续期用的唯一ID (str),
          "name": 完整域名 (str),
          "expiry_date": "YYYY-MM-DD" 或 None,
          "days_remaining": int 或 None,
          "status": str 或 None,
          "can_renew": bool 或 None,
        }
        """

    @abstractmethod
    def renew(self, domain_id: str) -> dict:
        """续期单个域名，返回 {"ok": bool, "message": str, "new_expiry": str|None}"""

    def check(self) -> dict:
        """可选：校验凭证是否有效。默认用 list_domains 探一次。"""
        try:
            domains = self.list_domains()
            return {"ok": True, "message": f"连接成功，共 {len(domains)} 个域名"}
        except Exception as e:
            return {"ok": False, "message": str(e)}
