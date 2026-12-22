"""Build AutoFont: a zero-JS English ghost-autocomplete color font.

Builds four RIBBI styles (Regular, Bold, Italic, Bold Italic) from Liberation Mono,
plus shared prefixes.json/js and a zip family bundle.

Architecture (inspired by Geist Mono Highlight, using OpenType GSUB + GPOS + COLR):

  1. Tiny glyph budget (+79 glyphs total instead of thousands of ligatures):
       a..z.bow / A..Z.bow  - word-initial markers (exact copies of a..z / A..Z)
       a..z.gh              - ghost completion glyphs (0 advance width, COLRv0 colored)
       ul.gh                - thin underline bar layer for ghost glyphs (palette index 1)

  2. Exact word-boundary & end-of-line GSUB state machine:
       Step A (mark_bow): `ignore sub @WORD @ALPHA'; sub @ALPHA' by @ALPHA_BOW;`
         Marks ONLY the very first letter of every word (works at start-of-string AND
         after spaces/punctuation, with zero mid-word false positives like `xth`).
       Step B (autocomplete): For every prefix of length 1..MAX_PREFIX (lowercase AND
         Title Case), match the prefix starting at @ALPHA_BOW and guard it:
           - Default (`calt`): `ignore sub <prefix>' @ANY_FOLLOW;`
             Fires ONLY at the end of a line/run (right where the user is typing!).
             Previous words on the line stay completely untouched.
           - All-words mode (`ss01`): `ignore sub <prefix>' @WORD;`
             Fires at every word boundary across the line (great for testing/demos).
         When a prefix matches, a shared MultipleSubst lookup expands the LAST letter
         into `last_letter ghost_c1 ghost_c2 ...`. Because expansions are deduplicated
         by `(last_glyph, completion)` and each length has its own small sub-lookups,
         GSUB never overflows 16-bit offsets.

  3. Caret-safe zero-width GPOS positioning (`dist` + `ss02` inline mode):
       Ghost glyphs have advanceWidth = 0 so the native `<textarea>` caret stays
       pinned right after the last typed letter (never jumping past the ghost!).
       Chained contextual GPOS in `dist` (always on, even with `font-kerning: none`)
       shifts ghost #1..#N to xOffset = -GHOST_SHIFT, adv - GHOST_SHIFT, 2*adv - GHOST_SHIFT, ...
       (a small left nudge so the ghost visually hugs the typed word).
       Enabling `ss02` adds +adv to every ghost's advanceWidth for inline flow mode.

  4. COLRv0 + CPAL v1 color palettes (`font-palette: light | dark` + theme presets):
       Every ghost glyph renders two COLRv0 layers:
         - palette entry 0: ghost letter text color
         - palette entry 1: subtle underline accent color
       Typed text is NOT in COLR, so it inherits CSS `color` automatically.
       Palettes 0..5: Light (default), Dark, Ocean, Emerald, Amber, Rose.
       Requires COLRv0 + CPAL v1 support and CSS `@font-palette-values`
       (Chrome/Edge, Firefox, Safari); rendering is verified in Chromium.
"""
from __future__ import annotations

import argparse
import json
import os
import time
import zipfile
from collections import defaultdict

from fontTools import ttLib
from fontTools.feaLib import builder
from fontTools.ttLib import newTable
from fontTools.ttLib.tables.C_O_L_R_ import LayerRecord
from fontTools.ttLib.tables.C_P_A_L_ import Color
from fontTools.ttLib.tables._g_l_y_f import Glyph, GlyphCoordinates
from fontTools.ttLib.tables.ttProgram import Program as TTProgram

# ---------------------------------------------------------------- config
BASE_DIR = r"C:\Windows\Fonts"
BASE_FONT = r"C:\Windows\Fonts\LiberationMono-Regular.ttf"
WORD_LIST = "words/google-10000-english-usa-no-swears.txt"
DICT_LIST = "words/words_alpha.txt"
OUT_DIR = "dist"
OUT_JSON = "dist/prefixes.json"
OUT_PREFIXES_JS = "dist/prefixes.js"
OUT_FEA = "dist/AutoFont.fea"
OUT_ZIP = "dist/AutoFont-Family.zip"
REPO_URL = "https://github.com/Omodaka9375/autofont"

