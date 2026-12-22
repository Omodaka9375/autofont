"""Comprehensive HarfBuzz + fontTools verification suite for AutoFont (all 4 styles)."""
from __future__ import annotations

import json
import sys
import zipfile
import uharfbuzz
from fontTools import ttLib

from build import GHOST_SHIFT

STYLES = [
    # file stem, style name (ID 2), PS name (ID 6), usWeight, italic, macStyle
    ("AutoFont-Regular", "Regular", "AutoFont-Regular", 400, False, 0b0),
    ("AutoFont-Bold", "Bold", "AutoFont-Bold", 700, False, 0b1),
    ("AutoFont-Italic", "Italic", "AutoFont-Italic", 400, True, 0b10),
    ("AutoFont-BoldItalic", "Bold Italic", "AutoFont-BoldItalic", 700, True, 0b11),
]

JSON_PATH = "dist/prefixes.json"
ZIP_PATH = "dist/AutoFont-Family.zip"

with open(JSON_PATH, encoding="utf-8") as fh:
    PREFIXES: dict[str, str] = json.load(fh)

assert len(PREFIXES) == 6135, f"expected 6135 prefixes, got {len(PREFIXES)}"

# Verify the family zip exists and contains all 4 styles + licenses
with zipfile.ZipFile(ZIP_PATH) as zf:
    names = set(zf.namelist())
    for stem, *_ in STYLES:
        assert f"{stem}.ttf" in names, f"missing {stem}.ttf in {ZIP_PATH}"
        assert f"{stem}.woff2" in names, f"missing {stem}.woff2 in {ZIP_PATH}"
    assert "LICENSE" in names and "OFL-1.1.txt" in names
print("PASS: Family zip contains 4 styles (TTF + WOFF2) + licenses")

