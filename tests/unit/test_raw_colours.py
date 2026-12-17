"""Templates take their neutral colours from the semantic tokens of ``static/src/app.css``.

A style (``data-style``) can only change what reads a token: a raw ``bg-white``,
``border-black/5`` or ``text-zinc-500`` in a template, or a hex colour written into one,
stays the same in every style. The check scans every ``app/**/*.html`` for those, outside
the allow-list below. Status and data colours (``red``, ``emerald``, ``amber`` …, ``.chip-*``,
``.belt-*``) are not neutral and are not checked (``docs/development/design/ui-styles-spec.md``,
section 1).

Module templates are converted in their own pull requests: a module listed in
``PENDING_MODULES`` is skipped until its conversion lands, then removed from the set."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

# Any variant prefix (``dark:``, ``hover:``, ``lg:``, ``group-hover/x:``) ends with ``:``, so
# the class name itself starts after a non-word character.
RAW_CLASS = re.compile(
    r"(?<![\w/-])(?:bg|text|border(?:-[xytblrse])?|ring|ring-offset|divide|outline|placeholder"
    r"|shadow|inset-shadow|inset-ring|drop-shadow|text-shadow|caret|accent|decoration"
    r"|fill|stroke|from|via|to)-(?:white|black|zinc|gray|slate|neutral|stone)"
    r"(?:-\d+)?(?:/(?:\d+|\[[\d.]+\]))?(?![\w/-])"
)
# ``href="#abc"`` is a link to an anchor, not a colour.
HEX = re.compile(
    r"(?<![\w&#/-])(?<!href=\")(?<!href=')"
    r"#(?:[0-9a-fA-F]{8}|[0-9a-fA-F]{6}|[0-9a-fA-F]{3,4})(?![\w-])"
)
JINJA_COMMENT = re.compile(r"\{#.*?#\}", re.S)

# Module directories (``app/modules/<name>``) whose templates are not on the tokens yet
# (S2.STY0b). Remove a name when its conversion is merged; the check is then strict for it.
PENDING_MODULES = frozenset(
    {
        "athletes",
        "attendance",
        "cloud",
        "clubinfo",
        "competitions",
        "dashboard",
        "exchange",
        "groups",
        "helpers",
        "insurance",
        "lessons",
        "mail",
        "medical",
        "membership",
        "messages",
        "notifications",
        "portal",
        "profiles",
        "regalia",
        "reports",
        "restrictions",
        "shop",
        "sport",
        "storage_monitor",
        "teams",
        "telegram_hub",
    }
)
# Single files not converted yet (another change owns them right now).
PENDING_FILES = frozenset({"app/core/templates/core/admin/trash.html"})

_QR = "the QR code stays black on white in every style and mode, or scanners fail to read it"
_OFFLINE = (
    "the offline page stands alone on the device (no app.css, no scripts): "
    "its colours are the classic page, text and brand values written out"
)
_THEME_COLOR = (
    "<meta name=theme-color> takes a colour value, not a CSS variable; "
    "theme-init.js copies data-light / data-dark (the classic --color-page)"
)

# (file, raw class without its variant prefix) -> why it stays.
CLASS_ALLOW: dict[tuple[str, str], str] = {
    ("app/core/templates/core/account_2fa.html", "bg-white"): _QR,
    ("app/core/templates/core/account_2fa.html", "text-black"): _QR,
    # The scrim behind the phone menu is black @40 % in light and dark, darker than
    # --color-overlay (@30 %, under dialogs); no token carries it yet.
    ("app/core/templates/core/layout.html", "bg-black/40"): "phone menu scrim (black @40 %)",
    # --color-on-accent belongs to the accent fill; other styles make it dark.
    ("app/core/templates/core/changes/list.html", "text-white"): (
        "icon on a fixed amber gradient tile"
    ),
}

# (file, hex colour, lower case) -> why it stays.
HEX_ALLOW: dict[tuple[str, str], str] = {
    ("app/core/templates/core/base.html", "#f5f5f7"): _THEME_COLOR,
    ("app/core/templates/core/base.html", "#0c0c12"): _THEME_COLOR,
    **{
        ("app/core/templates/core/offline.html", colour): _OFFLINE
        for colour in (
            "#f5f5f7",  # --color-page, light
            "#0c0c12",  # --color-page, dark
            "#18181b",  # ink-900, text
            "#f4f4f5",  # ink-100, text in dark
            "#52525b",  # ink-600, secondary text
            "#a1a1aa",  # ink-400, secondary text in dark
            "#3b82f6",  # the brand gradient
            "#7c3aed",
            "#ec4899",
            "#fff",  # text on the brand gradient
        )
    },
}


def _pending(rel: str) -> bool:
    parts = rel.split("/")
    return rel in PENDING_FILES or (
        len(parts) > 2 and parts[:2] == ["app", "modules"] and parts[2] in PENDING_MODULES
    )


def _line(text: str, pos: int) -> int:
    return text.count("\n", 0, pos) + 1


def find_raw(rel: str, text: str) -> list[str]:
    """Raw neutral classes and hex colours of one template that the allow-lists do not cover."""
    text = JINJA_COMMENT.sub(lambda m: "\n" * m.group(0).count("\n"), text)
    found = [
        f"{rel}:{_line(text, m.start())}: {m.group(0)}"
        for m in RAW_CLASS.finditer(text)
        if (rel, m.group(0)) not in CLASS_ALLOW
    ]
    found += [
        f"{rel}:{_line(text, m.start())}: {m.group(0)}"
        for m in HEX.finditer(text)
        if (rel, m.group(0).lower()) not in HEX_ALLOW
    ]
    return found


def scan(root: Path) -> list[str]:
    found: list[str] = []
    for path in sorted((root / "app").rglob("*.html")):
        rel = path.relative_to(root).as_posix()
        if not _pending(rel):
            found += find_raw(rel, path.read_text(encoding="utf-8"))
    return found


def test_templates_take_neutral_colours_from_tokens() -> None:
    found = scan(ROOT)
    assert not found, (
        "Raw neutral colours in templates; use a token class (bg-card, border-line-soft, "
        "bg-tint, text-on-primary …) or add the pair to the allow-list with a reason:\n"
        + "\n".join(found)
    )


def test_the_check_catches_a_planted_raw_colour(tmp_path: Path) -> None:
    core = tmp_path / "app" / "core" / "templates" / "core"
    core.mkdir(parents=True)
    (core / "planted.html").write_text(
        '<div class="rounded-xl bg-white p-4 dark:hover:border-zinc-800/50"\n'
        '     style="color: #12ab34" :class="{ \'text-black/[0.6]\': open }">\n'
        '  <a href="#add" class="bg-card border-line text-fg-muted bg-tint/70">'
        "{# bg-black is only mentioned #}</a>\n"
        '  <svg class="fill-white border-t-gray-200 to-slate-900/40 ring-offset-stone-50"></svg>\n'
        "</div>\n",
        encoding="utf-8",
    )
    pending = tmp_path / "app" / "modules" / next(iter(PENDING_MODULES)) / "templates"
    pending.mkdir(parents=True)
    (pending / "later.html").write_text('<p class="bg-white"></p>', encoding="utf-8")

    rel = "app/core/templates/core/planted.html"
    assert scan(tmp_path) == [
        f"{rel}:1: bg-white",
        f"{rel}:1: border-zinc-800/50",
        f"{rel}:2: text-black/[0.6]",
        f"{rel}:4: fill-white",
        f"{rel}:4: border-t-gray-200",
        f"{rel}:4: to-slate-900/40",
        f"{rel}:4: ring-offset-stone-50",
        f"{rel}:2: #12ab34",
    ]


def test_pending_names_and_allowed_pairs_still_exist() -> None:
    modules = ROOT / "app" / "modules"
    assert not {m for m in PENDING_MODULES if not (modules / m).is_dir()}
    assert not {f for f in PENDING_FILES if not (ROOT / f).is_file()}
    for (rel, cls), _why in CLASS_ALLOW.items():
        text = (ROOT / rel).read_text(encoding="utf-8")
        assert cls in {m.group(0) for m in RAW_CLASS.finditer(text)}, (rel, cls)
    for (rel, colour), _why in HEX_ALLOW.items():
        text = (ROOT / rel).read_text(encoding="utf-8").lower()
        assert colour in {m.group(0) for m in HEX.finditer(text)}, (rel, colour)