MAX_WORDS = 5000          # ranked clean English words to include
MAX_PREFIX = 6            # prefixes of length 1..6
MAX_COMPLETION = 14       # cap ghost tail length for clean GPOS chain
# Font units the ghost completion is nudged left so it sits visually snug
# against the last typed letter (closes the optical gap after narrow letters
# like `r` without changing the caret advance).
GHOST_SHIFT = 110

# Real short 1-2 letter English words we never want to overwrite as prefixes
VALID_SHORT_WORDS = {
    "a", "i",
    "am", "an", "as", "at", "be", "by", "do", "go", "he", "hi", "if",
    "in", "is", "it", "me", "my", "no", "of", "oh", "ok", "on", "or",
    "so", "to", "up", "us", "we",
}

# Hand-curated CPAL v1 palettes: (name, type_flag, ghost_rgba_hex, underline_rgba_hex)
# type_flag: 1 = USABLE_WITH_LIGHT_BACKGROUND, 2 = USABLE_WITH_DARK_BACKGROUND
PALETTES = [
    ("Light",   1, "#7B8494C8", "#7B849448"),
    ("Dark",    2, "#94A0B4B8", "#94A0B442"),
    ("Ocean",   1, "#2563EBB8", "#2563EB48"),
    ("Emerald", 2, "#34D399B8", "#34D39948"),
    ("Amber",   2, "#FBBF24B8", "#FBBF2448"),
    ("Rose",    1, "#E11D48B0", "#E11D4848"),
]

# RIBBI styles built from Liberation Mono
STYLES = [
    {
        "key": "regular", "style": "Regular", "ps": "AutoFont-Regular",
        "file": "AutoFont-Regular", "base": "LiberationMono-Regular.ttf",
        "weight": 400, "italic": False,
    },
    {
        "key": "bold", "style": "Bold", "ps": "AutoFont-Bold",
        "file": "AutoFont-Bold", "base": "LiberationMono-Bold.ttf",
        "weight": 700, "italic": False,
    },
    {
        "key": "italic", "style": "Italic", "ps": "AutoFont-Italic",
        "file": "AutoFont-Italic", "base": "LiberationMono-Italic.ttf",
        "weight": 400, "italic": True,
    },
    {
        "key": "bolditalic", "style": "Bold Italic", "ps": "AutoFont-BoldItalic",
        "file": "AutoFont-BoldItalic", "base": "LiberationMono-BoldItalic.ttf",
        "weight": 700, "italic": True,
    },
]


# ---------------------------------------------------------------- helpers

def hex_to_cpal_color(hex_rgba: str) -> Color:
    h = hex_rgba.lstrip("#")
    r = int(h[0:2], 16)
    g = int(h[2:4], 16)
    b = int(h[4:6], 16)
    a = int(h[6:8], 16) if len(h) == 8 else 255
    return Color(blue=b, green=g, red=r, alpha=a)


def load_words(word_path: str, dict_path: str | None, limit: int) -> list[str]:
    dict_set: set[str] | None = None
    if dict_path and os.path.exists(dict_path):
        with open(dict_path, encoding="utf-8") as fh:
            dict_set = {line.strip().lower() for line in fh if line.strip()}
    else:
        print(
            f"WARNING: dictionary {dict_path!r} not found; "
            "prefixes will be built without dictionary filtering "
            "(see README for how to download words_alpha.txt)."
        )

    words: list[str] = []
    seen: set[str] = set()
    with open(word_path, encoding="utf-8") as fh:
        for line in fh:
            w = line.strip().lower()
            if not w or not w.isalpha() or len(w) < 3:
                continue
            if w in seen:
                continue
            if dict_set is not None and w not in dict_set:
                continue
            seen.add(w)
            words.append(w)
            if len(words) >= limit:
                break
    return words


