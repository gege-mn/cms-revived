"""Turned brackets for vertical text, and the vertical metrics they stand on.

Browsers set Mongolian sideways but stand 〈 〉 《 》 upright (Unicode Vertical_Orientation Tr),
expecting the font to turn them. Without `vert` they pointed across the column at a full em.
Their turned forms are the font's own outlines turned a quarter clockwise, placed where setting
the line sideways puts them, and taken only in vertical text (`vert`, `vrt2`).
"""

from __future__ import annotations

from pathlib import Path

import uharfbuzz as hb
from fontTools.misc.transform import Transform
from fontTools.pens.recordingPen import DecomposingRecordingPen
from fontTools.pens.transformPen import TransformPen
from ufo2ft.util import makeOfficialGlyphOrder
from ufoLib2 import Font

# The characters in the cmap whose Vertical_Orientation is Tr: no other one is set upright.
TURNED = (0x3008, 0x3009, 0x300A, 0x300B)
SUFFIX = ".vert"
TOLERANCE = 1  # font units between the turned ink and the line set sideways


def add(ufo: Font) -> dict[str, str]:
    info = ufo.info
    ascent, descent = info.openTypeHheaAscender, info.openTypeHheaDescender
    em = ascent - descent
    middle = (ascent + descent) // 2  # a browser centres a column on the middle of the line box
    origin = ascent - em // 16  # keeps the turned ink inside the font's bounding box

    # The glyphs keep their ids: the turned forms go after every other glyph.
    order = makeOfficialGlyphOrder(ufo)
    # What a browser gives a glyph when the font has no vmtx: an em of line box, hung from the
    # ascender. Only upright glyphs read it, and the letters are set sideways.
    for glyph in ufo:
        glyph.height = em
        glyph.verticalOrigin = ascent
    info.openTypeVheaVertTypoAscender = em // 2
    info.openTypeVheaVertTypoDescender = -(em // 2)
    info.openTypeVheaVertTypoLineGap = 0
    info.openTypeVheaCaretSlopeRise = 0
    info.openTypeVheaCaretSlopeRun = 1
    info.openTypeVheaCaretOffset = 0

    cmap = {code_point: glyph.name for glyph in ufo for code_point in glyph.unicodes}
    turned = {}
    for code_point in TURNED:
        name = cmap[code_point]
        source = ufo[name]
        recording = DecomposingRecordingPen(ufo)
        source.draw(recording)
        glyph = ufo.newGlyph(name + SUFFIX)
        # Up the letter becomes right of the column, along the line becomes down it.
        recording.replay(TransformPen(glyph.getPen(), Transform(0, -1, 1, 0, em // 2 - middle, origin)))
        glyph.width = em
        glyph.height = source.width
        glyph.verticalOrigin = origin
        turned[name] = glyph.name
    ufo.glyphOrder = order + list(turned.values())
    return turned


def features(turned: dict[str, str]) -> str:
    rules = "".join(f"    sub {name} by {form};\n" for name, form in turned.items())
    return f"\nlookup turned {{\n{rules}}} turned;\n\nfeature vert {{\n    lookup turned;\n}} vert;\n\nfeature vrt2 {{\n    lookup turned;\n}} vrt2;\n"


def _shape(font: hb.Font, text: str, direction: str, features: dict | None = None) -> list[tuple]:
    buffer = hb.Buffer()
    buffer.add_str(text)
    buffer.direction = direction
    buffer.script = "Mong"
    hb.shape(font, buffer, features)
    return [(font.glyph_to_string(info.codepoint), info.codepoint, position) for info, position in zip(buffer.glyph_infos, buffer.glyph_positions)]


def check(path: Path) -> tuple[list[str], int]:
    """What is wrong with the turned brackets as HarfBuzz sets them; and the largest offset.

    Each bracket set upright in a column is held to the same bracket in the line set sideways,
    turned a quarter clockwise about the middle of the line box: its ink box and its advance."""

    blob = hb.Blob.from_file_path(path)
    font = hb.Font(hb.Face(blob))
    ascent, descent = font.get_font_extents("ltr").ascender, font.get_font_extents("ltr").descender
    middle = (ascent + descent) / 2
    problems, largest = [], 0
    for code_point in TURNED:
        text = chr(code_point)
        [(name, gid, flat)] = _shape(font, text, "ltr")
        [(upright, upright_gid, set_)] = _shape(font, text, "ttb")
        for tag in ("vert", "vrt2"):
            [(by, _, _)] = _shape(font, text, "ttb", {"vert": tag == "vert", "vrt2": tag == "vrt2"})
            if by != name + SUFFIX:
                problems.append(f"U+{code_point:04X}: {tag} gives {by}, not {name + SUFFIX}")
        if upright != name + SUFFIX:
            continue
        line = font.get_glyph_extents(gid)
        column = font.get_glyph_extents(upright_gid)
        # (left, right, top, bottom) in the column, x to the right, y down, from the pen
        sideways = (line.y_bearing + line.height - middle, line.y_bearing - middle, line.x_bearing, line.x_bearing + line.width)
        standing = (
            set_.x_offset + column.x_bearing,
            set_.x_offset + column.x_bearing + column.width,
            -(set_.y_offset + column.y_bearing),
            -(set_.y_offset + column.y_bearing + column.height),
        )
        off = max(abs(a - b) for a, b in zip(sideways, standing))
        off = max(off, abs(-set_.y_advance - flat.x_advance))
        largest = max(largest, off)
        if off > TOLERANCE:
            problems.append(f"U+{code_point:04X}: {off} units from where the line set sideways puts it")
    return problems, largest
