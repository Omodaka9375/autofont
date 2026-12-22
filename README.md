# AutoFont

## What it does

Type `Hello wor` in a plain textarea using AutoFont and the font paints `ld` right after it, in grey, with a single underline running under the whole completion. The letters are pixel-for-pixel identical to the typed ones, because the ghost layer reuses the original glyph outlines. The textarea value is still `Hello wor`. Press Tab and an optional 20-line helper commits the word.

Nothing about the rendering needs JavaScript. Drop the font on a <textarea> with font-feature-settings: "calt" 1 and the browser does the rest through its own OpenType shaper.

## Family styles (RIBBI)

AutoFont ships as a complete 4-style monospace family derived from Liberation Mono, so it drops into any editor or app that uses `font-weight: bold`, `font-style: italic`, or both:

| File | Weight | Style |
| --- | --- | --- |
| `dist/AutoFont-Regular.*` | 400 | normal |
| `dist/AutoFont-Bold.*` | 700 | normal |
| `dist/AutoFont-Italic.*` | 400 | italic |
| `dist/AutoFont-BoldItalic.*` | 700 | italic |
| `dist/AutoFont-Family.zip` | all four TTF + WOFF2 faces + licenses | bundle |

Each face carries the full autocomplete GSUB/GPOS rules and the same 6 COLRv0/CPAL v1 palettes.

## What makes it work cleanly

1. **Zero mid-word false positives**: A `mark_bow` pass (`ignore sub @WORD @ALPHA'; sub @ALPHA' by @ALPHA_BOW;`) tags only the first letter of each word (lowercase and Title Case), working identically at start-of-string and after spaces/punctuation, while never firing inside words like `xth`, `test_th`, or `123th`.
2. **End-of-line targeting (`calt`, default on)**: Rules ignore any prefix followed by another visible character (`@ANY_FOLLOW`), so ghost completions appear right where you are typing at the end of a line and vanish automatically once you type a space or keep typing.
3. **Caret-safe zero-width ghosts (`dist` GPOS)**: Instead of baking thousands of wide ligatures that push the `<textarea>` caret past the ghost text, AutoFont adds only 79 extra glyphs (`a-z.bow`, `A-Z.bow`, zero-width `a-z.gh`, and `ul.gh`), expands prefixes via deduplicated `MultipleSubst`, and shifts ghosts sequentially right in `dist` (active even with `font-kerning: none`).
4. **Smart clean dictionary (6,135 prefixes, 1-6 letters)**: Top 5,000 English words from `google-10000-english-usa-no-swears.txt` intersected with `words_alpha.txt`, skipping complete common words (`the`, `and`, `work`, `he`, ...) so finished words are never nagged. Supports both lowercase (`compu` -> `computer`) and Title Case (`Compu` -> `Computer`).
5. **COLRv0 + CPAL v1 color palettes**: Ghost glyphs paint on two color layers (ghost text + subtle underline) across 6 built-in palettes (`Light`, `Dark`, `Ocean`, `Emerald`, `Amber`, `Rose`) with proper light/dark flags for CSS `font-palette: light | dark` and `@font-palette-values`. Typed text stays uncolored and inherits your CSS `color`.

## OpenType features

| Feature | Default | Behavior |
| --- | --- | --- |
| `calt` | On | Autocomplete at end of line/run only (editor mode) |
| `ss01` | Off | Autocomplete at every word boundary on the line (set `"calt" 0, "ss01" 1`) |
| `ss02` | Off | Inline flow mode: gives ghost glyphs real advance width instead of zero-width overlay |
| `dist` | On | Positions zero-width ghost characters sequentially right without shifting caret |

## Use with CSS

```css
@font-face {
  font-family: "AutoFont";
  font-style: normal; font-weight: 400;
  src: url("./dist/AutoFont-Regular.woff2") format("woff2");
}
@font-face {
  font-family: "AutoFont";
  font-style: normal; font-weight: 700;
  src: url("./dist/AutoFont-Bold.woff2") format("woff2");
}
@font-face {
  font-family: "AutoFont";
  font-style: italic; font-weight: 400;
  src: url("./dist/AutoFont-Italic.woff2") format("woff2");
}
@font-face {
  font-family: "AutoFont";
  font-style: italic; font-weight: 700;
  src: url("./dist/AutoFont-BoldItalic.woff2") format("woff2");
}

textarea, pre, code {
  font-family: "AutoFont", monospace;
  font-kerning: none;
  font-feature-settings: "calt" 1;
  font-palette: light; /* or dark, or custom @font-palette-values */
}
```

Because the faces use canonical RIBBI weight/style metadata (`OS/2.usWeightClass`, `OS/2.fsSelection`, `head.macStyle`, `post.italicAngle`, plus name IDs 1/2/4/6/16/17), `font-weight: bold`, `font-style: italic`, `<strong>`, and `<em>` pick the right face automatically.

## Build and verify

```powershell
pip install "fonttools>=4.60" brotli uharfbuzz
# words_alpha.txt is not committed (4.2 MB) - fetch it first:
#   https://raw.githubusercontent.com/dwyl/english-words/master/words_alpha.txt
python build.py         # builds all 4 styles (TTF+WOFF2) + zip + prefixes.{json,js}
python verify.py        # HarfBuzz + WOFF2 + metadata checks across 12,270 variants x 4 styles
python browser_test.py  # headless-Chrome end-to-end demo/Tab/palette/style checks
```

Builder flags: `--words 5000 --max-prefix 6 --max-comp 14 --base-dir <folder> --style all|regular|bold|italic|bolditalic`.
On Windows the default base folder is `C:\Windows\Fonts` (the four `LiberationMono-*.ttf` faces);
pass `--base-dir` elsewhere. Single-style builds accept `--base <file> --out <file>`.
Builds are timestamp-free (`recalcTimestamp=False`) and the family zip uses fixed member timestamps,
so identical inputs produce byte-identical fonts and zip.

## Files

```text
build.py         Font compiler for all 4 RIBBI styles (GSUB + GPOS + COLRv0 + CPAL v1 + WOFF2 + zip + prefixes.json/js)
verify.py        HarfBuzz + WOFF2 + metadata checks (12,270 exhaustive samples per style)
browser_test.py  Headless-Chrome end-to-end test for index.html (CDP)
index.html       Interactive playground (styles, palettes, modes, Tab-to-accept)
LICENSE          MIT license + third-party asset notices
licenses/        OFL-1.1.txt (SIL Open Font License for the font binaries)
dist/            Built AutoFont-{Regular,Bold,Italic,BoldItalic}.{ttf,woff2}, AutoFont-Family.zip,
                 AutoFont.fea, prefixes.json and prefixes.js
words/           Word frequency list + English dictionary filter
```

The font is self-contained: `prefixes.json` / `prefixes.js` are **only** the
optional Tab-to-accept dictionary for the demo page, not required for ghost
rendering. The `.js` copy exists solely so opening `index.html` directly from
disk can load the dictionary without a local web server; `index.html` never
fetches `prefixes.json` when the `.js` global is already present.

## License

Project code is MIT licensed (see `LICENSE`). The built font binaries are
derived from Liberation Mono and remain under the SIL Open Font License 1.1
(`licenses/OFL-1.1.txt`); the font was renamed to `AutoFont` per OFL
requirements.