def build_prefix_map(words: list[str], max_prefix: int, max_comp: int) -> dict[str, str]:
    """Return prefix -> completion in frequency order.

    Skips prefixes that are already complete high-frequency English words
    (e.g. `the`, `and`, `work`, `under`, `he`, `is`), while still allowing
    obvious stems like `devel` -> `opment` or `inter` -> `national` whose
    full word is dramatically more frequent than the standalone stem.
    """
    rank = {w: i for i, w in enumerate(words)}
    best: dict[str, str] = {}
    for w in words:
        w_rank = rank[w]
        for n in range(1, min(max_prefix, len(w) - 1) + 1):
            p = w[:n]
            if p in best:
                continue
            if p in VALID_SHORT_WORDS:
                continue
            p_rank = rank.get(p)
            if p_rank is not None and p_rank < min(1500, w_rank * 2 + 120):
                continue
            comp = w[n:]
            if len(comp) > max_comp:
                continue
            best[p] = comp
    return best


def clone_glyph(src_glyph: Glyph, *, strip_hints: bool = False) -> Glyph:
    g = Glyph()
    g.numberOfContours = src_glyph.numberOfContours
    if src_glyph.numberOfContours > 0:
        g.endPtsOfContours = list(src_glyph.endPtsOfContours)
        g.flags = list(src_glyph.flags)
        g.coordinates = GlyphCoordinates(list(src_glyph.coordinates))
        if strip_hints or not hasattr(src_glyph, "program"):
            g.program = TTProgram()
        else:
            g.program = src_glyph.program
    elif src_glyph.isComposite():
        g.components = list(src_glyph.components)
    return g


def make_underline_glyph(advance: int, upm: int) -> Glyph:
    """Underline bar spanning a full ghost cell (no side padding).

    Since every ghost glyph references the same `ul.gh` layer, consecutive
    ghost cells tile edge-to-edge and form one continuous underline line
    instead of separate dashes per letter.

    Vertical position sits low enough below the baseline that the underline
    does not visually lift the ghost letters (they stay optically aligned
    with the typed text).
    """
    y = -int(upm * 0.16)      # underline bottom (16% of em below baseline)
    h = max(24, int(upm * 0.035))  # bar thickness
    g = Glyph()
    g.numberOfContours = 1
    g.endPtsOfContours = [3]
    g.flags = [1, 1, 1, 1]
    g.coordinates = GlyphCoordinates([(0, y), (advance, y), (advance, y + h), (0, y + h)])
    g.program = TTProgram()
    g.xMin, g.yMin, g.xMax, g.yMax = 0, y, advance, y + h
    return g


# ---------------------------------------------------------------- fea generation

