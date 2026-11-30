#!/usr/bin/env python
# -*- coding: utf-8 -*-
#
# This file is part of RTFDE.
# Copyright © 2026 seamus tuohy, <code@seamustuohy.com>
#
# This program is free software: you can redistribute it and/or modify it
# under the terms of the GNU General Public License as published by the Free
# Software Foundation, either version 3 of the License, or (at your option)
# any later version.
#
# This program is distributed in the hope that it will be useful, but WITHOUT
# ANY WARRANTY; without even the implied warranty of MERCHANTABILITY or
# FITNESS FOR A PARTICULAR PURPOSE. See the included LICENSE file for details.
from __future__ import annotations

import argparse
import codecs
import json
import tempfile
import requests
from dataclasses import dataclass, field
from pathlib import Path

import logging
logging.basicConfig(level=logging.ERROR)
log = logging.getLogger(__name__)

class BestFitFormatError(ValueError):
    pass

def _number(value: str, *, line: int) -> int:
    try:
        return int(value, 0)
    except ValueError as exc:
        raise BestFitFormatError(f"Line {line}: invalid number {value!r}.") from exc

def _lines(path: str | Path):
    # latin-1 is deliberate: comments can contain arbitrary legacy bytes.
    with open(path, "r", encoding="latin-1", newline="") as file:
        for line_number, raw in enumerate(file, 1):
            fields = raw.split(";", 1)[0].split()
            if fields:
                yield line_number, fields

