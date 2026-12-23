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
import sys
from pathlib import Path

import pytest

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
PENDING_MODULES: frozenset[str] = frozenset()
# Single files not converted yet (another change owns them right now).
PENDING_FILES: frozenset[str] = frozenset()

_QR = "the QR code stays black on white in every style and mode, or scanners fail to read it"
_OFFLINE = (
    "the offline page stands alone on the device (no app.css, no scripts): "
    "its colours are the classic page, text and brand values written out"
)
# A hairline or chip at black @5 % in light and white @10 % in dark: --color-tint is white
# @8 % in dark (5 levels lighter on a card), --color-line-soft black @8 % in light (7 darker).
_FIVE_TEN = "black @5 % light / white @10 % dark: no token within 3 RGB levels in both modes"
_ON_ACCENT_600 = (
    "text on a fixed bg-accent-600 fill; --color-on-accent belongs to the accent token "
    "and other styles make it dark"
)
_PRINT = "the printed A4 team sheet is always light, whatever the theme or style"
_CONV_ROW = (
    "conversation list hover / active row (black @4 %, white @5 % / @8 %): kept raw so "
    "the hover and the active state stay one family (QA)"
)
_PRINT_SHEET = "an A4 print sheet: white paper with fixed ink colours in every style and mode"
_PRINT_TOOLBAR = (
    "toolbar over the fixed-white print sheet: white @80 % / surface-900 @80 %, "
    "no token at that opacity (card is 70 % in dark)"
)
_KNOCKOUT = "opaque knockout against the page (white / surface-900), no opaque surface token"
_ON_PHOTO = "white over a photo or a fixed gradient; --color-on-accent is only for the accent fill"

_ATHLETES = "app/modules/athletes/templates/athletes"
_MAIL = "app/modules/mail/templates/mail"

# (file, raw class without its variant prefix) -> why it stays.
CLASS_ALLOW: dict[tuple[str, str], str] = {
    ("app/core/templates/core/account_2fa.html", "bg-white"): _QR,
    ("app/core/templates/core/account_2fa.html", "text-black"): _QR,
    ("app/modules/attendance/templates/attendance/code_card.html", "bg-white"): _QR,
    ("app/modules/attendance/templates/attendance/_portal_code.html", "bg-white"): _QR,
    ("app/modules/attendance/templates/attendance/device.html", "bg-black"): (
        "letterbox behind the camera picture: black in every style and mode, as any video"
    ),
    ("app/modules/today/templates/today/scan.html", "bg-black"): (
        "letterbox around the camera picture, as on the entrance device"
    ),
    # The scrim behind the phone menu is black @40 % in light and dark, darker than
    # --color-overlay (@30 %, under dialogs); no token carries it yet.
    ("app/core/templates/core/layout.html", "bg-black/40"): "phone menu scrim (black @40 %)",
    # --color-on-accent belongs to the accent fill; other styles make it dark.
    ("app/core/templates/core/changes/list.html", "text-white"): (
        "icon on a fixed amber gradient tile"
    ),
    ("app/modules/teams/templates/teams/print.html", "bg-white/80"): (
        "toolbar above the printable sheet, kept the same as the athletes sheet and "
        "consent form toolbars (bg-chrome is 75 % in dark)"
    ),
    # Medal colours are data: silver is slate in every style.
    ("app/modules/competitions/templates/competitions/_macros.html", "bg-slate-300"): (
        "silver medal (data colour)"
    ),
    ("app/modules/competitions/templates/competitions/_macros.html", "bg-slate-400"): (
        "silver medal in dark (data colour)"
    ),
    ("app/modules/messages/templates/messages/_macros.html", "text-white"): _ON_ACCENT_600,
    ("app/modules/messages/templates/messages/_macros.html", "text-white/80"): _ON_ACCENT_600,
    ("app/modules/telegram_hub/templates/telegram_hub/conversations.html", "bg-black/4"): (
        _CONV_ROW
    ),
    ("app/modules/telegram_hub/templates/telegram_hub/conversations.html", "bg-white/5"): (
        _CONV_ROW
    ),
    ("app/modules/telegram_hub/templates/telegram_hub/conversations.html", "bg-white/8"): (
        _CONV_ROW
    ),
    **{
        (rel, cls): _FIVE_TEN
        for rel, classes in (
            ("app/modules/cloud/templates/cloud/_connecting.html", ("bg-black/5", "bg-white/10")),
            (
                "app/modules/telegram_hub/templates/telegram_hub/compose.html",
                ("border-black/5", "border-white/10"),
            ),
            (
                "app/modules/telegram_hub/templates/telegram_hub/settings.html",
                ("border-black/5", "border-white/10"),
            ),
            (
                "app/modules/telegram_hub/templates/telegram_hub/team.html",
                ("border-black/5", "border-white/10"),
            ),
        )
        for cls in classes
    },
    **{
        (f"{_ATHLETES}/{page}", cls): _PRINT_TOOLBAR
        for page in ("sheet.html", "consent_form.html")
        for cls in ("bg-white/80", "border-black/5", "border-white/8")
    },
    (f"{_ATHLETES}/_progress.html", "bg-white"): _KNOCKOUT + " (timeline dot)",
    (f"{_ATHLETES}/_results.html", "ring-white"): _KNOCKOUT + " (avatar ring)",
    (f"{_ATHLETES}/_weight_chart.html", "fill-white"): _KNOCKOUT + " (chart point)",
    ("app/modules/regalia/templates/regalia/_progress.html", "ring-white"): (
        _KNOCKOUT + " (rank ring)"
    ),
    (f"{_ATHLETES}/_athlete_card.html", "bg-white/20"): _ON_PHOTO + " (weight pill)",
    (f"{_ATHLETES}/profile.html", "text-white/90"): _ON_PHOTO + " (initials)",
    (f"{_ATHLETES}/form.html", "ring-white/70"): _ON_PHOTO + " (new-photo frame)",
    ("app/modules/profiles/templates/profiles/me.html", "ring-white/70"): (
        _ON_PHOTO + " (new-photo frame)"
    ),
    ("app/modules/dashboard/templates/dashboard/_first_steps.html", "text-white"): (
        "check mark on the fixed emerald 'done' circle"
    ),
    (f"{_MAIL}/_message.html", "bg-white"): (
        "behind the e-mail body frame: the sender's HTML is written for a white page and "
        "keeps its own colours, so it stays white in every style and mode"
    ),
}