def generate_fea(
    prefs: dict[str, str],
    lower_names: dict[str, str],
    upper_names: dict[str, str],
    digit_names: list[str],
    underscore_name: str,
    other_ascii_names: list[str],
    adv: int,
    max_comp: int,
) -> str:
    lower = "abcdefghijklmnopqrstuvwxyz"
    upper = lower.upper()

    lines: list[str] = [
        "languagesystem DFLT dflt;",
        "languagesystem latn dflt;",
        "",
        f"@LOWER = [{' '.join(lower_names[c] for c in lower)}];",
        f"@LOWER_BOW = [{' '.join(lower_names[c] + '.bow' for c in lower)}];",
        f"@UPPER = [{' '.join(upper_names[c] for c in upper)}];",
        f"@UPPER_BOW = [{' '.join(upper_names[c] + '.bow' for c in upper)}];",
        "@ALPHA = [@LOWER @UPPER];",
        "@ALPHA_BOW = [@LOWER_BOW @UPPER_BOW];",
        f"@DIGITS = [{' '.join(digit_names)}];",
        f"@WORD = [@LOWER @LOWER_BOW @UPPER @UPPER_BOW @DIGITS {underscore_name}];",
        f"@GHOST = [{' '.join(lower_names[c] + '.gh' for c in lower)}];",
        f"@ANY_FOLLOW = [@WORD {' '.join(other_ascii_names)}];",
        "",
        "# Step 1: mark the very first letter of every word (works at start-of-string too).",
        "lookup mark_bow {",
        "    ignore sub @WORD @ALPHA';",
        "    sub @ALPHA' by @ALPHA_BOW;",
        "} mark_bow;",
        "",
    ]

    exp_lookups: dict[tuple[bool, str, str], str] = {}
    exp_counter = 0

    def get_exp_lookup(target_glyph: str, comp: str) -> str:
        nonlocal exp_counter
        key = (target_glyph.endswith(".bow"), target_glyph, comp)
        name = exp_lookups.get(key)
        if name is None:
            exp_counter += 1
            name = f"e{exp_counter}"
            exp_lookups[key] = name
        return name

    by_len_first: dict[tuple[int, str], list[tuple[str, str]]] = defaultdict(list)
    for p, comp in sorted(prefs.items()):
        by_len_first[(len(p), p[0])].append((p, comp))
        if len(p) == 1:
            get_exp_lookup(lower_names[p[0]] + ".bow", comp)
            get_exp_lookup(upper_names[p[0].upper()] + ".bow", comp)
        else:
            get_exp_lookup(lower_names[p[-1]], comp)

    for (_is_bow, target_glyph, comp), lname in exp_lookups.items():
        ghosts = " ".join(lower_names[c] + ".gh" for c in comp)
        lines.append(f"lookup {lname} {{ sub {target_glyph} by {target_glyph} {ghosts}; }} {lname};")
    lines.append("")

    def emit_mode_lookups(tag: str, guard_class: str) -> list[str]:
        lookup_names: list[str] = []
        max_len = max(length for (length, _first) in by_len_first)
        for length in range(max_len, 0, -1):
            for first_ch in lower:
                items = by_len_first.get((length, first_ch))
                if not items:
                    continue
                lname = f"{tag}_{length}_{first_ch}"
                lookup_names.append(lname)
                lines.append(f"lookup {lname} {{")
                for p, comp in items:
                    if length == 1:
                        t_lo = lower_names[p[0]] + ".bow"
                        el_lo = get_exp_lookup(t_lo, comp)
                        lines.append(f"    ignore sub {t_lo}' {guard_class};")
                        lines.append(f"    sub {t_lo}' lookup {el_lo};")
                        t_hi = upper_names[p[0].upper()] + ".bow"
                        el_hi = get_exp_lookup(t_hi, comp)
                        lines.append(f"    ignore sub {t_hi}' {guard_class};")
                        lines.append(f"    sub {t_hi}' lookup {el_hi};")
                    else:
                        first_cls = f"[{lower_names[p[0]]}.bow {upper_names[p[0].upper()]}.bow]"
                        mid = " ".join(lower_names[c] for c in p[1:-1])
                        last = lower_names[p[-1]]
                        el = get_exp_lookup(last, comp)
                        ctx = f"{first_cls} {mid} {last}'" if mid else f"{first_cls} {last}'"
                        lines.append(f"    ignore sub {ctx} {guard_class};")
                        lines.append(f"    sub {ctx} lookup {el};")
                lines.append(f"}} {lname};")
        lines.append("")
        return lookup_names

    eol_lookups = emit_mode_lookups("eol", "@ANY_FOLLOW")
    eow_lookups = emit_mode_lookups("eow", "@WORD")

    lines.append("feature calt {")
    lines.append("    lookup mark_bow;")
    for lname in eol_lookups:
        lines.append(f"    lookup {lname};")
    lines.append("} calt;")
    lines.append("")

    lines.append("feature ss01 {")
    lines.append("    lookup mark_bow;")
    for lname in eow_lookups:
        lines.append(f"    lookup {lname};")
    lines.append("} ss01;")
    lines.append("")

    lines.append("lookup ghost_chain_pos {")
    for k in range(max_comp, 1, -1):
        back = " ".join(["@GHOST"] * (k - 1))
        lines.append(f"    pos {back} @GHOST' <{(k - 1) * adv} 0 0 0>;")
    lines.append("} ghost_chain_pos;")
    lines.append("")
    # Small uniform left nudge so the ghost completion sits snug against the
    # last typed letter (applied before the chain offset, values accumulate).
    lines.append("lookup ghost_nudge {")
    lines.append(f"    pos @GHOST' <{-GHOST_SHIFT} 0 0 0>;")
    lines.append("} ghost_nudge;")
    lines.append("")
    lines.append("feature dist {")
    lines.append("    lookup ghost_nudge;")
    lines.append("    lookup ghost_chain_pos;")
    lines.append("} dist;")
    lines.append("")

    lines.append("lookup ghost_inline_reset {")
    for k in range(max_comp, 1, -1):
        back = " ".join(["@GHOST"] * (k - 1))
        lines.append(f"    pos {back} @GHOST' <{-((k - 1) * adv)} 0 0 0>;")
    lines.append("} ghost_inline_reset;")
    lines.append("")
    lines.append("lookup ghost_inline_adv {")
    lines.append(f"    pos @GHOST' <0 0 {adv} 0>;")
    lines.append("} ghost_inline_adv;")
    lines.append("")
    lines.append("feature ss02 {")
    lines.append("    lookup ghost_inline_reset;")
    lines.append("    lookup ghost_inline_adv;")
    lines.append("} ss02;")
    lines.append("")

    return "\n".join(lines)