def parse_bestfit(path: str | Path) -> dict:
    """
    Parse a Microsoft Windows BestFit table into codec-ready maps.

    DBCSTABLE sections occur once per DBCS lead byte. The lead bytes are
    expanded from DBCSRANGE and consumed in declaration order.
    """
    lines = list(_lines(path))
    index = 0

    code_page: int | None = None
    max_char_size: int | None = None
    lead_bytes: list[int] = []
    lead_index = 0

    decode_map: dict[bytes, str] = {}
    encode_map: dict[str, bytes] = {}

    seen = set()
    ended = False

    def fail(line: int, message: str) -> None:
        raise BestFitFormatError(f"Line {line}: {message}")

    def take_rows(count: int, section: str):
        nonlocal index

        if count < 0:
            fail(lines[index - 1][0], f"{section} count cannot be negative.")

        if index + count > len(lines):
            fail(
                lines[index - 1][0],
                f"{section} declares {count} rows, but the file ends early.",
            )

        rows = lines[index:index + count]
        index += count
        return rows

    def section_count(line: int, fields: list[str], section: str) -> int:
        if len(fields) != 2:
            fail(line, f"expected '{section} <count>'.")
        return _number(fields[1], line=line)

    def add_decode(line: int, source: bytes, utf16: int) -> None:
        if not 0 <= utf16 <= 0xFFFF:
            fail(line, f"Unicode value 0x{utf16:X} is outside UTF-16.")

        if 0xD800 <= utf16 <= 0xDFFF:
            fail(line, "surrogate code points are not valid codec characters.")

        if source in decode_map:
            fail(line, f"duplicate decode mapping for {source.hex()}.")

        decode_map[source] = chr(utf16)

    def add_encode(line: int, utf16: int, encoded: int) -> None:
        if not 0 <= utf16 <= 0xFFFF:
            fail(line, f"Unicode value 0x{utf16:X} is outside UTF-16.")

        if 0xD800 <= utf16 <= 0xDFFF:
            fail(line, "surrogate code points are not valid codec characters.")

        if not 0 <= encoded <= 0xFFFF:
            fail(line, f"encoded value 0x{encoded:X} exceeds two bytes.")

        char = chr(utf16)

        if char in encode_map:
            fail(line, f"duplicate encode mapping for U+{utf16:04X}.")

        encoded_bytes = (
            bytes([encoded])
            if encoded <= 0xFF
            else encoded.to_bytes(2, "big")
        )

        encode_map[char] = encoded_bytes

    while index < len(lines):
        line, fields = lines[index]
        index += 1

        keyword = fields[0].upper()

        if keyword == "CODEPAGE":
            if "CODEPAGE" in seen:
                fail(line, "duplicate CODEPAGE section.")
            if len(fields) != 2:
                fail(line, "expected 'CODEPAGE <number>'.")

            code_page = _number(fields[1], line=line)
            seen.add("CODEPAGE")

        elif keyword == "CPINFO":
            if "CPINFO" in seen:
                fail(line, "duplicate CPINFO section.")
            if len(fields) != 4:
                fail(line, "expected 'CPINFO <max-size> <default-char> <default-unicode>'.")

            max_char_size = _number(fields[1], line=line)

            if max_char_size not in (1, 2):
                fail(line, f"unsupported maximum character size {max_char_size}.")

            # Validate, even though codec error handling controls replacements.
            default_char = _number(fields[2], line=line)
            default_unicode = _number(fields[3], line=line)

            if not 0 <= default_char <= 0xFFFF:
                fail(line, "default character is outside two-byte range.")
            if not 0 <= default_unicode <= 0xFFFF:
                fail(line, "default Unicode character is outside UTF-16.")

            seen.add("CPINFO")

        elif keyword == "MBTABLE":
            if "MBTABLE" in seen:
                fail(line, "duplicate MBTABLE section.")

            count = section_count(line, fields, "MBTABLE")

            for row_line, row in take_rows(count, "MBTABLE"):
                if len(row) != 2:
                    fail(row_line, "MBTABLE rows require exactly two fields.")

                byte = _number(row[0], line=row_line)
                utf16 = _number(row[1], line=row_line)

                if not 0 <= byte <= 0xFF:
                    fail(row_line, "MBTABLE byte is outside 0x00..0xFF.")

                add_decode(row_line, bytes([byte]), utf16)

            seen.add("MBTABLE")

        elif keyword == "DBCSRANGE":
            if "DBCSRANGE" in seen:
                fail(line, "duplicate DBCSRANGE section.")

            if max_char_size != 2:
                fail(line, "DBCSRANGE is invalid for a single-byte code page.")

            range_count = section_count(line, fields, "DBCSRANGE")
            previous_end = -1

            for _ in range(range_count):
                if index >= len(lines):
                    fail(line, "file ends before all DBCS ranges are defined.")

                range_line, range_fields = lines[index]
                index += 1

                if len(range_fields) != 2:
                    fail(
                        range_line,
                        "DBCS lead-byte range requires exactly two fields.",
                    )

                start = _number(range_fields[0], line=range_line)
                end = _number(range_fields[1], line=range_line)

                if not 0 <= start <= end <= 0xFF:
                    fail(range_line, "invalid DBCS lead-byte range.")

                if start <= previous_end:
                    fail(range_line, "overlapping or unordered DBCS lead-byte range.")

                previous_end = end

                for lead in range(start, end + 1):
                    if index >= len(lines):
                        fail(
                            range_line,
                            f"missing DBCSTABLE for lead byte 0x{lead:02X}.",
                        )

                    table_line, table_fields = lines[index]
                    index += 1

                    if not table_fields or table_fields[0].upper() != "DBCSTABLE":
                        fail(
                            table_line,
                            f"expected DBCSTABLE for lead byte 0x{lead:02X}.",
                        )

                    row_count = section_count(
                        table_line,
                        table_fields,
                        "DBCSTABLE",
                    )

                    for row_line, row in take_rows(row_count, "DBCSTABLE"):
                        if len(row) != 2:
                            fail(
                                row_line,
                                "DBCSTABLE rows require exactly two fields.",
                            )

                        trail = _number(row[0], line=row_line)
                        utf16 = _number(row[1], line=row_line)

                        if not 0 <= trail <= 0xFF:
                            fail(
                                row_line,
                                "DBCSTABLE trail byte is outside 0x00..0xFF.",
                            )

                        add_decode(row_line, bytes([lead, trail]), utf16)

            seen.add("DBCSRANGE")

        elif keyword == "DBCSTABLE":
            fail(line, "DBCSTABLE must occur inside a DBCSRANGE section.")

        elif keyword == "WCTABLE":
            if "WCTABLE" in seen:
                fail(line, "duplicate WCTABLE section.")

            count = section_count(line, fields, "WCTABLE")

            for row_line, row in take_rows(count, "WCTABLE"):
                if len(row) != 2:
                    fail(row_line, "WCTABLE rows require exactly two fields.")

                utf16 = _number(row[0], line=row_line)
                encoded = _number(row[1], line=row_line)

                if max_char_size == 1 and encoded > 0xFF:
                    fail(row_line, "single-byte code page has a two-byte WCTABLE mapping.")

                add_encode(row_line, utf16, encoded)

            seen.add("WCTABLE")

        elif keyword == "ENDCODEPAGE":
            if len(fields) != 1:
                fail(line, "ENDCODEPAGE does not accept arguments.")

            ended = True

            if index != len(lines):
                # fail(line, "non-comment content appears after ENDCODEPAGE.")
                pass

            break

        else:
            fail(line, f"unsupported section {fields[0]!r}.")

    if not ended:
        raise BestFitFormatError("Missing ENDCODEPAGE.")

    if code_page is None:
        raise BestFitFormatError("Missing CODEPAGE.")

    if max_char_size is None:
        raise BestFitFormatError("Missing CPINFO.")

    if "MBTABLE" not in seen:
        raise BestFitFormatError("Missing MBTABLE.")

    if "WCTABLE" not in seen:
        raise BestFitFormatError("Missing WCTABLE.")



    return {
        "code_page":code_page,
        "decode_map":decode_map,
        "encode_map":encode_map
    }

