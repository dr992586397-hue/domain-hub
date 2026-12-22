"""Provider 注册表：自动扫描 providers/ 目录下的适配器。"""
import importlib
import inspect
import os
import pkgutil

from .base import BaseProvider

_REGISTRY = {}


def _load():
    here = os.path.dirname(__file__)
    for mod_info in pkgutil.iter_modules([here]):
        if mod_info.name in ("base", "__init__"):
            continue
        try:
            mod = importlib.import_module(f".{mod_info.name}", __package__)
        except Exception:
            continue
        for _, obj in inspect.getmembers(mod, inspect.isclass):
            if issubclass(obj, BaseProvider) and obj is not BaseProvider:
                if obj.key and obj.key not in ("base",):
                    _REGISTRY[obj.key] = obj


_load()


def all_providers():
    """返回 {key: ProviderClass}"""
    return dict(_REGISTRY)


def get_provider(key, creds):
    cls = _REGISTRY.get(key)
    if not cls:
        raise ValueError(f"未知的 Provider: {key}")
    return cls(creds or {})