# (file, hex colour, lower case) -> why it stays.
HEX_ALLOW: dict[tuple[str, str], str] = {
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
    **{
        ("app/modules/teams/templates/teams/print.html", colour): _PRINT
        for colour in (
            "#fff",
            "#0f172a",
            "#4f46e5",
            "#475569",
            "#334155",
            "#e2e8f0",
            "#cbd5e1",
            "#64748b",
            "#94a3b8",
        )
    },
    **{
        (f"{_ATHLETES}/sheet.html", colour): _PRINT_SHEET
        for colour in (
            *("#fff", "#0f172a", "#4f46e5", "#e2e8f0", "#475569"),
            *("#cbd5e1", "#334155", "#64748b", "#94a3b8"),
        )
    },
    **{
        (f"{_ATHLETES}/consent_form.html", colour): _PRINT_SHEET
        for colour in ("#fff", "#0f172a", "#4f46e5", "#cbd5e1", "#64748b", "#475569", "#94a3b8")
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


def test_the_check_catches_a_planted_raw_colour(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Every module is converted now; a stand-in keeps the skip of a pending module tested.
    monkeypatch.setattr(sys.modules[__name__], "PENDING_MODULES", frozenset({"later"}))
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


def test_no_class_names_an_ink_shade_that_does_not_exist() -> None:
    """``--color-ink-*`` has 100…700 and 900 only: ``dark:bg-ink-800`` makes no rule, so the
    light class stays on in dark (a light dot, a white hairline)."""
    css = (ROOT / "static" / "src" / "app.css").read_text(encoding="utf-8")
    shades = set(re.findall(r"--color-ink-(\d+):", css))
    used = re.compile(r"(?<![\w-])[a-z-]+-ink-(\d+)(?![\w-])")
    wrong = [
        f"{path.relative_to(ROOT).as_posix()}: {m.group(0)}"
        for path in sorted((ROOT / "app").rglob("*.html"))
        for m in used.finditer(path.read_text(encoding="utf-8"))
        if m.group(1) not in shades
    ]
    assert wrong == []