def format_config(data, items_per_line=4):
    lines = ["config = {"]
    for k, v in data.items():
        if isinstance(v, dict):
            lines.append(f"    {k!r}: {{")
            items = list(v.items())
            for i in range(0, len(items), items_per_line):
                chunk = ", ".join(f"{dk!r}: {dv!r}" for dk, dv in items[i:i + items_per_line])
                lines.append(f"        {chunk},")
            lines.append("    },")
        else:
            lines.append(f"    {k!r}: {v!r},")
    lines.append("}\n")
    return "\n".join(lines)


def main():
    args = parse_arguments()
    set_logging(args.verbose, args.debug)
    main_RTFDE_dir = Path(__file__).resolve().parent.parent

    best_fit_docs = {'cp874': "bestfit874.txt",
                     'cp932': "bestfit932.txt",
                     'cp936': "bestfit936.txt",
                     'cp949': "bestfit949.txt",
                     'cp950': "bestfit950.txt",
                     'cp1250': "bestfit1250.txt",
                     'cp1251': "bestfit1251.txt",
                     'cp1252': "bestfit1252.txt",
                     'cp1253': "bestfit1253.txt",
                     'cp1254': "bestfit1254.txt",
                     'cp1255': "bestfit1255.txt",
                     'cp1256': "bestfit1256.txt",
                     'cp1257': "bestfit1257.txt",
                     'cp1258': "bestfit1258.txt",
                     'cp1361': "bestfit1361.txt"}
    for name, file in best_fit_docs.items():
        codec_script_path = main_RTFDE_dir.joinpath("RTFDE", "codecs", f"{name}.py")
        if codec_script_path.exists():
            if args.re_download is not True:
                log.info(f"Skipping {file}. Already downloaded.")
                continue
        log.info(f"Starting {file}")
        r = requests.get(f"https://www.unicode.org/Public/MAPPINGS/VENDORS/MICSFT/WindowsBestFit/{file}")
        with tempfile.NamedTemporaryFile(mode="w", encoding='utf-8', suffix=".txt", delete=True) as tmp:
            tmp.write(r.text)
            temp_path = tmp.name
            _dat = parse_bestfit(temp_path)
            codec_script_path = main_RTFDE_dir.joinpath("RTFDE", "codecs", f"{name}.py")
            with open(codec_script_path, "w", encoding="utf-8") as f:
                output = format_config(_dat, items_per_line=8)
                f.write(output)

# Command Line Functions below this point

def set_logging(verbose=False, debug=False):
    if debug == True:
        log.setLevel("DEBUG")
    elif verbose == True:
        log.setLevel("INFO")

def parse_arguments():
    parser = argparse.ArgumentParser("package name")
    parser.add_argument("--verbose", "-v",
                        help="Turn verbosity on",
                        action='store_true')
    parser.add_argument("--debug", "-d",
                        help="Turn debugging on",
                        action='store_true')
    parser.add_argument("--re_download", "-r",
                        help="Re-Download already created codecs.",
                        action='store_true')
    args = parser.parse_args()
    return args

if __name__ == '__main__':
    main()
