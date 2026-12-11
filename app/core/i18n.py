"""Tiny JSON-catalog i18n layer.

Catalogs: ``locale/<lang>.json`` (core) plus ``app/modules/<m>/locale/<lang>.json``
(per module, merged). Keys are dotted identifiers (``nav.athletes``); values may use
``{name}`` placeholders. Plurals use ``key.one/.few/.many/.other`` (CLDR categories).
Adding English means adding ``en.json`` files; no template changes.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterable
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

ROOT_LOCALE_DIR = Path(__file__).resolve().parents[2] / "locale"


def plural_category(lang: str, n: int) -> str:
    if lang in ("uk", "ru"):
        n = abs(n)
        if n % 10 == 1 and n % 100 != 11:
            return "one"
        if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
            return "few"
        return "many"
    return "one" if n == 1 else "other"


class Translator:
    def __init__(self, lang: str, catalog: dict[str, str]) -> None:
        self.lang = lang
        self.catalog = catalog
        self._missing: set[str] = set()

    def gettext(self, key: str, **kwargs: Any) -> str:
        text = self.catalog.get(key)
        if text is None:
            if key not in self._missing:
                self._missing.add(key)
                log.warning("Missing translation key %s (%s)", key, self.lang)
            text = key
        return text.format(**kwargs) if kwargs else text

    def ngettext(self, key: str, n: int, **kwargs: Any) -> str:
        cat = plural_category(self.lang, n)
        for k in (f"{key}.{cat}", f"{key}.other", f"{key}.many"):
            if k in self.catalog:
                return self.catalog[k].format(n=n, **kwargs)
        return self.gettext(key, n=n, **kwargs)

    def has(self, key: str) -> bool:
        return key in self.catalog


def load_catalog(lang: str, extra_dirs: Iterable[Path] = ()) -> dict[str, str]:
    catalog: dict[str, str] = {}
    for d in [ROOT_LOCALE_DIR, *extra_dirs]:
        f = d / f"{lang}.json"
        if f.exists():
            data = json.loads(f.read_text(encoding="utf-8"))
            dupes = set(catalog) & set(data)
            if dupes:
                raise ValueError(f"Duplicate translation keys in {f}: {sorted(dupes)}")
            catalog.update(data)
    return catalog


_translators: dict[str, Translator] = {}


def setup(langs: Iterable[str], extra_dirs: Iterable[Path] = ()) -> None:
    dirs = list(extra_dirs)
    _translators.clear()
    for lang in langs:
        _translators[lang] = Translator(lang, load_catalog(lang, dirs))


def get_translator(lang: str) -> Translator:
    t = _translators.get(lang)
    if t is None:
        t = Translator(lang, load_catalog(lang))
        _translators[lang] = t
    return t