# ---------------------------------------------------------------- per-style build

def build_face(
    style: dict,
    args: argparse.Namespace,
    prefs: dict[str, str],
    max_actual_comp: int,
    fea: str,
    shared_written: bool,
) -> dict:
    base_path = args.base if args.base else os.path.join(args.base_dir, style["base"])
    if not os.path.exists(base_path):
        raise SystemExit(
            f"Base font for style {style['style']!r} not found: {base_path}\n"
            f"Pass --base-dir <folder with Liberation Mono TTFs> or --base <file> (single style)."
        )

    font = ttLib.TTFont(base_path, recalcTimestamp=False)
    # Drop inherited/irrelevant tables so our rules are clean and deterministic
    for tag in ("GSUB", "GPOS", "GDEF", "FFTM"):
        if tag in font:
            del font[tag]

    glyf = font["glyf"]
    hmtx = font["hmtx"]
    upm = font["head"].unitsPerEm
    cmap = font.getBestCmap()

    lower = "abcdefghijklmnopqrstuvwxyz"
    upper = lower.upper()
    digits = "0123456789"
    lower_names = {c: cmap[ord(c)] for c in lower}
    upper_names = {c: cmap[ord(c)] for c in upper}
    digit_names = [cmap[ord(c)] for c in digits]
    underscore_name = cmap[ord("_")]
    adv = hmtx[lower_names["a"]][0]

    word_chars = set(lower + upper + digits + "_")
    other_ascii_names: list[str] = []
    seen_other: set[str] = set()
    for code in range(32, 127):
        ch = chr(code)
        if ch in word_chars or code not in cmap:
            continue
        gname = cmap[code]
        if gname not in seen_other:
            seen_other.add(gname)
            other_ascii_names.append(gname)

    # 1. Word-initial markers (.bow), zero-width ghosts (.gh), underline layer (ul.gh).
    #    `.gh` is zero-width so the textarea caret stays pinned after the last typed
    #    character. TrueType hints on a 0-width glyph would distort its outline, so
    #    strip hints on `.gh` and point COLRv0 layer 1 at the ORIGINAL full-width
    #    base glyph (same outline, hinting, stroke weight, zero overlap).
    for ch in lower:
        base_name = lower_names[ch]
        glyph = clone_glyph(glyf[base_name])
        glyf[base_name + ".bow"] = glyph
        hmtx[base_name + ".bow"] = hmtx[base_name]

        ghost = clone_glyph(glyf[base_name], strip_hints=True)
        glyf[base_name + ".gh"] = ghost
        hmtx[base_name + ".gh"] = (0, hmtx[base_name][1])

    for ch in upper:
        base_name = upper_names[ch]
        glyf[base_name + ".bow"] = clone_glyph(glyf[base_name])
        hmtx[base_name + ".bow"] = hmtx[base_name]

    glyf["ul.gh"] = make_underline_glyph(adv, upm)
    hmtx["ul.gh"] = (adv, glyf["ul.gh"].xMin)

    font.setGlyphOrder(glyf.glyphOrder)

    # 2. COLRv0 + CPAL v1 palettes (6 built-in palettes)
    colr = newTable("COLR")
    colr.version = 0
    colr.ColorLayers = {}
    for ch in lower:
        base_name = lower_names[ch]
        gname = base_name + ".gh"
        colr.ColorLayers[gname] = [
            LayerRecord(name="ul.gh", colorID=1),
            LayerRecord(name=base_name, colorID=0),
        ]
    font["COLR"] = colr

    name_table = font["name"]
    name_table.names = []          # drop inherited Liberation Mono name records
    next_name_id = 256

    def add_name(text: str) -> int:
        nonlocal next_name_id
        nid = next_name_id
        next_name_id += 1
        name_table.setName(text, nid, 3, 1, 0x409)
        return nid

    cpal = newTable("CPAL")
    cpal.version = 1
    cpal.numPaletteEntries = 2
    cpal.palettes = []
    cpal.paletteTypes = []
    cpal.paletteLabels = []
    for pname, ptype, ghost_hex, ul_hex in PALETTES:
        cpal.palettes.append([hex_to_cpal_color(ghost_hex), hex_to_cpal_color(ul_hex)])
        cpal.paletteTypes.append(ptype)
        cpal.paletteLabels.append(add_name(pname))
    cpal.paletteEntryLabels = [add_name("Ghost Text"), add_name("Ghost Underline")]
    font["CPAL"] = cpal

    # 3. GSUB + GPOS from generated OpenType feature code
    if not shared_written:
        os.makedirs(args.out_dir, exist_ok=True)
        with open(OUT_FEA, "w", encoding="utf-8") as fh:
            fh.write(fea)
    builder.addOpenTypeFeaturesFromString(font, fea)

    # 4. Font metadata (OFL copyright / license / URL name records, per style)
    style_name = style["style"]
    ps_name = style["ps"]
    full_name = "AutoFont" if style_name == "Regular" else f"AutoFont {style_name}"
    copyright_text = (
        "Modified Version of Liberation Mono. "
        "Original: Digitized data copyright (c) 2010 Google Corporation; "
        "Copyright (c) 2012 Red Hat, Inc. "
        "AutoFont modifications: Copyright (c) 2026 Branislav Djalic."
    )
    license_text = (
        "This Font Software is licensed under the SIL Open Font License, Version 1.1. "
        f"See {REPO_URL}/blob/main/LICENSE for code and third-party data notices."
    )
    trademark_text = "AutoFont"
    description_text = (
        "AutoFont - ghost-autocomplete OpenType color font derived from Liberation Mono. "
        f"{REPO_URL}"
    )
    name_records = {
        0: copyright_text,
        1: "AutoFont",
        2: style_name,
        3: f"{ps_name};1.0.0",
        4: full_name,
        5: "Version 1.0.0",
        6: ps_name,
        7: trademark_text,
        8: "Branislav Djalic",
        9: "Steve Matteson (Liberation Mono design)",
        10: description_text,
        11: f"{REPO_URL}/blob/main/LICENSE",
        12: f"{REPO_URL}/blob/main/LICENSE",
        13: license_text,
        14: "https://openfontlicense.org/",
        16: "AutoFont",
        17: style_name,
    }
    for nid, text in name_records.items():
        for plat, enc, lang in ((3, 1, 0x409), (1, 0, 0)):
            name_table.setName(text, nid, plat, enc, lang)

    os.makedirs(args.out_dir, exist_ok=True)
    if args.out:
        ttf_path = args.out
        woff2_path = os.path.splitext(args.out)[0] + ".woff2"
    else:
        ttf_path = os.path.join(args.out_dir, style["file"] + ".ttf")
        woff2_path = os.path.join(args.out_dir, style["file"] + ".woff2")

    font.save(ttf_path)
    ttf_kb = os.path.getsize(ttf_path) / 1024

    # 5. WOFF2 (recalcTimestamp=False keeps TTF head.modified -> byte-identical builds)
    wfont = ttLib.TTFont(ttf_path, recalcTimestamp=False)
    wfont.flavor = "woff2"
    wfont.save(woff2_path)
    woff2_kb = os.path.getsize(woff2_path) / 1024

    print(
        f"  {style_name:<11} TTF {ttf_kb:6.1f} KB  WOFF2 {woff2_kb:5.1f} KB  "
        f"{len(font.getGlyphOrder())} glyphs -> {ttf_path}"
    )
    return {"style": style, "ttf": ttf_path, "woff2": woff2_path, "glyphs": len(font.getGlyphOrder())}