for stem, style_name, ps_name, weight, italic, mac_style in STYLES:
    ttf_path = f"dist/{stem}.ttf"
    woff2_path = f"dist/{stem}.woff2"

    font = ttLib.TTFont(ttf_path)
    order = font.getGlyphOrder()
    adv = font["hmtx"]["a"][0]

    # Verify WOFF2 round-trips cleanly
    wfont = ttLib.TTFont(woff2_path)
    assert wfont.getGlyphOrder() == order, f"{stem}: WOFF2 glyph order mismatch"
    assert "COLR" in wfont and "CPAL" in wfont, f"{stem}: WOFF2 missing COLR/CPAL"
    assert wfont["CPAL"].version == 1, f"{stem}: CPAL should be version 1"
    assert wfont["CPAL"].paletteTypes[:2] == [1, 2], f"{stem}: CPAL light/dark flags missing"

    # COLRv0 layers must reference the original full-width glyphs (never 0-width copies)
    for ch in "abcdefghijklmnopqrstuvwxyz":
        layers = [(l.name, l.colorID) for l in wfont["COLR"].ColorLayers[ch + ".gh"]]
        assert layers == [("ul.gh", 1), (ch, 0)], f"{stem}: bad COLR layers for {ch}.gh: {layers}"
        assert len(wfont["glyf"][ch + ".gh"].program.getBytecode()) == 0, f"{stem}: {ch}.gh must be unhinted"
        assert wfont["hmtx"][ch + ".gh"][0] == 0, f"{stem}: {ch}.gh must have 0 advanceWidth"
        assert wfont["hmtx"][ch][0] == adv, f"{stem}: {ch} must have full advanceWidth"
    assert wfont["hmtx"]["ul.gh"][0] == adv, f"{stem}: ul.gh layer must have full advanceWidth"
    # Underline layer must span the whole cell edge-to-edge so consecutive ghost
    # cells tile into ONE continuous underline (no gaps between letters).
    ul = wfont["glyf"]["ul.gh"]
    assert ul.xMin == 0 and ul.xMax == adv, f"{stem}: ul.gh must span 0..{adv}, got {ul.xMin}..{ul.xMax}"

    # Font name / license metadata checks
    name_strings = {(r.nameID, r.platformID): r.toUnicode() for r in wfont["name"].names}
    for nid in (0, 1, 2, 3, 4, 6, 13, 14, 16, 17):
        assert (nid, 3) in name_strings, f"{stem}: missing name ID {nid} for Windows platform"
        assert (nid, 1) in name_strings, f"{stem}: missing name ID {nid} for Mac platform"
    assert name_strings[(1, 3)] == "AutoFont", f"{stem}: family name mismatch: {name_strings[(1, 3)]!r}"
    assert name_strings[(2, 3)] == style_name, f"{stem}: subfamily mismatch: {name_strings[(2, 3)]!r}"
    assert name_strings[(6, 3)] == ps_name, f"{stem}: PS name mismatch: {name_strings[(6, 3)]!r}"
    assert name_strings[(16, 3)] == "AutoFont", f"{stem}: typographic family mismatch"
    assert name_strings[(17, 3)] == style_name, f"{stem}: typographic subfamily mismatch"
    assert "Liberation Mono" in name_strings[(0, 3)]
    assert "SIL Open Font License" in name_strings[(13, 3)]
    assert "Liberation Mono" not in name_strings[(1, 3)], "OFL: foundation family name must be renamed"

    # RIBBI weight/italic flags must distinguish the 4 faces
    assert wfont["OS/2"].usWeightClass == weight, f"{stem}: usWeightClass {wfont['OS/2'].usWeightClass} != {weight}"
    assert bool(wfont["OS/2"].fsSelection & 1) == italic, f"{stem}: fsSelection italic bit mismatch"
    assert wfont["head"].macStyle == mac_style, f"{stem}: macStyle {bin(wfont['head'].macStyle)} != {bin(mac_style)}"
    if italic:
        assert wfont["post"].italicAngle < 0, f"{stem}: italic angle should be negative"
    else:
        assert wfont["post"].italicAngle == 0, f"{stem}: upright font should have italicAngle 0"

    fb = uharfbuzz.Face(open(ttf_path, "rb").read())
    hf = uharfbuzz.Font(fb)

    def shape(text: str, features: dict[str, bool] | None = None):
        buf = uharfbuzz.Buffer()
        buf.add_str(text)
        buf.guess_segment_properties()
        uharfbuzz.shape(hf, buf, features=features or {"calt": True, "kern": False})
        out = []
        x = 0
        for info, pos in zip(buf.glyph_infos, buf.glyph_positions):
            gname = order[info.codepoint]
            out.append((gname, x + pos.x_offset, pos.x_advance))
            x += pos.x_advance
        return out, x

    def extract_ghost_text(glyphs) -> str:
        return "".join(name[:-3] for name, _, _ in glyphs if name.endswith(".gh"))

    def check_positions_caret_safe(text: str, expected_ghost: str, features=None):
        glyphs, total_x = shape(text, features)
        ghost = extract_ghost_text(glyphs)
        assert ghost == expected_ghost, f"{stem} {text!r}: expected ghost {expected_ghost!r}, got {ghost!r}"
        expected_total_x = len(text) * adv
        assert total_x == expected_total_x, (
            f"{stem} {text!r}: caret advance drifted! expected {expected_total_x}, got {total_x}"
        )
        ghost_xs = [gx for name, gx, _ in glyphs if name.endswith(".gh")]
        if ghost_xs:
            expected_start = len(text) * adv - GHOST_SHIFT
            expected_xs = [expected_start + i * adv for i in range(len(ghost_xs))]
            assert ghost_xs == expected_xs, f"{stem} {text!r}: ghost x positions {ghost_xs} != {expected_xs}"

    def check_inline_mode(text: str, expected_ghost: str):
        glyphs, total_x = shape(text, {"calt": True, "ss02": True, "kern": False})
        ghost = extract_ghost_text(glyphs)
        assert ghost == expected_ghost, f"{stem} inline {text!r}: expected {expected_ghost!r}, got {ghost!r}"
        expected_total_x = (len(text) + len(expected_ghost)) * adv
        assert total_x == expected_total_x, f"{stem} inline {text!r}: total_x {total_x} != {expected_total_x}"
        xs = [gx for _, gx, _ in glyphs]
        expected_xs = [
            i * adv - (GHOST_SHIFT if name.endswith(".gh") else 0)
            for i, (name, _, _) in enumerate(glyphs)
        ]
        assert xs == expected_xs, f"{stem} inline {text!r}: xs {xs} != {expected_xs}"

    # 1. Default EOL mode (calt, kern=False proves dist works with font-kerning: none)
    eol_cases = [
        ("t", PREFIXES["t"]),
        ("th", PREFIXES["th"]),
        ("the", ""),
        ("th ", ""),
        ("xth", ""),
        ("hello", ""),
        ("hel", PREFIXES["hel"]),
        ("hell", PREFIXES["hell"]),
        ("compu", PREFIXES["compu"]),
        ("devel", PREFIXES["devel"]),
        ("develo", PREFIXES["develo"]),
        ("envir", PREFIXES["envir"]),
        ("tomor", PREFIXES["tomor"]),
        ("T", PREFIXES["t"]),
        ("Th", PREFIXES["th"]),
        ("Compu", PREFIXES["compu"]),
        ("Develo", PREFIXES["develo"]),
        ("I love compu", PREFIXES["compu"]),
        ("I love compu ", ""),
        ("the quick brown fox jum", PREFIXES.get("jum", "")),
        ("test_th", ""),
        ("123th", ""),
        ("(th", PREFIXES["th"]),
        ('"devel', PREFIXES["devel"]),
        ("TH", ""),
    ]
    for txt, exp in eol_cases:
        check_positions_caret_safe(txt, exp)

    # 2. Inline flow mode (ss02)
    for txt in ("th", "compu", "Develo", "I love envir"):
        key = txt.split()[-1].lower()
        check_inline_mode(txt, PREFIXES[key])

    # 3. All-word-boundaries mode (ss01)
    glyphs_all, _ = shape("th and compu ", {"calt": False, "ss01": True, "kern": False})
    ghosts_all = extract_ghost_text(glyphs_all)
    assert ghosts_all == PREFIXES["th"] + PREFIXES["compu"], f"{stem}: ss01 failed: {ghosts_all!r}"
    glyphs_xth, _ = shape("xth ", {"calt": False, "ss01": True, "kern": False})
    assert extract_ghost_text(glyphs_xth) == "", f"{stem}: ss01 fired on xth: {glyphs_xth}"

    # 4. Exhaustive check across ALL prefixes (lowercase + Title Case)
    failures = 0
    for p, comp in PREFIXES.items():
        for variant in (p, p[0].upper() + p[1:]):
            glyphs, total_x = shape(variant)
            got = extract_ghost_text(glyphs)
            if got != comp or total_x != len(variant) * adv:
                print(f"FAIL {stem} {variant!r}: expected {comp!r}, got {got!r} (total_x={total_x})")
                failures += 1
                if failures >= 10:
                    sys.exit(1)
    assert failures == 0
    print(
        f"PASS [{style_name:<11}] {len(order)} glyphs, adv={adv}, "
        f"{len(eol_cases)} EOL + ss01/ss02 + {len(PREFIXES) * 2:,} exhaustive checks"
    )

print("ALL 4 STYLES VERIFIED")