def write_family_zip(style_files: list[dict], zip_path: str) -> None:
    """Create a deterministic zip with all four TTF/WOFF2 faces + license files."""
    files: list[tuple[str, str]] = []
    for entry in style_files:
        files.append((os.path.basename(entry["ttf"]), entry["ttf"]))
        files.append((os.path.basename(entry["woff2"]), entry["woff2"]))
    for extra, arc in (("LICENSE", "LICENSE"), ("licenses/OFL-1.1.txt", "OFL-1.1.txt")):
        if os.path.exists(extra):
            files.append((arc, extra))

    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for arcname, path in files:
            info = zipfile.ZipInfo(arcname, date_time=(2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            with open(path, "rb") as fh:
                zf.writestr(info, fh.read())


# ---------------------------------------------------------------- main

def main() -> None:
    t0 = time.perf_counter()
    ap = argparse.ArgumentParser(description="Build AutoFont English autocomplete color font (4 styles).")
    ap.add_argument("--words", type=int, default=MAX_WORDS)
    ap.add_argument("--max-prefix", type=int, default=MAX_PREFIX)
    ap.add_argument("--max-comp", type=int, default=MAX_COMPLETION)
    ap.add_argument("--base-dir", default=BASE_DIR,
                    help="Folder containing LiberationMono-{Regular,Bold,Italic,BoldItalic}.ttf")
    ap.add_argument("--base", default=None,
                    help="Explicit base TTF (single --style only)")
    ap.add_argument("--style", default="all",
                    choices=["all", "regular", "bold", "italic", "bolditalic"],
                    help="Which style to build (default: all 4 RIBBI styles)")
    ap.add_argument("--out", default=None,
                    help="Explicit output TTF path (single --style only)")
    ap.add_argument("--word-list", default=WORD_LIST)
    ap.add_argument("--dict-list", default=DICT_LIST)
    ap.add_argument("--out-dir", default=OUT_DIR)
    args = ap.parse_args()

    if args.style == "all" and (args.base or args.out):
        ap.error("--base/--out can only be used with a single --style (regular|bold|italic|bolditalic)")
    if args.style != "all" and args.out is None and args.base is None:
        # single-style builds still write to out-dir; fine
        pass

    words = load_words(args.word_list, args.dict_list, args.words)
    prefs = build_prefix_map(words, args.max_prefix, args.max_comp)
    max_actual_comp = max(len(c) for c in prefs.values())
    print(f"Loaded {len(words)} clean words -> {len(prefs)} prefixes "
          f"(len 1..{args.max_prefix}, max completion {max_actual_comp})")

    # Build the .fea once using the Regular base (glyph names / metrics are shared
    # across all four Liberation Mono styles).
    regular_base = args.base if args.base else os.path.join(args.base_dir, STYLES[0]["base"])
    probe = ttLib.TTFont(regular_base, recalcTimestamp=False)
    probe_cmap = probe.getBestCmap()
    probe_upm = probe["head"].unitsPerEm
    probe_hmtx = probe["hmtx"]
    lower = "abcdefghijklmnopqrstuvwxyz"
    upper = lower.upper()
    probe_lnames = {c: probe_cmap[ord(c)] for c in lower}
    probe_unames = {c: probe_cmap[ord(c)] for c in upper}
    probe_dnames = [probe_cmap[ord(c)] for c in "0123456789"]
    probe_underscore = probe_cmap[ord("_")]
    probe_adv = probe_hmtx[probe_lnames["a"]][0]
    word_chars = set(lower + upper + "0123456789_")
    probe_other: list[str] = []
    seen_o: set[str] = set()
    for code in range(32, 127):
        ch = chr(code)
        if ch in word_chars or code not in probe_cmap:
            continue
        g = probe_cmap[code]
        if g not in seen_o:
            seen_o.add(g)
            probe_other.append(g)
    del probe

    fea = generate_fea(
        prefs=prefs,
        lower_names=probe_lnames,
        upper_names=probe_unames,
        digit_names=probe_dnames,
        underscore_name=probe_underscore,
        other_ascii_names=probe_other,
        adv=probe_adv,
        max_comp=max_actual_comp,
    )
    print(f"Compiling OpenType features ({len(fea):,} bytes per style)...")

    selected = STYLES if args.style == "all" else [s for s in STYLES if s["key"] == args.style]

    built: list[dict] = []
    for idx, style in enumerate(selected):
        built.append(
            build_face(
                style,
                args,
                prefs,
                max_actual_comp,
                fea,
                shared_written=(idx > 0 or args.style != "all"),
            )
        )

    # 6. Export exact prefix map JSON + classic JS (works over file:// without CORS)
    payload = json.dumps(prefs, separators=(",", ":"))
    os.makedirs(args.out_dir, exist_ok=True)
    with open(OUT_JSON, "w", encoding="utf-8") as fh:
        fh.write(payload)
    with open(OUT_PREFIXES_JS, "w", encoding="utf-8") as fh:
        fh.write("window.AUTOFONT_PREFIXES = " + payload + ";\n")
    json_kb = os.path.getsize(OUT_JSON) / 1024
    print(f"Saved {OUT_JSON} + {OUT_PREFIXES_JS} ({json_kb:.1f} KB)")

    # 7. Family ZIP once all four faces exist in out-dir
    all_present = all(
        os.path.exists(os.path.join(args.out_dir, s["file"] + ".ttf"))
        and os.path.exists(os.path.join(args.out_dir, s["file"] + ".woff2"))
        for s in STYLES
    )
    if all_present and args.out is None:
        zip_path = os.path.join(args.out_dir, "AutoFont-Family.zip")
        family_entries = [
            {
                "ttf": os.path.join(args.out_dir, s["file"] + ".ttf"),
                "woff2": os.path.join(args.out_dir, s["file"] + ".woff2"),
            }
            for s in STYLES
        ]
        write_family_zip(family_entries, zip_path)
        zip_kb = os.path.getsize(zip_path) / 1024
        print(f"Saved {zip_path} ({zip_kb:.1f} KB) in {time.perf_counter() - t0:.2f}s")
    else:
        missing = [s["style"] for s in STYLES if not os.path.exists(os.path.join(args.out_dir, s["file"] + ".ttf"))]
        print(f"Family ZIP skipped (missing styles: {', '.join(missing)}) in {time.perf_counter() - t0:.2f}s")


if __name__ == "__main__":
    main()
