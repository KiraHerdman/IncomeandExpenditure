#!/usr/bin/env python3
"""Income & Expenditure Tracker desktop application using Tkinter and SQLite."""
""" (c) Kira Herdman, licenced under the GPL V3 """

import csv
import io
import math
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import tkinter as tk
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk

APP_VERSION = "1.1"
COPYRIGHT_YEAR = 2026

APP_SLUG = "income-expenditure-tracker"
icon_path = "/home/kira/packaging/icon.png"

# Maximum character length permitted for transaction descriptions.
MAX_DESC_LEN = 200

# Compact font used for error/warning/info dialog message text.
ERROR_DIALOG_FONT = ("TkDefaultFont", 9)

DEFAULT_CATEGORIES: list[str] = [
    "General",
    "Salary",
    "Freelance",
    "Housing",
    "Food & Groceries",
    "Utilities",
    "Transport",
    "Entertainment",
    "Healthcare",
]

# Supported display currencies and their symbols.
CURRENCIES: dict[str, str] = {
    "GBP": "£",
    "USD": "$",
    "AUD": "A$",
    "JPY": "¥",
}
DEFAULT_CURRENCY = "GBP"

# Country/currency-aligned date formats (strftime pattern, display label).
CURRENCY_DATE_FORMATS: dict[str, tuple[str, str]] = {
    "GBP": ("%d/%m/%Y", "dd/mm/yyyy"),
    "USD": ("%m/%d/%Y", "mm/dd/yyyy"),
    "AUD": ("%d/%m/%Y", "dd/mm/yyyy"),
    "JPY": ("%Y/%m/%d", "yyyy/mm/dd"),
}
DEFAULT_DATE_FMT = CURRENCY_DATE_FORMATS[DEFAULT_CURRENCY][0]

# Supported view modes (persisted in preferences).
VIEW_MODES: tuple[str, ...] = ("Monthly", "Yearly", "All")


def apply_compact_dialog_fonts(widget: tk.Misc) -> None:
    """Apply a smaller font to Tk dialog/message widgets for cleaner visual balance."""
    # Tk message dialogs use Message / Dialog child widgets on platforms where Tk renders them.
    for pattern in (
        "*Dialog*msg.font",
        "*Dialog*Message.font",
        "*Message.font",
    ):
        try:
            widget.option_add(pattern, ERROR_DIALOG_FONT)
        except tk.TclError:
            pass


def get_data_db_path(filename: str = "finance_tracker.db") -> str:
    """Return a user data path for SQLite storage on Linux, macOS, or Windows."""
    if sys.platform.startswith("linux"):
        xdg_data = os.environ.get("XDG_DATA_HOME") or os.path.expanduser(
            "~/.local/share"
        )
        data_dir = Path(xdg_data) / APP_SLUG
    elif sys.platform == "darwin":
        data_dir = Path.home() / "Library" / "Application Support" / APP_SLUG
    else:
        appdata = os.environ.get("APPDATA") or os.path.expanduser("~")
        data_dir = Path(appdata) / APP_SLUG

    data_dir.mkdir(parents=True, exist_ok=True)
    return str(data_dir / filename)


def format_file_size(num_bytes: int) -> str:
    """Format a byte count into a human-readable size string."""
    size = float(max(0, num_bytes))
    for unit in ("bytes", "KB", "MB", "GB", "TB"):
        if size < 1024.0 or unit == "TB":
            if unit == "bytes":
                return f"{int(size):,} {unit}"
            return f"{size:.2f} {unit} ({num_bytes:,} bytes)"
        size /= 1024.0
    return f"{num_bytes:,} bytes"


def _create_temp_print_file(suffix: str) -> str:
    """Create a temporary file path in the OS temp directory for print spooling."""
    fd, temp_path = tempfile.mkstemp(
        prefix="finance_print_",
        suffix=suffix,
    )
    os.close(fd)
    return temp_path


def normalize_view_mode(mode: str | None) -> str:
    """Normalize view mode strings (treating legacy 'All Time' as 'All')."""
    if not mode:
        return "Monthly"
    cleaned = mode.strip()
    if cleaned == "All Time":
        return "All"
    return cleaned if cleaned in VIEW_MODES else "Monthly"


def get_date_format_for_currency(currency: str) -> tuple[str, str]:
    """Return (strftime_pattern, human_label) matching the given currency."""
    code = currency if currency in CURRENCIES else DEFAULT_CURRENCY
    return CURRENCY_DATE_FORMATS.get(code, CURRENCY_DATE_FORMATS[DEFAULT_CURRENCY])


def format_currency(
    amount: float, currency: str = DEFAULT_CURRENCY, signed: bool = False
) -> str:
    """Format a numeric amount with the selected currency symbol."""
    code = currency if currency in CURRENCIES else DEFAULT_CURRENCY
    symbol = CURRENCIES[code]
    val = float(amount)
    if val < 0:
        return f"-{symbol}{abs(val):,.2f}"
    prefix = "+" if signed and val > 0 else ""
    return f"{prefix}{symbol}{val:,.2f}"


def _strip_currency_symbols(raw_text: str) -> str:
    """Strip whitespace, commas, and known currency prefixes from an amount string."""
    cleaned = raw_text.strip().replace(",", "")
    # Sort symbols longest-first so multi-character symbols like "A$" are matched before "$".
    for symbol in sorted(CURRENCIES.values(), key=len, reverse=True):
        cleaned = cleaned.replace(symbol, "")
    return cleaned.strip()


def parse_display_date(
    date_str: str, date_fmt: str | None = None
) -> datetime:
    """Parse a date string using date_fmt (or known currency formats as fallback)."""
    raw = date_str.strip()
    if date_fmt:
        return datetime.strptime(raw, date_fmt)

    for candidate_fmt, _label in CURRENCY_DATE_FORMATS.values():
        try:
            return datetime.strptime(raw, candidate_fmt)
        except ValueError:
            continue
    return datetime.strptime(raw, DEFAULT_DATE_FMT)


def reformat_date_string(
    date_str: str, source_fmt: str, target_fmt: str
) -> str:
    """Convert a formatted date string from source_fmt to target_fmt if valid."""
    raw = date_str.strip()
    if not raw or source_fmt == target_fmt:
        return raw
    try:
        dt = datetime.strptime(raw, source_fmt)
        return dt.strftime(target_fmt)
    except ValueError:
        return raw


def _escape_pdf_text(text: str) -> str:
    """Escape special PDF literal string characters and normalize to Latin-1."""
    normalized = text.encode("latin-1", errors="replace").decode("latin-1")
    return (
        normalized.replace("\\", "\\\\")
        .replace("(", "\\(")
        .replace(")", "\\)")
    )


def _hex_to_rgb_floats(hex_color: str) -> tuple[float, float, float]:
    """Convert a #RRGGBB hex string into (r, g, b) floats in [0.0, 1.0]."""
    cleaned = hex_color.lstrip("#")
    if len(cleaned) != 6:
        return (0.2, 0.4, 0.8)
    r = int(cleaned[0:2], 16) / 255.0
    g = int(cleaned[2:4], 16) / 255.0
    b = int(cleaned[4:6], 16) / 255.0
    return (r, g, b)


def _write_pdf_objects(objects: dict[int, bytes], out_handle) -> None:
    """Serialize PDF objects with a byte-accurate xref table to out_handle."""
    max_obj_id = max(objects.keys())
    pdf_chunks = [b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n"]
    offsets: dict[int, int] = {}
    current_offset = sum(len(c) for c in pdf_chunks)

    # Track exact byte offsets for each object so the cross-reference (xref) table is valid.
    for obj_id in range(1, max_obj_id + 1):
        offsets[obj_id] = current_offset
        header = f"{obj_id} 0 obj\n".encode("ascii")
        body = objects[obj_id]
        footer = b"\nendobj\n"
        pdf_chunks.extend([header, body, footer])
        current_offset += len(header) + len(body) + len(footer)

    xref_offset = current_offset
    xref_lines = [f"xref\n0 {max_obj_id + 1}\n".encode("ascii")]
    xref_lines.append(b"0000000000 65535 f \n")
    for obj_id in range(1, max_obj_id + 1):
        xref_lines.append(f"{offsets[obj_id]:010d} 00000 n \n".encode("ascii"))

    trailer = (
        f"trailer\n<< /Size {max_obj_id + 1} /Root 1 0 R >>\n"
        f"startxref\n{xref_offset}\n%%EOF\n"
    ).encode("ascii")

    out_handle.writelines(pdf_chunks)
    out_handle.writelines(xref_lines)
    out_handle.write(trailer)


def write_lines_to_pdf(file_path: str, lines: list[str]) -> None:
    """Write monospaced report lines to a clean multi-page PDF without external packages."""
    page_width = 612
    page_height = 792
    margin_left = 36
    margin_top = 752
    margin_bottom = 42
    font_size = 8.5
    line_height = 11.5

    lines_per_page = max(1, int((margin_top - margin_bottom) // line_height))
    pages: list[list[str]] = [
        lines[i : i + lines_per_page]
        for i in range(0, max(1, len(lines)), lines_per_page)
    ]

    objects: dict[int, bytes] = {
        1: b"<< /Type /Catalog /Pages 2 0 R >>",
        3: b"<< /Type /Font /Subtype /Type1 /BaseFont /Courier >>",
    }

    page_obj_ids: list[int] = []
    next_id = 4

    for page_idx, page_lines in enumerate(pages, start=1):
        page_id = next_id
        content_id = next_id + 1
        next_id += 2
        page_obj_ids.append(page_id)

        stream_cmds = [
            "BT",
            f"/F1 {font_size:.1f} Tf",
            f"{line_height:.1f} TL",
            f"{margin_left} {margin_top} Td",
        ]
        for idx, line in enumerate(page_lines):
            escaped = _escape_pdf_text(line)
            if idx == 0:
                stream_cmds.append(f"({escaped}) Tj")
            else:
                stream_cmds.append(f"T* ({escaped}) Tj")

        footer = _escape_pdf_text(f"Page {page_idx} of {len(pages)}")
        stream_cmds.append("ET")
        stream_cmds.append(f"BT /F1 8 Tf {margin_left} 24 Td ({footer}) Tj ET")

        stream_bytes = "\n".join(stream_cmds).encode("latin-1", errors="replace")
        objects[content_id] = (
            f"<< /Length {len(stream_bytes)} >>\nstream\n".encode("ascii")
            + stream_bytes
            + b"\nendstream"
        )
        objects[page_id] = (
            f"<< /Type /Page /Parent 2 0 R "
            f"/MediaBox [0 0 {page_width} {page_height}] "
            f"/Resources << /Font << /F1 3 0 R >> >> "
            f"/Contents {content_id} 0 R >>"
        ).encode("ascii")

    kids_ref = " ".join(f"{pid} 0 R" for pid in page_obj_ids)
    objects[2] = (
        f"<< /Type /Pages /Kids [{kids_ref}] /Count {len(page_obj_ids)} >>"
    ).encode("ascii")

    with open(file_path, "wb") as f:
        _write_pdf_objects(objects, f)


def write_chart_to_pdf(
    file_path: str,
    title: str,
    subtitle: str,
    chart_style: str,
    chart_data: list[tuple[str, float]],
    series_colors: list[str],
    format_fn,
) -> None:
    """Render a category chart (Bar, Pie, or Line) cleanly into a single-page PDF."""
    page_w = 612.0
    page_h = 792.0
    cmds: list[str] = []

    # PDF coordinate origin (0, 0) is bottom-left, so y_top helpers convert top-down coordinates.
    def draw_text(
        x: float,
        y_top: float,
        text: str,
        size: float = 9.0,
        bold: bool = False,
        rgb: tuple[float, float, float] = (0.13, 0.13, 0.13),
        align: str = "left",
    ) -> None:
        font_ref = "/F2" if bold else "/F1"
        escaped = _escape_pdf_text(text)
        approx_w = len(escaped) * size * 0.5
        if align == "right":
            x_pos = x - approx_w
        elif align == "center":
            x_pos = x - approx_w / 2.0
        else:
            x_pos = x
        y_pdf = page_h - y_top
        cmds.append(
            f"BT {font_ref} {size:.1f} Tf {rgb[0]:.3f} {rgb[1]:.3f} {rgb[2]:.3f} rg "
            f"{x_pos:.2f} {y_pdf:.2f} Td ({escaped}) Tj ET"
        )

    def draw_rect(
        x0: float,
        y0_top: float,
        x1: float,
        y1_top: float,
        fill_rgb: tuple[float, float, float] | None = None,
        stroke_rgb: tuple[float, float, float] | None = None,
        line_w: float = 0.8,
    ) -> None:
        left = min(x0, x1)
        right = max(x0, x1)
        top_pdf = page_h - min(y0_top, y1_top)
        bot_pdf = page_h - max(y0_top, y1_top)
        w = max(0.0, right - left)
        h = max(0.0, top_pdf - bot_pdf)
        if w <= 0 or h <= 0:
            return
        if fill_rgb is not None:
            cmds.append(f"{fill_rgb[0]:.3f} {fill_rgb[1]:.3f} {fill_rgb[2]:.3f} rg")
        if stroke_rgb is not None:
            cmds.append(
                f"{stroke_rgb[0]:.3f} {stroke_rgb[1]:.3f} {stroke_rgb[2]:.3f} RG "
                f"{line_w:.2f} w"
            )
        cmds.append(f"{left:.2f} {bot_pdf:.2f} {w:.2f} {h:.2f} re")
        if fill_rgb is not None and stroke_rgb is not None:
            cmds.append("B")
        elif fill_rgb is not None:
            cmds.append("f")
        elif stroke_rgb is not None:
            cmds.append("S")

    def draw_line(
        x0: float,
        y0_top: float,
        x1: float,
        y1_top: float,
        rgb: tuple[float, float, float] = (0.4, 0.4, 0.4),
        width: float = 1.0,
    ) -> None:
        cmds.append(
            f"{rgb[0]:.3f} {rgb[1]:.3f} {rgb[2]:.3f} RG {width:.2f} w "
            f"{x0:.2f} {page_h - y0_top:.2f} m {x1:.2f} {page_h - y1_top:.2f} l S"
        )

    def draw_circle(
        cx: float,
        cy_top: float,
        r: float,
        fill_rgb: tuple[float, float, float],
        stroke_rgb: tuple[float, float, float] = (1.0, 1.0, 1.0),
    ) -> None:
        cy_pdf = page_h - cy_top
        k = 0.5522847498 * r
        cmds.append(
            f"{fill_rgb[0]:.3f} {fill_rgb[1]:.3f} {fill_rgb[2]:.3f} rg "
            f"{stroke_rgb[0]:.3f} {stroke_rgb[1]:.3f} {stroke_rgb[2]:.3f} RG 1.00 w "
            f"{cx + r:.2f} {cy_pdf:.2f} m "
            f"{cx + r:.2f} {cy_pdf + k:.2f} {cx + k:.2f} {cy_pdf + r:.2f} {cx:.2f} {cy_pdf + r:.2f} c "
            f"{cx - k:.2f} {cy_pdf + r:.2f} {cx - r:.2f} {cy_pdf + k:.2f} {cx - r:.2f} {cy_pdf:.2f} c "
            f"{cx - r:.2f} {cy_pdf - k:.2f} {cx - k:.2f} {cy_pdf - r:.2f} {cx:.2f} {cy_pdf - r:.2f} c "
            f"{cx + k:.2f} {cy_pdf - r:.2f} {cx + r:.2f} {cy_pdf - k:.2f} {cx + r:.2f} {cy_pdf:.2f} c B"
        )

    def draw_pie_slice(
        cx: float,
        cy_top: float,
        radius: float,
        start_deg: float,
        extent_deg: float,
        fill_rgb: tuple[float, float, float],
    ) -> None:
        cy_pdf = page_h - cy_top
        steps = max(8, int(abs(extent_deg) / 4.0))
        cmds.append(
            f"{fill_rgb[0]:.3f} {fill_rgb[1]:.3f} {fill_rgb[2]:.3f} rg "
            f"1.00 1.00 1.00 RG 0.80 w {cx:.2f} {cy_pdf:.2f} m"
        )
        for i in range(steps + 1):
            ang = math.radians(start_deg + extent_deg * (i / steps))
            px = cx + radius * math.cos(ang)
            py = cy_pdf + radius * math.sin(ang)
            cmds.append(f"{px:.2f} {py:.2f} l")
        cmds.append("h B")

    draw_text(36, 38, title, size=13.0, bold=True)
    draw_text(36, 56, subtitle, size=8.5, rgb=(0.35, 0.35, 0.35))
    draw_line(36, 66, page_w - 36, 66, rgb=(0.75, 0.78, 0.82), width=1.0)

    box_left = 36.0
    box_top = 80.0
    box_right = page_w - 36.0
    box_bottom = 520.0
    draw_rect(
        box_left,
        box_top,
        box_right,
        box_bottom,
        fill_rgb=(1.0, 1.0, 1.0),
        stroke_rgb=(0.82, 0.85, 0.88),
        line_w=0.8,
    )

    total_sum = sum(val for _cat, val in chart_data)
    if not chart_data:
        draw_text(
            (box_left + box_right) / 2.0,
            (box_top + box_bottom) / 2.0,
            "No chart data available for current view/filter.",
            size=10.0,
            rgb=(0.45, 0.45, 0.45),
            align="center",
        )
    elif chart_style == "Pie":
        radius = min((box_right - box_left) * 0.28, (box_bottom - box_top) * 0.38)
        cx = box_left + 215.0
        cy = (box_top + box_bottom) / 2.0
        start_deg = 90.0
        leg_x = box_left + 380.0
        leg_y = box_top + 28.0

        for idx, (category, amount) in enumerate(chart_data):
            pct = (amount / total_sum * 100.0) if total_sum > 0 else 0.0
            extent = (amount / total_sum * 360.0) if total_sum > 0 else 0.0
            rgb = _hex_to_rgb_floats(series_colors[idx % len(series_colors)])
            if extent > 0:
                draw_pie_slice(cx, cy, radius, start_deg, extent, rgb)
                start_deg += extent
            if leg_y + 16 < box_bottom - 10:
                draw_rect(leg_x, leg_y, leg_x + 11, leg_y + 11, fill_rgb=rgb)
                short_cat = category if len(category) <= 18 else f"{category[:16]}..."
                draw_text(
                    leg_x + 17,
                    leg_y + 9,
                    f"{short_cat} ({pct:.1f}%)",
                    size=8.0,
                )
                leg_y += 18
    elif chart_style == "Line":
        x0 = box_left + 85.0
        x1 = box_right - 28.0
        y0 = box_top + 28.0
        y1 = box_bottom - 48.0
        draw_line(x0, y1, x1, y1, rgb=(0.6, 0.6, 0.6))
        draw_line(x0, y0, x0, y1, rgb=(0.6, 0.6, 0.6))

        max_val = max(val for _cat, val in chart_data) or 1.0
        draw_text(
            x0 - 6, y0 + 3, format_fn(max_val), size=7.5, rgb=(0.35, 0.35, 0.35), align="right"
        )
        draw_text(
            x0 - 6, y1 + 3, format_fn(0.0), size=7.5, rgb=(0.35, 0.35, 0.35), align="right"
        )

        count = len(chart_data)
        pts: list[tuple[float, float, tuple[float, float, float]]] = []
        for idx, (category, amount) in enumerate(chart_data):
            px = (x0 + x1) / 2.0 if count == 1 else x0 + (idx / (count - 1)) * (x1 - x0)
            py = y1 - (amount / max_val) * (y1 - y0)
            rgb = _hex_to_rgb_floats(series_colors[idx % len(series_colors)])
            pts.append((px, py, rgb))
            short_cat = category if len(category) <= 10 else f"{category[:8]}..."
            draw_text(px, y1 + 13, short_cat, size=7.5, align="center")

        line_rgb = _hex_to_rgb_floats(series_colors[0])
        for i in range(len(pts) - 1):
            draw_line(pts[i][0], pts[i][1], pts[i + 1][0], pts[i + 1][1], rgb=line_rgb, width=1.8)
        for px, py, _rgb in pts:
            draw_circle(px, py, 4.0, line_rgb)
    else:
        max_val = max(val for _cat, val in chart_data) or 1.0
        bar_left = box_left + 135.0
        bar_right = box_right - 135.0
        bar_area_w = max(40.0, bar_right - bar_left)
        top_pad = box_top + 22.0
        avail_h = max(24.0, (box_bottom - box_top) - 36.0)
        row_pitch = min(32.0, avail_h / max(1, len(chart_data)))
        bar_h = max(10.0, min(18.0, row_pitch * 0.62))

        for idx, (category, amount) in enumerate(chart_data):
            y_mid = top_pad + (idx + 0.5) * row_pitch
            y0_b = y_mid - bar_h / 2.0
            y1_b = y_mid + bar_h / 2.0
            short_cat = category if len(category) <= 18 else f"{category[:16]}..."
            draw_text(bar_left - 8, y_mid + 3.0, short_cat, size=8.0, align="right")
            draw_rect(bar_left, y0_b, bar_right, y1_b, fill_rgb=(0.94, 0.95, 0.97))

            bar_len = (amount / max_val) * bar_area_w if max_val > 0 else 0.0
            rgb = _hex_to_rgb_floats(series_colors[idx % len(series_colors)])
            if bar_len > 0:
                draw_rect(bar_left, y0_b, bar_left + bar_len, y1_b, fill_rgb=rgb)

            pct = (amount / total_sum * 100.0) if total_sum > 0 else 0.0
            draw_text(
                bar_right + 8,
                y_mid + 3.0,
                f"{format_fn(amount)} ({pct:.1f}%)",
                size=7.5,
                rgb=(0.25, 0.25, 0.25),
            )

    table_top = 542.0
    draw_text(36, table_top, "Category Breakdown Details", size=10.5, bold=True)
    y_row = table_top + 18.0
    draw_text(36, y_row, "Category", size=8.5, bold=True)
    draw_text(340, y_row, "Amount", size=8.5, bold=True, align="right")
    draw_text(420, y_row, "Share", size=8.5, bold=True, align="right")
    draw_line(36, y_row + 5, page_w - 36, y_row + 5, rgb=(0.6, 0.6, 0.6), width=0.8)
    y_row += 18.0

    for category, amount in chart_data[:10]:
        pct = (amount / total_sum * 100.0) if total_sum > 0 else 0.0
        draw_text(36, y_row, str(category)[:38], size=8.5)
        draw_text(340, y_row, format_fn(amount), size=8.5, align="right")
        draw_text(420, y_row, f"{pct:.1f}%", size=8.5, align="right")
        y_row += 14.0

    draw_text(36, page_h - 24, "Page 1 of 1", size=8.0, rgb=(0.4, 0.4, 0.4))

    stream_bytes = "\n".join(cmds).encode("latin-1", errors="replace")
    objects: dict[int, bytes] = {
        1: b"<< /Type /Catalog /Pages 2 0 R >>",
        2: b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        3: (
            b"<< /Type /Page /Parent 2 0 R "
            b"/MediaBox [0 0 612 792] "
            b"/Resources << /Font << /F1 4 0 R /F2 5 0 R >> >> "
            b"/Contents 6 0 R >>"
        ),
        4: b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        5: b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >>",
        6: (
            f"<< /Length {len(stream_bytes)} >>\nstream\n".encode("ascii")
            + stream_bytes
            + b"\nendstream"
        ),
    }

    with open(file_path, "wb") as f:
        _write_pdf_objects(objects, f)


def export_report_pdf(
    parent: tk.Misc, title: str, default_filename: str, lines: list[str]
) -> None:
    """Prompt for a destination path and export report lines to a PDF file."""
    file_path = filedialog.asksaveasfilename(
        parent=parent,
        title=f"Export {title} to PDF",
        defaultextension=".pdf",
        filetypes=[("PDF files", "*.pdf"), ("All files", "*.*")],
        initialfile=default_filename,
    )
    if not file_path:
        return

    try:
        write_lines_to_pdf(file_path, lines)
        messagebox.showinfo(
            "PDF Export Complete",
            f"Exported '{title}' to PDF:\n{file_path}",
            parent=parent,
        )
    except OSError as exc:
        messagebox.showerror(
            "PDF Export Error",
            f"Failed to write PDF file:\n{exc}",
            parent=parent,
        )


def send_file_to_printer(parent: tk.Misc, file_path: str, title: str) -> bool:
    """Send file_path to the OS default printer; return True on success."""
    try:
        if sys.platform.startswith("win"):
            os.startfile(file_path, "print")
            messagebox.showinfo(
                "Print Sent",
                f"Sent '{title}' to the default printer.",
                parent=parent,
            )
            return True
        if sys.platform == "darwin":
            subprocess.run(["lp", file_path], check=True)
            messagebox.showinfo(
                "Print Sent",
                f"Sent '{title}' to the default printer.",
                parent=parent,
            )
            return True

        # On Linux/Unix systems, try CUPS ('lp') first, then BSD ('lpr').
        for cmd in (["lp", file_path], ["lpr", file_path]):
            try:
                subprocess.run(cmd, check=True)
                messagebox.showinfo(
                    "Print Sent",
                    f"Sent '{title}' to the default printer.",
                    parent=parent,
                )
                return True
            except FileNotFoundError:
                continue
    except (OSError, subprocess.SubprocessError) as exc:
        messagebox.showwarning(
            "Printer Unavailable",
            f"Could not send directly to a printer ({exc}).",
            parent=parent,
        )
        return False

    messagebox.showwarning(
        "Printer Unavailable",
        "No supported print command ('lp' or 'lpr') was found on this system.",
        parent=parent,
    )
    return False


def print_text_report(parent: tk.Misc, title: str, content: str) -> None:
    """Send a formatted plain-text report to the OS print spooler, with a fallback save."""
    temp_path = _create_temp_print_file(".txt")
    try:
        with open(temp_path, mode="w", encoding="utf-8") as handle:
            handle.write(content)
    except OSError as exc:
        messagebox.showerror(
            "Print Error",
            f"Could not prepare report for printing:\n{exc}",
            parent=parent,
        )
        return

    try:
        if send_file_to_printer(parent, temp_path, title):
            return

        # Offer a file-save fallback when direct printing is unavailable.
        save_path = filedialog.asksaveasfilename(
            parent=parent,
            title=f"Save Printable Report — {title}",
            defaultextension=".txt",
            filetypes=[("Text files", "*.txt"), ("All files", "*.*")],
            initialfile="report.txt",
        )
        if save_path:
            try:
                with open(save_path, mode="w", encoding="utf-8") as out:
                    out.write(content)
                messagebox.showinfo(
                    "Report Saved",
                    f"Saved printable report to:\n{save_path}",
                    parent=parent,
                )
            except OSError as exc:
                messagebox.showerror(
                    "Save Error",
                    f"Failed to save report:\n{exc}",
                    parent=parent,
                )
    finally:
        try:
            os.remove(temp_path)
        except OSError:
            pass


class FinanceDatabase:
    """SQLite persistence layer managing transactions, categories, preferences, and reports."""

    def __init__(self, db_name: str = "finance_tracker.db"):
        self.db_name = db_name
        self.conn = sqlite3.connect(self.db_name)
        self.create_table()

    def create_table(self) -> None:
        """Create tables if needed and ensure default & existing categories are present."""
        with self.conn:
            self.conn.execute(
                """
                CREATE TABLE IF NOT EXISTS transactions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    date TEXT NOT NULL,
                    type TEXT NOT NULL CHECK(type IN ('Income', 'Expenditure')),
                    category TEXT NOT NULL,
                    amount REAL NOT NULL CHECK(amount >= 0),
                    description TEXT DEFAULT ''
                )
                """
            )
            self.conn.execute(
                """
                CREATE TABLE IF NOT EXISTS categories (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL UNIQUE COLLATE NOCASE
                )
                """
            )
            self.conn.execute(
                """
                CREATE TABLE IF NOT EXISTS preferences (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                )
                """
            )

        self._ensure_categories_populated()

    def _ensure_categories_populated(self) -> None:
        """Seed default categories and register any categories already used in transactions."""
        existing_rows = self.conn.execute("SELECT name FROM categories").fetchall()
        existing_lower = {str(r[0]).strip().lower() for r in existing_rows if r[0]}

        candidates: list[str] = list(DEFAULT_CATEGORIES)
        tx_cats = self.conn.execute(
            "SELECT DISTINCT category FROM transactions WHERE TRIM(category) != ''"
        ).fetchall()
        for (cat,) in tx_cats:
            candidates.append(str(cat).strip())

        to_insert: list[tuple[str]] = []
        for cat in candidates:
            cleaned = cat.strip()
            if not cleaned:
                continue
            key = cleaned.lower()
            if key not in existing_lower:
                existing_lower.add(key)
                to_insert.append((cleaned,))

        if to_insert:
            with self.conn:
                self.conn.executemany(
                    "INSERT OR IGNORE INTO categories (name) VALUES (?)",
                    to_insert,
                )

    def fetch_categories(self) -> list[str]:
        """Return all managed categories sorted case-insensitively."""
        self._ensure_categories_populated()
        cursor = self.conn.execute(
            "SELECT name FROM categories ORDER BY name COLLATE NOCASE ASC"
        )
        return [str(row[0]) for row in cursor.fetchall() if row and str(row[0]).strip()]

    def add_category(self, name: str) -> str:
        """Add a new category; raise ValueError if blank or already existing."""
        cleaned = " ".join(str(name or "").strip().split())
        if not cleaned:
            raise ValueError("Category name cannot be empty.")

        self._ensure_categories_populated()
        row = self.conn.execute(
            "SELECT name FROM categories WHERE LOWER(TRIM(name)) = LOWER(?)",
            (cleaned,),
        ).fetchone()
        if row is not None:
            raise ValueError(f"Category '{row[0]}' already exists.")

        with self.conn:
            self.conn.execute(
                "INSERT INTO categories (name) VALUES (?)",
                (cleaned,),
            )
        return cleaned

    def rename_category(self, old_name: str, new_name: str) -> str:
        """Rename a category and update matching transactions; raise ValueError on conflict."""
        old_clean = str(old_name or "").strip()
        new_clean = " ".join(str(new_name or "").strip().split())
        if not old_clean:
            raise ValueError("Please select a category to edit.")
        if not new_clean:
            raise ValueError("New category name cannot be empty.")

        self._ensure_categories_populated()
        current_row = self.conn.execute(
            "SELECT id, name FROM categories WHERE LOWER(TRIM(name)) = LOWER(?)",
            (old_clean,),
        ).fetchone()
        if current_row is None:
            raise ValueError(f"Category '{old_clean}' was not found.")

        cat_id, actual_old = int(current_row[0]), str(current_row[1])
        if actual_old == new_clean:
            return new_clean

        conflict_row = self.conn.execute(
            "SELECT id, name FROM categories WHERE LOWER(TRIM(name)) = LOWER(?) AND id != ?",
            (new_clean, cat_id),
        ).fetchone()
        if conflict_row is not None:
            raise ValueError(f"Category '{conflict_row[1]}' already exists.")

        # Keep existing transactions aligned with the renamed category.
        with self.conn:
            self.conn.execute(
                "UPDATE categories SET name = ? WHERE id = ?",
                (new_clean, cat_id),
            )
            self.conn.execute(
                "UPDATE transactions SET category = ? WHERE LOWER(TRIM(category)) = LOWER(?)",
                (new_clean, actual_old),
            )
        return new_clean

    def count_category_usage(self, category_name: str) -> int:
        """Return how many transactions currently use category_name."""
        cleaned = str(category_name or "").strip()
        if not cleaned:
            return 0
        cursor = self.conn.execute(
            "SELECT COUNT(*) FROM transactions WHERE LOWER(TRIM(category)) = LOWER(?)",
            (cleaned,),
        )
        row = cursor.fetchone()
        return int(row[0]) if row else 0

    def delete_category(self, category_name: str) -> int:
        """Delete category_name only if unused; raise ValueError with usage count if in use."""
        cleaned = str(category_name or "").strip()
        if not cleaned:
            raise ValueError("Please select a category to delete.")

        usage_count = self.count_category_usage(cleaned)
        if usage_count > 0:
            noun = "transaction" if usage_count == 1 else "transactions"
            raise ValueError(
                f"Cannot delete category '{cleaned}' because it is currently used by "
                f"{usage_count} {noun}.\n\nReassign or delete those transactions first."
            )

        with self.conn:
            self.conn.execute(
                "DELETE FROM categories WHERE LOWER(TRIM(name)) = LOWER(?)",
                (cleaned,),
            )
        return 0

    def get_preference(self, key: str, default: str = "") -> str:
        """Fetch a persisted preference value by key, returning default if absent."""
        cursor = self.conn.execute(
            "SELECT value FROM preferences WHERE key = ?",
            (key,),
        )
        row = cursor.fetchone()
        return str(row[0]) if row else default

    def set_preference(self, key: str, value: str) -> None:
        """Insert or update a persisted preference value."""
        with self.conn:
            self.conn.execute(
                """
                INSERT INTO preferences (key, value)
                VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                (key, str(value)),
            )

    def get_database_info(self) -> tuple[str, int]:
        """Return (absolute_path, total_size_in_bytes) for the active SQLite database."""
        self.conn.commit()
        abs_path = os.path.abspath(self.db_name)
        total_bytes = 0
        # Include WAL/journal sidecar files if present so reported size reflects disk usage.
        for candidate in (abs_path, f"{abs_path}-wal", f"{abs_path}-journal"):
            try:
                if os.path.exists(candidate):
                    total_bytes += os.path.getsize(candidate)
            except OSError:
                continue
        return abs_path, total_bytes

    def rewrite_dates_format(self, old_fmt: str, new_fmt: str) -> None:
        """Reformat stored transaction dates from old_fmt to new_fmt when currency changes."""
        if old_fmt == new_fmt:
            return
        cursor = self.conn.execute("SELECT id, date FROM transactions")
        updates: list[tuple[str, int]] = []
        for tx_id, date_str in cursor.fetchall():
            raw = str(date_str or "").strip()
            if not raw:
                continue
            try:
                dt = datetime.strptime(raw, old_fmt)
            except ValueError:
                try:
                    dt = parse_display_date(raw)
                except ValueError:
                    continue
            formatted = dt.strftime(new_fmt)
            if formatted != raw:
                updates.append((formatted, int(tx_id)))

        if updates:
            with self.conn:
                self.conn.executemany(
                    "UPDATE transactions SET date = ? WHERE id = ?",
                    updates,
                )

    def backup_to(self, dest_path: str) -> None:
        """Write a consistent snapshot of the current database to dest_path."""
        self.conn.commit()
        dest_conn = sqlite3.connect(dest_path)
        try:
            with dest_conn:
                self.conn.backup(dest_conn)
        finally:
            dest_conn.close()

    def restore_from(self, source_path: str) -> None:
        """Replace the active database file with a verified SQLite backup from source_path."""
        # Verify the candidate file is a valid SQLite DB with a transactions table before replacing.
        verify_conn = sqlite3.connect(source_path)
        try:
            cursor = verify_conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='transactions'"
            )
            if cursor.fetchone() is None:
                raise ValueError(
                    "Selected file does not contain a valid 'transactions' table."
                )
            verify_conn.execute("SELECT COUNT(*) FROM transactions").fetchone()
        finally:
            verify_conn.close()

        self.conn.close()
        try:
            shutil.copy2(source_path, self.db_name)
        finally:
            self.conn = sqlite3.connect(self.db_name)
            self.create_table()

    def add_transaction(
        self,
        date_str: str,
        tx_type: str,
        category: str,
        amount: float,
        description: str = "",
    ) -> None:
        """Insert a new transaction record with description truncated to MAX_DESC_LEN."""
        clean_cat = " ".join(str(category or "General").strip().split()) or "General"
        clean_desc = description[:MAX_DESC_LEN]
        with self.conn:
            self.conn.execute(
                """
                INSERT INTO categories (name)
                VALUES (?)
                ON CONFLICT(name) DO NOTHING
                """,
                (clean_cat,),
            )
            self.conn.execute(
                """
                INSERT INTO transactions (date, type, category, amount, description)
                VALUES (?, ?, ?, ?, ?)
                """,
                (date_str, tx_type, clean_cat, amount, clean_desc),
            )

    def update_transaction(
        self,
        tx_id: int,
        date_str: str,
        tx_type: str,
        category: str,
        amount: float,
        description: str = "",
    ) -> None:
        """Update all editable fields of an existing transaction by ID."""
        clean_cat = " ".join(str(category or "General").strip().split()) or "General"
        clean_desc = description[:MAX_DESC_LEN]
        with self.conn:
            self.conn.execute(
                """
                INSERT INTO categories (name)
                VALUES (?)
                ON CONFLICT(name) DO NOTHING
                """,
                (clean_cat,),
            )
            self.conn.execute(
                """
                UPDATE transactions
                SET date = ?, type = ?, category = ?, amount = ?, description = ?
                WHERE id = ?
                """,
                (date_str, tx_type, clean_cat, amount, clean_desc, tx_id),
            )

    def update_amount(self, tx_id: int, amount: float) -> None:
        """Update only the amount field of an existing transaction (used by inline edit)."""
        with self.conn:
            self.conn.execute(
                "UPDATE transactions SET amount = ? WHERE id = ?",
                (amount, tx_id),
            )

    def delete_transaction(self, tx_id: int) -> None:
        """Delete a single transaction by its primary key ID."""
        with self.conn:
            self.conn.execute("DELETE FROM transactions WHERE id = ?", (tx_id,))

    def clear_all(self) -> None:
        """Remove all rows from the transactions table."""
        with self.conn:
            self.conn.execute("DELETE FROM transactions")

    def get_total_record_count(self) -> int:
        """Return total number of rows currently stored in the database table."""
        cursor = self.conn.execute("SELECT COUNT(*) FROM transactions")
        row = cursor.fetchone()
        return int(row[0]) if row else 0

    def _matches_filters(
        self,
        row: tuple,
        view_mode: str = "Monthly",
        reference_dt: datetime | None = None,
        type_filter: str = "All",
        start_dt: datetime | None = None,
        end_dt: datetime | None = None,
        category_filter: str = "All",
        search_query: str = "",
        date_fmt: str | None = None,
    ) -> bool:
        """Evaluate whether a database row matches the active view mode and filter criteria."""
        _tx_id, date_str, tx_type, category, _amount, description = row
        try:
            row_dt = parse_display_date(str(date_str), date_fmt=date_fmt)
        except ValueError:
            return False

        mode = normalize_view_mode(view_mode)
        ref = reference_dt or datetime.now()
        if mode == "Monthly":
            if row_dt.year != ref.year or row_dt.month != ref.month:
                return False
        elif mode == "Yearly":
            if row_dt.year != ref.year:
                return False

        if type_filter in ("Income", "Expenditure") and tx_type != type_filter:
            return False

        if start_dt is not None and row_dt.date() < start_dt.date():
            return False

        if end_dt is not None and row_dt.date() > end_dt.date():
            return False

        if category_filter and category_filter != "All" and category != category_filter:
            return False

        cleaned_search = search_query.strip().lower()
        if cleaned_search:
            desc_text = str(description or "").lower()
            cat_text = str(category or "").lower()
            if cleaned_search not in desc_text and cleaned_search not in cat_text:
                return False

        return True

    def fetch_distinct_categories(self) -> list[str]:
        """Return sorted distinct non-empty categories from managed categories & transactions."""
        managed = self.fetch_categories()
        cursor = self.conn.execute(
            "SELECT DISTINCT category FROM transactions ORDER BY category COLLATE NOCASE ASC"
        )
        tx_cats = [str(row[0]) for row in cursor.fetchall() if row and str(row[0]).strip()]
        seen: set[str] = set()
        combined: list[str] = []
        for cat in managed + tx_cats:
            key = cat.strip().lower()
            if key and key not in seen:
                seen.add(key)
                combined.append(cat.strip())
        combined.sort(key=lambda c: c.lower())
        return combined

    def fetch_transactions(
        self,
        view_mode: str = "Monthly",
        reference_dt: datetime | None = None,
        type_filter: str = "All",
        start_dt: datetime | None = None,
        end_dt: datetime | None = None,
        category_filter: str = "All",
        search_query: str = "",
        date_fmt: str | None = None,
    ) -> list[tuple]:
        """Fetch filtered transactions ordered newest-first by date and then ID."""
        cursor = self.conn.execute(
            "SELECT id, date, type, category, amount, description FROM transactions"
        )
        rows = [
            r
            for r in cursor.fetchall()
            if self._matches_filters(
                r,
                view_mode=view_mode,
                reference_dt=reference_dt,
                type_filter=type_filter,
                start_dt=start_dt,
                end_dt=end_dt,
                category_filter=category_filter,
                search_query=search_query,
                date_fmt=date_fmt,
            )
        ]
        rows.sort(
            key=lambda r: (parse_display_date(str(r[1]), date_fmt=date_fmt), int(r[0])),
            reverse=True,
        )
        return rows

    def get_summary(
        self,
        view_mode: str = "Monthly",
        reference_dt: datetime | None = None,
        type_filter: str = "All",
        start_dt: datetime | None = None,
        end_dt: datetime | None = None,
        category_filter: str = "All",
        search_query: str = "",
        date_fmt: str | None = None,
    ) -> tuple[float, float, float]:
        """Compute (total_income, total_expenditure, net_balance) for active view/filters."""
        rows = self.fetch_transactions(
            view_mode=view_mode,
            reference_dt=reference_dt,
            type_filter=type_filter,
            start_dt=start_dt,
            end_dt=end_dt,
            category_filter=category_filter,
            search_query=search_query,
            date_fmt=date_fmt,
        )
        income = sum(float(r[4]) for r in rows if r[2] == "Income")
        expenditure = sum(float(r[4]) for r in rows if r[2] == "Expenditure")
        return float(income), float(expenditure), float(income - expenditure)

    def get_monthly_summary(
        self,
        view_mode: str = "All",
        reference_dt: datetime | None = None,
        type_filter: str = "All",
        start_dt: datetime | None = None,
        end_dt: datetime | None = None,
        category_filter: str = "All",
        search_query: str = "",
        date_fmt: str | None = None,
    ) -> list[tuple[str, float, float, float]]:
        """Aggregate rows into (mm/yyyy, income, expenditure, net_balance) sorted descending."""
        rows = self.fetch_transactions(
            view_mode=view_mode,
            reference_dt=reference_dt,
            type_filter=type_filter,
            start_dt=start_dt,
            end_dt=end_dt,
            category_filter=category_filter,
            search_query=search_query,
            date_fmt=date_fmt,
        )
        totals_by_month: dict[str, list[float]] = {}
        for _tx_id, date_str, tx_type, _cat, amount, _desc in rows:
            dt = parse_display_date(str(date_str), date_fmt=date_fmt)
            month_key = dt.strftime("%m/%Y")
            bucket = totals_by_month.setdefault(month_key, [0.0, 0.0])
            if tx_type == "Income":
                bucket[0] += float(amount)
            elif tx_type == "Expenditure":
                bucket[1] += float(amount)

        sorted_months = sorted(
            totals_by_month.keys(),
            key=lambda m: datetime.strptime(m, "%m/%Y"),
            reverse=True,
        )
        return [
            (m, vals[0], vals[1], vals[0] - vals[1])
            for m, vals in ((m, totals_by_month[m]) for m in sorted_months)
        ]

    def get_category_breakdown(
        self,
        tx_type: str = "Expenditure",
        view_mode: str = "Monthly",
        reference_dt: datetime | None = None,
        start_dt: datetime | None = None,
        end_dt: datetime | None = None,
        category_filter: str = "All",
        search_query: str = "",
        date_fmt: str | None = None,
    ) -> list[tuple[str, float]]:
        """Sum amounts per category for the chosen transaction type, ordered highest first."""
        effective_type = tx_type if tx_type in ("Income", "Expenditure") else "Expenditure"
        rows = self.fetch_transactions(
            view_mode=view_mode,
            reference_dt=reference_dt,
            type_filter=effective_type,
            start_dt=start_dt,
            end_dt=end_dt,
            category_filter=category_filter,
            search_query=search_query,
            date_fmt=date_fmt,
        )
        totals: dict[str, float] = {}
        for _tx_id, _date_str, _t, category, amount, _desc in rows:
            cat_name = str(category or "General")
            totals[cat_name] = totals.get(cat_name, 0.0) + float(amount)

        return sorted(
            ((cat, tot) for cat, tot in totals.items()),
            key=lambda item: (-item[1], item[0].lower()),
        )

    def close(self) -> None:
        """Close the SQLite connection."""
        self.conn.close()


class _BaseModalDialog(tk.Toplevel):
    """Shared helper for clean modal dialogs with consistent Esc/Return behavior."""

    def __init__(self, parent: tk.Misc, title: str):
        super().__init__(parent)
        self.title(title)
        self.resizable(False, False)
        self.transient(parent)
        apply_compact_dialog_fonts(self)
        self.bind("<Escape>", lambda _e: self._on_cancel())

        # Grabbing focus before the window is visible can raise TclError on some window managers.
        try:
            if parent.winfo_viewable():
                self.wait_visibility()
            if self.winfo_exists() and self.winfo_viewable():
                self.grab_set()
        except tk.TclError:
            pass

    def _on_cancel(self) -> None:
        """Close the dialog cleanly."""
        self.destroy()


class CategorySelectDialog(_BaseModalDialog):
    """Modal dialog displaying existing categories in a selectable list."""

    def __init__(
        self,
        parent: "FinanceApp",
        title: str,
        prompt: str,
        action_label: str,
        categories: list[str],
        initial_category: str | None = None,
    ):
        super().__init__(parent, title)
        self.app = parent
        self.selected_category: str | None = None
        self.usage_var = tk.StringVar(value="")

        outer = ttk.Frame(self, padding=16)
        outer.pack(fill=tk.BOTH, expand=True)

        ttk.Label(
            outer,
            text=prompt,
            font=("TkDefaultFont", 10, "bold"),
        ).pack(anchor=tk.W, pady=(0, 8))

        list_frame = ttk.Frame(outer)
        list_frame.pack(fill=tk.BOTH, expand=True)

        self.listbox = tk.Listbox(
            list_frame,
            height=11,
            width=34,
            exportselection=False,
        )
        scrollbar = ttk.Scrollbar(
            list_frame, orient=tk.VERTICAL, command=self.listbox.yview
        )
        self.listbox.configure(yscrollcommand=scrollbar.set)
        self.listbox.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)

        self.listbox.bind("<<ListboxSelect>>", self._on_select)
        self.listbox.bind("<Double-Button-1>", lambda _e: self._on_confirm())

        ttk.Label(
            outer,
            textvariable=self.usage_var,
            foreground="#666666",
            font=("TkDefaultFont", 8),
        ).pack(anchor=tk.W, pady=(6, 10))

        ttk.Separator(outer, orient=tk.HORIZONTAL).pack(fill=tk.X, pady=(0, 10))

        btn_frame = ttk.Frame(outer)
        btn_frame.pack(fill=tk.X)
        ttk.Button(btn_frame, text="Cancel", command=self._on_cancel).pack(
            side=tk.RIGHT, padx=(8, 0)
        )
        ttk.Button(btn_frame, text=action_label, command=self._on_confirm).pack(
            side=tk.RIGHT
        )

        target_idx = 0
        for idx, cat in enumerate(categories):
            self.listbox.insert(tk.END, cat)
            if initial_category and cat.lower() == initial_category.strip().lower():
                target_idx = idx

        if categories:
            self.listbox.selection_set(target_idx)
            self.listbox.see(target_idx)
            self._on_select()

        self.bind("<Return>", lambda _e: self._on_confirm())
        self.listbox.focus_set()
        self.wait_window(self)

    def _current_item(self) -> str | None:
        """Return the currently highlighted category string, if any."""
        sel = self.listbox.curselection()
        if not sel:
            return None
        return str(self.listbox.get(sel[0]))

    def _on_select(self, _event=None) -> None:
        """Update usage count label for the highlighted category."""
        cat = self._current_item()
        if not cat:
            self.usage_var.set("")
            return
        count = self.app.db.count_category_usage(cat)
        noun = "transaction" if count == 1 else "transactions"
        self.usage_var.set(f"Used in {count} {noun}")

    def _on_confirm(self) -> None:
        """Store selected category and close dialog."""
        cat = self._current_item()
        if not cat:
            messagebox.showwarning(
                "No Selection", "Please select a category from the list.", parent=self
            )
            return
        self.selected_category = cat
        self.destroy()


class CategoryManagerDialog(_BaseModalDialog):
    """Modal dialog to add, edit/rename, and safely delete categories."""

    def __init__(self, parent: "FinanceApp", initial_category: str | None = None):
        super().__init__(parent, "Manage Categories")
        self.app = parent
        self.name_var = tk.StringVar()
        self.usage_var = tk.StringVar(value="")

        outer = ttk.Frame(self, padding=16)
        outer.pack(fill=tk.BOTH, expand=True)

        ttk.Label(
            outer,
            text="Category Manager",
            font=("TkDefaultFont", 11, "bold"),
        ).pack(anchor=tk.W)
        ttk.Label(
            outer,
            text="Add new categories, rename existing ones, or delete unused categories.",
            foreground="#555555",
        ).pack(anchor=tk.W, pady=(2, 10))

        body = ttk.Frame(outer)
        body.pack(fill=tk.BOTH, expand=True)

        list_frame = ttk.Frame(body)
        list_frame.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(0, 12))

        self.listbox = tk.Listbox(
            list_frame,
            height=12,
            width=28,
            exportselection=False,
        )
        scrollbar = ttk.Scrollbar(
            list_frame, orient=tk.VERTICAL, command=self.listbox.yview
        )
        self.listbox.configure(yscrollcommand=scrollbar.set)
        self.listbox.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        self.listbox.bind("<<ListboxSelect>>", self._on_select)

        side_frame = ttk.Frame(body)
        side_frame.pack(side=tk.RIGHT, fill=tk.Y)

        ttk.Label(side_frame, text="Category Name:").pack(anchor=tk.W, pady=(0, 4))
        name_entry = ttk.Entry(side_frame, textvariable=self.name_var, width=26)
        name_entry.pack(anchor=tk.W, pady=(0, 6))

        ttk.Label(
            side_frame,
            textvariable=self.usage_var,
            foreground="#666666",
            font=("TkDefaultFont", 8),
        ).pack(anchor=tk.W, pady=(0, 12))

        ttk.Button(
            side_frame, text="Add New", command=self._on_add
        ).pack(fill=tk.X, pady=(0, 6))
        ttk.Button(
            side_frame, text="Save Rename", command=self._on_edit
        ).pack(fill=tk.X, pady=(0, 6))
        ttk.Button(
            side_frame, text="Delete Selected", command=self._on_delete
        ).pack(fill=tk.X)

        ttk.Separator(outer, orient=tk.HORIZONTAL).pack(fill=tk.X, pady=(12, 10))

        footer = ttk.Frame(outer)
        footer.pack(fill=tk.X)
        ttk.Button(footer, text="Close", command=self._on_cancel).pack(side=tk.RIGHT)

        self._reload_list(select_name=initial_category)
        name_entry.focus_set()
        self.wait_window(self)

    def _selected_category(self) -> str | None:
        """Return currently highlighted category name in the listbox, if any."""
        sel = self.listbox.curselection()
        if not sel:
            return None
        return str(self.listbox.get(sel[0]))

    def _reload_list(self, select_name: str | None = None) -> None:
        """Refresh category list and select select_name if present."""
        categories = self.app.db.fetch_categories()
        self.listbox.delete(0, tk.END)
        target_idx = 0
        for idx, cat in enumerate(categories):
            self.listbox.insert(tk.END, cat)
            if select_name and cat.lower() == select_name.strip().lower():
                target_idx = idx

        if categories:
            self.listbox.selection_clear(0, tk.END)
            self.listbox.selection_set(target_idx)
            self.listbox.see(target_idx)
            self._on_select()
        else:
            self.name_var.set("")
            self.usage_var.set("No categories defined.")

    def _on_select(self, _event=None) -> None:
        """Populate entry and usage info when a category row is selected."""
        cat = self._selected_category()
        if not cat:
            self.usage_var.set("")
            return
        self.name_var.set(cat)
        count = self.app.db.count_category_usage(cat)
        noun = "transaction" if count == 1 else "transactions"
        self.usage_var.set(f"Used in {count} {noun}")

    def _on_add(self) -> None:
        """Add a new category from the input field."""
        new_name = self.name_var.get().strip()
        try:
            saved = self.app.db.add_category(new_name)
        except ValueError as exc:
            messagebox.showwarning("Cannot Add Category", str(exc), parent=self)
            return

        self.app.refresh_data()
        self._reload_list(select_name=saved)

    def _on_edit(self) -> None:
        """Rename the selected category to the text in the input field."""
        selected = self._selected_category()
        if not selected:
            messagebox.showwarning(
                "No Selection", "Please select a category to edit.", parent=self
            )
            return

        new_name = self.name_var.get().strip()
        try:
            updated = self.app.db.rename_category(selected, new_name)
        except ValueError as exc:
            messagebox.showwarning("Cannot Edit Category", str(exc), parent=self)
            return

        if self.app.category_filter_var.get().lower() == selected.lower():
            self.app.category_filter_var.set(updated)

        self.app.refresh_data()
        self._reload_list(select_name=updated)

    def _on_delete(self) -> None:
        """Delete the selected category only if no transactions reference it."""
        selected = self._selected_category()
        if not selected:
            messagebox.showwarning(
                "No Selection", "Please select a category to delete.", parent=self
            )
            return

        usage = self.app.db.count_category_usage(selected)
        if usage > 0:
            noun = "transaction" if usage == 1 else "transactions"
            messagebox.showerror(
                "Category In Use",
                f"Cannot delete category '{selected}' because it is used by "
                f"{usage} {noun}.\n\nReassign or delete those transactions before deleting this category.",
                parent=self,
            )
            return

        if not messagebox.askyesno(
            "Confirm Delete Category",
            f"Delete unused category '{selected}'?",
            parent=self,
        ):
            return

        try:
            self.app.db.delete_category(selected)
        except ValueError as exc:
            messagebox.showerror("Cannot Delete Category", str(exc), parent=self)
            return

        if self.app.category_filter_var.get().lower() == selected.lower():
            self.app.category_filter_var.set("All")

        self.app.refresh_data()
        self._reload_list()


class PreferencesDialog(_BaseModalDialog):
    """Modal dialog for currency, permanent default view mode, and database backup/restore."""

    CURRENCY_DESCRIPTIONS: dict[str, str] = {
        "GBP": "British Pound (£)",
        "USD": "US Dollar ($)",
        "AUD": "Australian Dollar (A$)",
        "JPY": "Japanese Yen (¥)",
    }

    def __init__(self, parent: "FinanceApp"):
        super().__init__(parent, "Preferences")
        self.app = parent

        initial_curr = (
            self.app.currency_var.get()
            if self.app.currency_var.get() in CURRENCIES
            else DEFAULT_CURRENCY
        )
        self.currency_var = tk.StringVar(value=initial_curr)
        self.view_var = tk.StringVar(
            value=normalize_view_mode(self.app.default_view_mode)
        )
        self.currency_note_var = tk.StringVar()
        self.currency_var.trace_add("write", self._update_currency_note)
        self._update_currency_note()

        outer = ttk.Frame(self, padding=16)
        outer.pack(fill=tk.BOTH, expand=True)

        ttk.Label(
            outer,
            text="Application Preferences",
            font=("TkDefaultFont", 11, "bold"),
        ).pack(anchor=tk.W)
        ttk.Label(
            outer,
            text="Configure display currency, permanent startup default view, and database backups.",
            foreground="#555555",
        ).pack(anchor=tk.W, pady=(2, 12))

        display_box = ttk.LabelFrame(outer, text="Display & View", padding=12)
        display_box.pack(fill=tk.X, pady=(0, 12))
        display_box.columnconfigure(1, weight=1)

        ttk.Label(display_box, text="Currency:").grid(
            row=0, column=0, sticky=tk.W, pady=(0, 2)
        )
        currency_values = [f"{code} ({sym})" for code, sym in CURRENCIES.items()]
        self._currency_display_var = tk.StringVar(
            value=f"{initial_curr} ({CURRENCIES[initial_curr]})"
        )
        currency_combo = ttk.Combobox(
            display_box,
            textvariable=self._currency_display_var,
            values=currency_values,
            state="readonly",
            width=24,
        )
        currency_combo.grid(row=0, column=1, sticky=tk.W, padx=(10, 0), pady=(0, 2))
        currency_combo.bind("<<ComboboxSelected>>", self._on_currency_combo_changed)

        ttk.Label(
            display_box,
            textvariable=self.currency_note_var,
            foreground="#666666",
            font=("TkDefaultFont", 8),
        ).grid(row=1, column=1, sticky=tk.W, padx=(10, 0), pady=(0, 10))

        ttk.Label(display_box, text="Default View:").grid(
            row=2, column=0, sticky=tk.W
        )
        view_frame = ttk.Frame(display_box)
        view_frame.grid(row=2, column=1, sticky=tk.W, padx=(10, 0))
        for idx, mode in enumerate(VIEW_MODES):
            ttk.Radiobutton(
                view_frame,
                text=mode,
                variable=self.view_var,
                value=mode,
            ).pack(side=tk.LEFT, padx=(0, 14 if idx < len(VIEW_MODES) - 1 else 0))

        ttk.Label(
            display_box,
            text="Persists across restarts (changes under View menu apply only to the current session).",
            foreground="#666666",
            font=("TkDefaultFont", 8),
        ).grid(row=3, column=1, sticky=tk.W, padx=(10, 0), pady=(4, 0))

        db_box = ttk.LabelFrame(outer, text="Database Backup & Restore", padding=12)
        db_box.pack(fill=tk.X, pady=(0, 12))

        ttk.Label(
            db_box,
            text="Save a snapshot of your database or restore from a previous backup.",
            foreground="#555555",
            font=("TkDefaultFont", 8),
        ).pack(anchor=tk.W, pady=(0, 8))

        db_btn_row = ttk.Frame(db_box)
        db_btn_row.pack(anchor=tk.W)
        ttk.Button(
            db_btn_row,
            text="Backup Database...",
            command=self.app.backup_database,
        ).pack(side=tk.LEFT, padx=(0, 8))
        ttk.Button(
            db_btn_row,
            text="Restore Database...",
            command=self._on_restore_clicked,
        ).pack(side=tk.LEFT)

        ttk.Separator(outer, orient=tk.HORIZONTAL).pack(fill=tk.X, pady=(0, 10))

        btn_frame = ttk.Frame(outer)
        btn_frame.pack(fill=tk.X)
        ttk.Button(btn_frame, text="Cancel", command=self._on_cancel).pack(
            side=tk.RIGHT, padx=(8, 0)
        )
        ttk.Button(btn_frame, text="Save", command=self._on_save).pack(side=tk.RIGHT)

        self.bind("<Return>", lambda _e: self._on_save())
        currency_combo.focus_set()
        self.wait_window(self)

    def _on_currency_combo_changed(self, _event=None) -> None:
        """Extract selected currency code from combobox label."""
        raw = self._currency_display_var.get().strip()
        code = raw.split(" ")[0] if raw else DEFAULT_CURRENCY
        self.currency_var.set(code if code in CURRENCIES else DEFAULT_CURRENCY)

    def _update_currency_note(self, *_args) -> None:
        """Update helper description for the selected currency."""
        code = self.currency_var.get()
        self.currency_note_var.set(self.CURRENCY_DESCRIPTIONS.get(code, code))

    def _on_restore_clicked(self) -> None:
        """Restore database and sync dialog controls with restored preferences."""
        self.app.restore_database()
        restored_curr = (
            self.app.currency_var.get()
            if self.app.currency_var.get() in CURRENCIES
            else DEFAULT_CURRENCY
        )
        self.currency_var.set(restored_curr)
        self._currency_display_var.set(f"{restored_curr} ({CURRENCIES[restored_curr]})")
        self.view_var.set(normalize_view_mode(self.app.default_view_mode))

    def _on_save(self) -> None:
        """Persist currency and permanent default view preferences and apply them."""
        selected_currency = (
            self.currency_var.get()
            if self.currency_var.get() in CURRENCIES
            else DEFAULT_CURRENCY
        )
        selected_view = normalize_view_mode(self.view_var.get())
        self.app.apply_preferences(
            currency=selected_currency,
            view_mode=selected_view,
        )
        self.destroy()


class TransactionDialog(_BaseModalDialog):
    """Modal dialog for adding or editing a transaction with a 200-char description limit."""

    def __init__(
        self,
        parent: tk.Tk,
        title: str,
        categories: list[str],
        initial_data: tuple[str, str, str, float, str] | None = None,
        currency: str = DEFAULT_CURRENCY,
        date_fmt: str = DEFAULT_DATE_FMT,
        date_fmt_label: str = "dd/mm/yyyy",
    ):
        super().__init__(parent, title)
        self.currency = currency if currency in CURRENCIES else DEFAULT_CURRENCY
        self.date_fmt = date_fmt
        self.date_fmt_label = date_fmt_label
        self.result: tuple[str, str, str, float, str] | None = None

        if initial_data is None:
            date_val = datetime.now().strftime(self.date_fmt)
            type_val = "Expenditure"
            cat_val = categories[0] if categories else "General"
            amt_val = ""
            desc_val = ""
        else:
            date_val, type_val, cat_val, amount_num, desc_val = initial_data
            amt_val = f"{float(amount_num):.2f}"
            desc_val = str(desc_val or "")[:MAX_DESC_LEN]

        self.date_var = tk.StringVar(value=str(date_val))
        self.type_var = tk.StringVar(value=str(type_val))
        self.category_var = tk.StringVar(value=str(cat_val))
        self.amount_var = tk.StringVar(value=amt_val)
        self.desc_var = tk.StringVar(value=desc_val)
        self.desc_count_var = tk.StringVar()
        self.desc_var.trace_add("write", self._update_desc_count)
        self._update_desc_count()

        frame = ttk.Frame(self, padding=16)
        frame.pack(fill=tk.BOTH, expand=True)

        ttk.Label(frame, text=f"Date ({self.date_fmt_label}):").grid(
            row=0, column=0, sticky=tk.W, pady=(0, 8)
        )
        date_entry = ttk.Entry(frame, textvariable=self.date_var, width=26)
        date_entry.grid(row=0, column=1, sticky=tk.W, padx=(10, 0), pady=(0, 8))

        ttk.Label(frame, text="Type:").grid(row=1, column=0, sticky=tk.W, pady=(0, 8))
        ttk.Combobox(
            frame,
            textvariable=self.type_var,
            values=["Income", "Expenditure"],
            state="readonly",
            width=24,
        ).grid(row=1, column=1, sticky=tk.W, padx=(10, 0), pady=(0, 8))

        ttk.Label(frame, text="Category:").grid(row=2, column=0, sticky=tk.W, pady=(0, 8))
        cat_values = list(dict.fromkeys([str(cat_val)] + categories))
        ttk.Combobox(
            frame,
            textvariable=self.category_var,
            values=cat_values,
            width=24,
        ).grid(row=2, column=1, sticky=tk.W, padx=(10, 0), pady=(0, 8))

        symbol = CURRENCIES[self.currency]
        ttk.Label(frame, text=f"Amount ({self.currency} {symbol}):").grid(
            row=3, column=0, sticky=tk.W, pady=(0, 8)
        )
        amount_entry = ttk.Entry(frame, textvariable=self.amount_var, width=26)
        amount_entry.grid(row=3, column=1, sticky=tk.W, padx=(10, 0), pady=(0, 8))

        ttk.Label(frame, text=f"Description (max {MAX_DESC_LEN}):").grid(
            row=4, column=0, sticky=tk.NW, pady=(0, 4)
        )
        desc_box = ttk.Frame(frame)
        desc_box.grid(row=4, column=1, sticky=tk.W, padx=(10, 0), pady=(0, 4))

        vcmd = (self.register(self._validate_desc_length), "%P")
        ttk.Entry(
            desc_box,
            textvariable=self.desc_var,
            width=52,
            validate="key",
            validatecommand=vcmd,
        ).pack(side=tk.TOP, anchor=tk.W)
        ttk.Label(
            desc_box,
            textvariable=self.desc_count_var,
            foreground="#666666",
            font=("TkDefaultFont", 8),
        ).pack(side=tk.TOP, anchor=tk.E, pady=(2, 0))

        ttk.Separator(frame, orient=tk.HORIZONTAL).grid(
            row=5, column=0, columnspan=2, sticky=tk.EW, pady=(8, 10)
        )

        btn_frame = ttk.Frame(frame)
        btn_frame.grid(row=6, column=0, columnspan=2, sticky=tk.E)
        ttk.Button(btn_frame, text="Cancel", command=self._on_cancel).pack(
            side=tk.RIGHT, padx=(8, 0)
        )
        ttk.Button(btn_frame, text="Save", command=self._on_save).pack(side=tk.RIGHT)

        self.bind("<Return>", lambda _e: self._on_save())
        (amount_entry if initial_data is not None else date_entry).focus_set()
        self.wait_window(self)

    def _validate_desc_length(self, proposed: str) -> bool:
        """Allow input only while length stays within MAX_DESC_LEN."""
        return len(proposed) <= MAX_DESC_LEN

    def _update_desc_count(self, *_args) -> None:
        """Refresh the live character counter label."""
        current_len = len(self.desc_var.get())
        self.desc_count_var.set(f"{current_len}/{MAX_DESC_LEN} characters")

    def _on_save(self) -> None:
        """Validate form inputs and store normalized tuple on self.result."""
        date_str = self.date_var.get().strip()
        tx_type = self.type_var.get().strip()
        category = " ".join(self.category_var.get().strip().split()) or "General"
        amount_raw = _strip_currency_symbols(self.amount_var.get())
        description = self.desc_var.get().strip()[:MAX_DESC_LEN]

        try:
            parse_display_date(date_str, date_fmt=self.date_fmt)
        except ValueError:
            messagebox.showerror(
                "Invalid Date",
                f"Please enter a valid date in {self.date_fmt_label} format.",
                parent=self,
            )
            return

        if tx_type not in ("Income", "Expenditure"):
            messagebox.showerror(
                "Invalid Type",
                "Type must be 'Income' or 'Expenditure'.",
                parent=self,
            )
            return

        try:
            amount = float(amount_raw)
            if amount < 0:
                raise ValueError("Negative amount")
        except ValueError:
            messagebox.showerror(
                "Invalid Amount",
                "Please enter a non-negative number for amount.",
                parent=self,
            )
            return

        self.result = (date_str, tx_type, category, amount, description)
        self.destroy()


class FilterDialog(_BaseModalDialog):
    """Modal filter dialog for type, category, currency-aligned date range, and text search."""

    def __init__(
        self,
        parent: tk.Tk,
        categories: list[str],
        current_type: str,
        current_category: str,
        current_start: str,
        current_end: str,
        current_search: str,
        on_apply,
        on_reset,
        date_fmt_label: str = "dd/mm/yyyy",
    ):
        super().__init__(parent, "Filter Transactions")
        self._on_apply = on_apply
        self._on_reset = on_reset

        self.type_var = tk.StringVar(value=current_type)
        self.category_var = tk.StringVar(value=current_category)
        self.start_var = tk.StringVar(value=current_start)
        self.end_var = tk.StringVar(value=current_end)
        self.search_var = tk.StringVar(value=current_search)

        frame = ttk.Frame(self, padding=16)
        frame.pack(fill=tk.BOTH, expand=True)

        ttk.Label(frame, text="Type:").grid(row=0, column=0, sticky=tk.W, pady=(0, 8))
        ttk.Combobox(
            frame,
            textvariable=self.type_var,
            values=["All", "Income", "Expenditure"],
            state="readonly",
            width=22,
        ).grid(row=0, column=1, sticky=tk.W, padx=(10, 0), pady=(0, 8))

        ttk.Label(frame, text="Category:").grid(
            row=1, column=0, sticky=tk.W, pady=(0, 8)
        )
        cat_values = list(dict.fromkeys(["All"] + categories))
        ttk.Combobox(
            frame,
            textvariable=self.category_var,
            values=cat_values,
            state="readonly",
            width=22,
        ).grid(row=1, column=1, sticky=tk.W, padx=(10, 0), pady=(0, 8))

        ttk.Label(frame, text=f"Start Date ({date_fmt_label}):").grid(
            row=2, column=0, sticky=tk.W, pady=(0, 8)
        )
        ttk.Entry(frame, textvariable=self.start_var, width=24).grid(
            row=2, column=1, sticky=tk.W, padx=(10, 0), pady=(0, 8)
        )

        ttk.Label(frame, text=f"End Date ({date_fmt_label}):").grid(
            row=3, column=0, sticky=tk.W, pady=(0, 8)
        )
        ttk.Entry(frame, textvariable=self.end_var, width=24).grid(
            row=3, column=1, sticky=tk.W, padx=(10, 0), pady=(0, 8)
        )

        ttk.Label(frame, text="Search (Desc / Category):").grid(
            row=4, column=0, sticky=tk.W, pady=(0, 4)
        )
        search_entry = ttk.Entry(frame, textvariable=self.search_var, width=24)
        search_entry.grid(row=4, column=1, sticky=tk.W, padx=(10, 0), pady=(0, 4))

        ttk.Separator(frame, orient=tk.HORIZONTAL).grid(
            row=5, column=0, columnspan=2, sticky=tk.EW, pady=(8, 10)
        )

        btn_frame = ttk.Frame(frame)
        btn_frame.grid(row=6, column=0, columnspan=2, sticky=tk.E)
        ttk.Button(btn_frame, text="Close", command=self._on_cancel).pack(
            side=tk.RIGHT, padx=(8, 0)
        )
        ttk.Button(btn_frame, text="Reset", command=self._handle_reset).pack(
            side=tk.RIGHT, padx=(8, 0)
        )
        ttk.Button(btn_frame, text="Apply", command=self._handle_apply).pack(
            side=tk.RIGHT
        )

        self.bind("<Return>", lambda _e: self._handle_apply())
        search_entry.focus_set()
        self.wait_window(self)

    def _handle_apply(self) -> None:
        """Pass current filter values to parent callback and close if valid."""
        if self._on_apply(
            self.type_var.get(),
            self.category_var.get(),
            self.start_var.get().strip(),
            self.end_var.get().strip(),
            self.search_var.get().strip(),
        ):
            self.destroy()

    def _handle_reset(self) -> None:
        """Reset all filter controls in the dialog and notify parent."""
        self._on_reset()
        self.type_var.set("All")
        self.category_var.set("All")
        self.start_var.set("")
        self.end_var.set("")
        self.search_var.set("")


class MonthlySummaryDialog(tk.Toplevel):
    """Dialog showing monthly income, expenditure, and net balance with a pinned Totals row."""

    COLUMNS = ("month", "income", "expenditure", "balance")
    COLUMN_LABELS = {
        "month": "Month (mm/yyyy)",
        "income": "Income",
        "expenditure": "Expenditure",
        "balance": "Net Balance",
    }
    TOTAL_ROW_ID = "__total__"

    def __init__(self, parent: "FinanceApp"):
        super().__init__(parent)
        self.app = parent
        self.title("Monthly Income & Expenditure Summary")
        self.geometry("680x440")
        self.minsize(540, 300)
        self.transient(parent)
        apply_compact_dialog_fonts(self)

        self._raw_rows: dict[str, tuple[float, float, float]] = {}
        self._sort_col: str | None = None
        self._sort_desc: bool = False

        frame = ttk.Frame(self, padding=12)
        frame.pack(fill=tk.BOTH, expand=True)

        toolbar = ttk.Frame(frame)
        toolbar.pack(fill=tk.X, pady=(0, 8))
        ttk.Label(
            toolbar,
            text="Monthly Totals",
            font=("TkDefaultFont", 10, "bold"),
        ).pack(side=tk.LEFT)
        ttk.Button(toolbar, text="Print Report", command=self.print_report).pack(
            side=tk.RIGHT, padx=(6, 0)
        )
        ttk.Button(toolbar, text="Export PDF", command=self.export_pdf).pack(
            side=tk.RIGHT, padx=(6, 0)
        )
        ttk.Button(toolbar, text="Export CSV", command=self.export_csv).pack(
            side=tk.RIGHT
        )

        self.tree = ttk.Treeview(
            frame, columns=self.COLUMNS, show="headings", selectmode="browse"
        )
        for col in self.COLUMNS:
            self.tree.heading(
                col,
                text=self.COLUMN_LABELS[col],
                command=lambda c=col: self._sort_by_column(c),
            )

        self.tree.column("month", width=135, anchor=tk.CENTER)
        self.tree.column("income", width=135, anchor=tk.E)
        self.tree.column("expenditure", width=135, anchor=tk.E)
        self.tree.column("balance", width=155, anchor=tk.E)

        self.tree.tag_configure("negative_balance", foreground="#c62828")
        self.tree.tag_configure(
            "totals_row",
            background="#eef2f6",
            font=("TkDefaultFont", 9, "bold"),
        )
        self.tree.tag_configure(
            "totals_negative",
            background="#eef2f6",
            foreground="#c62828",
            font=("TkDefaultFont", 9, "bold"),
        )

        scrollbar = ttk.Scrollbar(frame, orient=tk.VERTICAL, command=self.tree.yview)
        self.tree.configure(yscrollcommand=scrollbar.set)

        self.tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)

        self.bind("<Escape>", lambda _e: self.close_dialog())
        self.protocol("WM_DELETE_WINDOW", self.close_dialog)

        self.reload()

    def _fmt(self, amount: float) -> str:
        """Format an amount using the parent application's active currency."""
        return self.app._format_amount(amount)

    def _month_item_ids(self) -> list[str]:
        """Return tree item IDs excluding the pinned Totals row."""
        return [
            item_id
            for item_id in self.tree.get_children("")
            if item_id != self.TOTAL_ROW_ID
        ]

    def _upsert_totals_row(self) -> None:
        """Insert or update the pinned Totals row at the bottom of the monthly table."""
        total_inc = sum(inc for inc, _exp, _bal in self._raw_rows.values())
        total_exp = sum(exp for _inc, exp, _bal in self._raw_rows.values())
        total_bal = total_inc - total_exp

        vals = (
            "Total",
            self._fmt(total_inc),
            self._fmt(total_exp),
            self._fmt(total_bal),
        )
        tags = ("totals_negative",) if total_bal < 0 else ("totals_row",)

        if self.tree.exists(self.TOTAL_ROW_ID):
            self.tree.item(self.TOTAL_ROW_ID, values=vals, tags=tags)
        else:
            self.tree.insert(
                "",
                tk.END,
                iid=self.TOTAL_ROW_ID,
                values=vals,
                tags=tags,
            )
        # Re-anchor the Totals row to the bottom after sorting or reloading rows.
        self.tree.move(self.TOTAL_ROW_ID, "", tk.END)

    def _build_report_lines(self) -> list[str]:
        """Build formatted report lines for printing or PDF export."""
        curr = self.app.currency_var.get()
        stamp_fmt = f"{self.app._date_fmt} %H:%M:%S"
        lines = [
            "INCOME & EXPENDITURE TRACKER - MONTHLY SUMMARY REPORT",
            f"Generated: {datetime.now().strftime(stamp_fmt)}",
            f"View Context: {self.app._view_label()} | Currency: {curr}",
            "-" * 68,
            f"{'Month':<12} {'Income':>16} {'Expenditure':>18} {'Net Balance':>18}",
            "-" * 68,
        ]
        for item_id in self._month_item_ids():
            month_key = str(self.tree.item(item_id, "values")[0])
            inc_f, exp_f, bal_f = self._raw_rows.get(month_key, (0.0, 0.0, 0.0))
            lines.append(
                f"{month_key:<12} {self._fmt(inc_f):>16} {self._fmt(exp_f):>18} {self._fmt(bal_f):>18}"
            )

        total_inc = sum(inc for inc, _exp, _bal in self._raw_rows.values())
        total_exp = sum(exp for _inc, exp, _bal in self._raw_rows.values())
        total_bal = total_inc - total_exp
        lines.extend(
            [
                "-" * 68,
                f"{'TOTAL':<12} {self._fmt(total_inc):>16} {self._fmt(total_exp):>18} {self._fmt(total_bal):>18}",
                "-" * 68,
            ]
        )
        return lines

    def print_report(self) -> None:
        """Format and print the monthly summary report including totals."""
        lines = self._build_report_lines()
        print_text_report(self, "Monthly Summary Report", "\n".join(lines))

    def export_pdf(self) -> None:
        """Export the monthly summary report (including totals) to a PDF file."""
        lines = self._build_report_lines()
        export_report_pdf(
            self,
            "Monthly Summary Report",
            "monthly_summary_report.pdf",
            lines,
        )

    def export_csv(self) -> None:
        """Export displayed monthly summary rows (excluding Totals row) to CSV."""
        file_path = filedialog.asksaveasfilename(
            parent=self,
            title="Export Monthly Summary to CSV",
            defaultextension=".csv",
            filetypes=[("CSV files", "*.csv"), ("All files", "*.*")],
            initialfile="monthly_summary.csv",
        )
        if not file_path:
            return

        item_ids = self._month_item_ids()
        try:
            with open(file_path, mode="w", newline="", encoding="utf-8") as f:
                writer = csv.writer(f)
                writer.writerow(["month", "income", "expenditure", "balance"])
                for item_id in item_ids:
                    month_key = str(self.tree.item(item_id, "values")[0])
                    inc_f, exp_f, bal_f = self._raw_rows.get(
                        month_key, (0.0, 0.0, 0.0)
                    )
                    writer.writerow(
                        [
                            month_key,
                            f"{inc_f:.2f}",
                            f"{exp_f:.2f}",
                            f"{bal_f:.2f}",
                        ]
                    )
            messagebox.showinfo(
                "Export Complete",
                f"Exported {len(item_ids)} monthly summary row(s) to:\n{file_path}",
                parent=self,
            )
        except OSError as exc:
            messagebox.showerror(
                "Export Error",
                f"Failed to write CSV file:\n{exc}",
                parent=self,
            )

    def _update_headings(self) -> None:
        """Update column header labels to reflect current sort direction."""
        for col in self.COLUMNS:
            base = self.COLUMN_LABELS[col]
            if col == self._sort_col:
                arrow = " ▼" if self._sort_desc else " ▲"
                self.tree.heading(col, text=f"{base}{arrow}")
            else:
                self.tree.heading(col, text=base)

    def _sort_by_column(self, col: str) -> None:
        """Sort monthly summary rows by the clicked column while keeping Totals pinned."""
        if self._sort_col == col:
            self._sort_desc = not self._sort_desc
        else:
            self._sort_col = col
            self._sort_desc = col != "month"

        self._update_headings()
        item_ids = self._month_item_ids()

        def sort_key(item_id: str):
            vals = self.tree.item(item_id, "values")
            month_key = str(vals[0])
            inc_f, exp_f, bal_f = self._raw_rows.get(month_key, (0.0, 0.0, 0.0))
            if col == "month":
                try:
                    return datetime.strptime(month_key, "%m/%Y")
                except ValueError:
                    return month_key
            if col == "income":
                return inc_f
            if col == "expenditure":
                return exp_f
            return bal_f

        item_ids.sort(key=sort_key, reverse=self._sort_desc)
        for index, item_id in enumerate(item_ids):
            self.tree.move(item_id, "", index)
        self._upsert_totals_row()

    def reload(self) -> None:
        """Reload monthly summary data from the database using current view and filters."""
        parsed_dates = self.app._get_validated_date_filters()
        if parsed_dates is None:
            return
        start_dt, end_dt = parsed_dates

        self._raw_rows.clear()
        self._update_headings()

        for item in self.tree.get_children():
            self.tree.delete(item)

        rows = self.app.db.get_monthly_summary(
            view_mode=self.app.view_mode_var.get(),
            reference_dt=self.app.reference_dt,
            type_filter=self.app.filter_var.get(),
            start_dt=start_dt,
            end_dt=end_dt,
            category_filter=self.app.category_filter_var.get(),
            search_query=self.app.search_var.get(),
            date_fmt=self.app._date_fmt,
        )

        for month, inc, exp, bal in rows:
            self._raw_rows[month] = (inc, exp, bal)
            tags = ("negative_balance",) if bal < 0 else ()
            self.tree.insert(
                "",
                tk.END,
                values=(
                    month,
                    self._fmt(inc),
                    self._fmt(exp),
                    self._fmt(bal),
                ),
                tags=tags,
            )

        if self._sort_col is not None:
            item_ids = self._month_item_ids()

            def sort_key(item_id: str):
                vals = self.tree.item(item_id, "values")
                month_key = str(vals[0])
                inc_f, exp_f, bal_f = self._raw_rows.get(month_key, (0.0, 0.0, 0.0))
                if self._sort_col == "month":
                    try:
                        return datetime.strptime(month_key, "%m/%Y")
                    except ValueError:
                        return month_key
                if self._sort_col == "income":
                    return inc_f
                if self._sort_col == "expenditure":
                    return exp_f
                return bal_f

            item_ids.sort(key=sort_key, reverse=self._sort_desc)
            for index, item_id in enumerate(item_ids):
                self.tree.move(item_id, "", index)

        self._upsert_totals_row()

    def close_dialog(self) -> None:
        """Clear parent dialog reference and close the window."""
        self.app._monthly_dialog = None
        self.destroy()


class CategoryChartDialog(tk.Toplevel):
    """Interactive category breakdown chart supporting Bar, Pie, and Line views."""

    SERIES_COLORS = [
        "#1976d2",
        "#00897b",
        "#ef6c00",
        "#8e24aa",
        "#d81b60",
        "#3949ab",
        "#43a047",
        "#6d4c41",
    ]

    def __init__(self, parent: "FinanceApp"):
        super().__init__(parent)
        self.app = parent
        self.title("Category Breakdown Chart")
        self.geometry("740x470")
        self.minsize(560, 340)
        self.transient(parent)
        apply_compact_dialog_fonts(self)

        self.chart_style_var = tk.StringVar(value="Bar")
        self._hitboxes: list[tuple[str, float, float, float, float, str]] = []
        self._tooltip_win: tk.Toplevel | None = None
        self._tooltip_label: tk.Label | None = None
        self._tooltip_text: str = ""
        self._chart_mode: str = "Expenditure"
        self._chart_data: list[tuple[str, float]] = []

        frame = ttk.Frame(self, padding=12)
        frame.pack(fill=tk.BOTH, expand=True)

        controls = ttk.Frame(frame)
        controls.pack(fill=tk.X, pady=(0, 8))

        ttk.Label(controls, text="Chart Style:").pack(side=tk.LEFT, padx=(0, 6))
        style_combo = ttk.Combobox(
            controls,
            textvariable=self.chart_style_var,
            values=["Bar", "Pie", "Line"],
            state="readonly",
            width=11,
        )
        style_combo.pack(side=tk.LEFT, padx=(0, 14))
        style_combo.bind("<<ComboboxSelected>>", lambda _e: self.draw())

        ttk.Label(controls, text="Breakdown:").pack(side=tk.LEFT, padx=(0, 6))
        type_combo = ttk.Combobox(
            controls,
            textvariable=self.app.chart_type_var,
            values=["Expenditure", "Income"],
            state="readonly",
            width=13,
        )
        type_combo.pack(side=tk.LEFT)
        type_combo.bind("<<ComboboxSelected>>", lambda _e: self.reload())

        ttk.Button(controls, text="Print Chart", command=self.print_chart).pack(
            side=tk.RIGHT, padx=(6, 0)
        )
        ttk.Button(controls, text="Export PDF", command=self.export_pdf).pack(
            side=tk.RIGHT
        )

        self.canvas = tk.Canvas(
            frame,
            bg="#ffffff",
            highlightthickness=1,
            highlightbackground="#d0d7de",
        )
        self.canvas.pack(fill=tk.BOTH, expand=True)
        self.canvas.bind("<Configure>", lambda _e: self.draw())
        self.canvas.bind("<Motion>", self._on_motion)
        self.canvas.bind("<Leave>", lambda _e: self._hide_tooltip())
        self.bind("<Escape>", lambda _e: self.close_dialog())
        self.protocol("WM_DELETE_WINDOW", self.close_dialog)

        self.reload()

    def _fmt(self, amount: float) -> str:
        """Format an amount using the parent application's active currency."""
        return self.app._format_amount(amount)

    def _render_pdf_to_path(self, file_path: str) -> None:
        """Generate a PDF file for the current chart, using PIL + PostScript if available."""
        style = self.chart_style_var.get()
        total_sum = sum(val for _cat, val in self._chart_data)
        title = f"{self._chart_mode} ({style} Chart)"
        stamp_fmt = f"{self.app._date_fmt} %H:%M:%S"
        subtitle = (
            f"View: {self.app._view_label()} | Currency: {self.app.currency_var.get()} "
            f"| Total: {self._fmt(total_sum)} | Generated: {datetime.now().strftime(stamp_fmt)}"
        )

        # Prefer rasterizing the live canvas via PostScript + Pillow when installed; fall back to vector PDF.
        try:
            from PIL import Image  # type: ignore

            self.update_idletasks()
            w = self.canvas.winfo_width()
            h = self.canvas.winfo_height()
            if w > 40 and h > 40:
                ps_data = self.canvas.postscript(
                    colormode="color",
                    pagewidth=612,
                    pageheight=792,
                )
                pil_img = Image.open(
                    io.BytesIO(ps_data.encode("latin-1", errors="replace"))
                ).convert("RGB")
                rgb_w, rgb_h = pil_img.size
                img_stream = pil_img.tobytes("raw", "RGB")

                max_w = 540.0
                max_h = 680.0
                scale = min(max_w / max(1, rgb_w), max_h / max(1, rgb_h), 1.0)
                draw_w = rgb_w * scale
                draw_h = rgb_h * scale
                x_off = (612.0 - draw_w) / 2.0
                y_off = 792.0 - 54.0 - draw_h

                header_txt = _escape_pdf_text(title)
                sub_txt = _escape_pdf_text(subtitle)
                content_str = (
                    f"BT /F1 13 Tf 36 754 Td ({header_txt}) Tj ET\n"
                    f"BT /F1 8.5 Tf 36 738 Td ({sub_txt}) Tj ET\n"
                    f"q {draw_w:.2f} 0 0 {draw_h:.2f} {x_off:.2f} {y_off:.2f} cm "
                    f"/Im1 Do Q\n"
                    f"BT /F1 8 Tf 36 24 Td (Page 1 of 1) Tj ET"
                )
                content_bytes = content_str.encode("latin-1", errors="replace")
                objects: dict[int, bytes] = {
                    1: b"<< /Type /Catalog /Pages 2 0 R >>",
                    2: b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
                    3: (
                        b"<< /Type /Page /Parent 2 0 R "
                        b"/MediaBox [0 0 612 792] "
                        b"/Resources << /Font << /F1 4 0 R >> /XObject << /Im1 5 0 R >> >> "
                        b"/Contents 6 0 R >>"
                    ),
                    4: b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
                    5: (
                        f"<< /Type /XObject /Subtype /Image /Width {rgb_w} /Height {rgb_h} "
                        f"/ColorSpace /DeviceRGB /BitsPerComponent 8 /Length {len(img_stream)} >>\nstream\n".encode(
                            "ascii"
                        )
                        + img_stream
                        + b"\nendstream"
                    ),
                    6: (
                        f"<< /Length {len(content_bytes)} >>\nstream\n".encode("ascii")
                        + content_bytes
                        + b"\nendstream"
                    ),
                }
                with open(file_path, "wb") as out_f:
                    _write_pdf_objects(objects, out_f)
                return
        except Exception:
            pass

        write_chart_to_pdf(
            file_path=file_path,
            title=title,
            subtitle=subtitle,
            chart_style=style,
            chart_data=self._chart_data,
            series_colors=self.SERIES_COLORS,
            format_fn=self._fmt,
        )

    def export_pdf(self) -> None:
        """Prompt for a destination path and export the current chart to PDF."""
        self._hide_tooltip()
        style = self.chart_style_var.get().lower()
        mode = self._chart_mode.lower()
        file_path = filedialog.asksaveasfilename(
            parent=self,
            title="Export Chart to PDF",
            defaultextension=".pdf",
            filetypes=[("PDF files", "*.pdf"), ("All files", "*.*")],
            initialfile=f"category_{mode}_{style}_chart.pdf",
        )
        if not file_path:
            return

        try:
            self._render_pdf_to_path(file_path)
            messagebox.showinfo(
                "PDF Export Complete",
                f"Exported chart to PDF:\n{file_path}",
                parent=self,
            )
        except OSError as exc:
            messagebox.showerror(
                "PDF Export Error",
                f"Failed to export chart PDF:\n{exc}",
                parent=self,
            )

    def print_chart(self) -> None:
        """Render the chart to a temporary PDF and send to the printer (with save fallback)."""
        self._hide_tooltip()
        temp_pdf = _create_temp_print_file(".pdf")
        try:
            self._render_pdf_to_path(temp_pdf)
        except OSError as exc:
            messagebox.showerror(
                "Print Error",
                f"Could not prepare chart for printing:\n{exc}",
                parent=self,
            )
            return

        try:
            title = f"{self._chart_mode} ({self.chart_style_var.get()} Chart)"
            if send_file_to_printer(self, temp_pdf, title):
                return

            save_path = filedialog.asksaveasfilename(
                parent=self,
                title=f"Save Printable Chart PDF — {title}",
                defaultextension=".pdf",
                filetypes=[("PDF files", "*.pdf"), ("All files", "*.*")],
                initialfile="chart.pdf",
            )
            if save_path:
                try:
                    shutil.copy2(temp_pdf, save_path)
                    messagebox.showinfo(
                        "Chart Saved",
                        f"Saved printable chart PDF to:\n{save_path}",
                        parent=self,
                    )
                except OSError as exc:
                    messagebox.showerror(
                        "Save Error",
                        f"Failed to save chart PDF:\n{exc}",
                        parent=self,
                    )
        finally:
            try:
                os.remove(temp_pdf)
            except OSError:
                pass

    def reload(self) -> None:
        """Fetch latest category totals from the database and redraw the chart."""
        parsed_dates = self.app._get_validated_date_filters()
        if parsed_dates is None:
            return
        start_dt, end_dt = parsed_dates
        self._chart_mode = self.app.chart_type_var.get()
        self._chart_data = self.app.db.get_category_breakdown(
            tx_type=self._chart_mode,
            view_mode=self.app.view_mode_var.get(),
            reference_dt=self.app.reference_dt,
            start_dt=start_dt,
            end_dt=end_dt,
            category_filter=self.app.category_filter_var.get(),
            search_query=self.app.search_var.get(),
            date_fmt=self.app._date_fmt,
        )
        self.draw()

    def _hide_tooltip(self) -> None:
        """Destroy any active hover tooltip window."""
        self._tooltip_text = ""
        if self._tooltip_win is not None:
            self._tooltip_win.destroy()
            self._tooltip_win = None
            self._tooltip_label = None

    def _show_tooltip(self, text: str, x_root: int, y_root: int) -> None:
        """Display or update a floating tooltip near the cursor."""
        if self._tooltip_win is None or not self._tooltip_win.winfo_exists():
            win = tk.Toplevel(self)
            win.wm_overrideredirect(True)
            win.wm_attributes("-topmost", True)
            lbl = tk.Label(
                win,
                text=text,
                bg="#1f2937",
                fg="#ffffff",
                padx=8,
                pady=4,
                font=("TkDefaultFont", 9),
                relief=tk.SOLID,
                borderwidth=1,
                justify=tk.LEFT,
            )
            lbl.pack()
            self._tooltip_win = win
            self._tooltip_label = lbl
            self._tooltip_text = text
        elif text != self._tooltip_text and self._tooltip_label is not None:
            self._tooltip_label.configure(text=text)
            self._tooltip_text = text

        self._tooltip_win.wm_geometry(f"+{x_root + 14}+{y_root + 14}")

    def _hit_test(self, x: float, y: float) -> str | None:
        """Return tooltip text for whichever chart element lies under (x, y)."""
        # Iterate in reverse so foreground hitboxes (points/slices) take priority over legends.
        for shape, a, b, c, d, text in reversed(self._hitboxes):
            if shape == "rect":
                if a <= x <= c and b <= y <= d:
                    return text
            elif shape == "point":
                if math.hypot(x - a, y - b) <= c:
                    return text
            elif shape == "sector":
                cx, cy, radius = a, b, c
                start_deg, extent_deg = d, 0.0
                for s_kind, _s_a, _s_b, s_c, s_d, s_t in self._hitboxes:
                    if s_kind == "sector_meta" and s_t == text:
                        start_deg, extent_deg = s_c, s_d
                        break
                dx = x - cx
                dy = cy - y
                if math.hypot(dx, dy) <= radius and extent_deg != 0:
                    angle_deg = math.degrees(math.atan2(dy, dx)) % 360.0
                    s_norm = start_deg % 360.0
                    if extent_deg > 0:
                        if ((angle_deg - s_norm) % 360.0) <= extent_deg:
                            return text
                    else:
                        if ((s_norm - angle_deg) % 360.0) <= abs(extent_deg):
                            return text
        return None

    def _on_motion(self, event: tk.Event) -> None:
        """Handle pointer movement over the canvas to show or hide tooltips."""
        matched = self._hit_test(float(event.x), float(event.y))
        if matched:
            self._show_tooltip(matched, event.x_root, event.y_root)
        else:
            self._hide_tooltip()

    def draw(self) -> None:
        """Render the selected chart style (Bar, Pie, or Line) onto the canvas."""
        canvas = self.canvas
        canvas.delete("all")
        self._hitboxes.clear()
        self._hide_tooltip()

        width = canvas.winfo_width()
        height = canvas.winfo_height()
        if width <= 40 or height <= 40:
            return

        if not self._chart_data:
            canvas.create_text(
                width // 2,
                height // 2,
                text=f"No {self._chart_mode.lower()} data for current view/filter",
                fill="#666666",
                font=("TkDefaultFont", 10),
            )
            return

        total_sum = sum(val for _cat, val in self._chart_data)
        style = self.chart_style_var.get()

        canvas.create_text(
            12,
            14,
            anchor=tk.W,
            text=f"{self._chart_mode} ({style} Chart) — Total: {self._fmt(total_sum)}",
            fill="#222222",
            font=("TkDefaultFont", 10, "bold"),
        )

        if style == "Pie":
            self._draw_pie_chart(canvas, width, height, total_sum)
        elif style == "Line":
            self._draw_line_chart(canvas, width, height, total_sum)
        else:
            self._draw_bar_chart(canvas, width, height, total_sum)

    def _draw_bar_chart(
        self, canvas: tk.Canvas, width: int, height: int, total_sum: float
    ) -> None:
        """Draw horizontal bars per category with amounts and percentages."""
        max_val = max(val for _cat, val in self._chart_data) or 1.0
        top_margin = 32
        bottom_margin = 18
        left_margin = 140
        right_margin = 145
        bar_area_width = max(50, width - left_margin - right_margin)

        row_count = len(self._chart_data)
        avail_height = max(24, height - top_margin - bottom_margin)
        row_pitch = max(28, min(44, avail_height / max(1, row_count)))
        bar_height = max(14, min(24, row_pitch * 0.62))

        for idx, (category, amount) in enumerate(self._chart_data):
            y_center = top_margin + (idx + 0.5) * row_pitch
            y0 = y_center - bar_height / 2
            y1 = y_center + bar_height / 2

            label = category if len(category) <= 18 else f"{category[:16]}…"
            canvas.create_text(
                left_margin - 10,
                y_center,
                anchor=tk.E,
                text=label,
                fill="#222222",
                font=("TkDefaultFont", 9),
            )
            canvas.create_rectangle(
                left_margin,
                y0,
                left_margin + bar_area_width,
                y1,
                fill="#f0f2f5",
                outline="",
            )

            bar_len = (amount / max_val) * bar_area_width if max_val > 0 else 0
            color = self.SERIES_COLORS[idx % len(self.SERIES_COLORS)]
            if bar_len > 0:
                canvas.create_rectangle(
                    left_margin,
                    y0,
                    left_margin + bar_len,
                    y1,
                    fill=color,
                    outline="",
                )

            pct = (amount / total_sum * 100.0) if total_sum > 0 else 0.0
            amt_str = self._fmt(amount)
            canvas.create_text(
                left_margin + bar_area_width + 8,
                y_center,
                anchor=tk.W,
                text=f"{amt_str} ({pct:.1f}%)",
                fill="#333333",
                font=("TkDefaultFont", 8),
            )
            tip = f"{category}: {amt_str} ({pct:.1f}%)"
            self._hitboxes.append(
                ("rect", left_margin, y0, left_margin + bar_area_width, y1, tip)
            )

    def _draw_pie_chart(
        self, canvas: tk.Canvas, width: int, height: int, total_sum: float
    ) -> None:
        """Draw proportional pie slices and a side legend."""
        legend_width = min(220, max(150, width // 3))
        pie_area_w = max(80, width - legend_width - 24)
        pie_area_h = max(80, height - 44)
        radius = max(36, min(pie_area_w, pie_area_h) / 2 - 12)
        cx = 16 + pie_area_w / 2
        cy = 34 + pie_area_h / 2

        start_deg = 90.0
        legend_x = width - legend_width - 8
        legend_y = 38

        for idx, (category, amount) in enumerate(self._chart_data):
            pct = (amount / total_sum * 100.0) if total_sum > 0 else 0.0
            extent = (amount / total_sum * 360.0) if total_sum > 0 else 0.0
            color = self.SERIES_COLORS[idx % len(self.SERIES_COLORS)]
            tip = f"{category}: {self._fmt(amount)} ({pct:.1f}%)"

            if extent > 0:
                canvas.create_arc(
                    cx - radius,
                    cy - radius,
                    cx + radius,
                    cy + radius,
                    start=start_deg,
                    extent=extent,
                    fill=color,
                    outline="#ffffff",
                    width=1,
                )
                self._hitboxes.append(("sector", cx, cy, radius, 0.0, tip))
                self._hitboxes.append(
                    ("sector_meta", cx, cy, start_deg, extent, tip)
                )
                start_deg += extent

            if legend_y + 18 < height - 10:
                canvas.create_rectangle(
                    legend_x,
                    legend_y,
                    legend_x + 12,
                    legend_y + 12,
                    fill=color,
                    outline="",
                )
                short_cat = category if len(category) <= 15 else f"{category[:13]}…"
                canvas.create_text(
                    legend_x + 18,
                    legend_y + 6,
                    anchor=tk.W,
                    text=f"{short_cat} ({pct:.1f}%)",
                    fill="#222222",
                    font=("TkDefaultFont", 8),
                )
                self._hitboxes.append(
                    ("rect", legend_x, legend_y, width - 8, legend_y + 14, tip)
                )
                legend_y += 20

    def _draw_line_chart(
        self, canvas: tk.Canvas, width: int, height: int, total_sum: float
    ) -> None:
        """Draw a connected line chart across categories with hoverable data points."""
        left_pad = 84
        right_pad = 24
        top_pad = 36
        bottom_pad = 64

        plot_w = max(60, width - left_pad - right_pad)
        plot_h = max(50, height - top_pad - bottom_pad)
        x0 = left_pad
        y0 = top_pad
        x1 = x0 + plot_w
        y1 = y0 + plot_h

        canvas.create_line(x0, y1, x1, y1, fill="#999999")
        canvas.create_line(x0, y0, x0, y1, fill="#999999")

        max_val = max(val for _cat, val in self._chart_data) or 1.0
        canvas.create_text(
            x0 - 6,
            y0,
            anchor=tk.E,
            text=self._fmt(max_val),
            fill="#555555",
            font=("TkDefaultFont", 8),
        )
        canvas.create_text(
            x0 - 6,
            y1,
            anchor=tk.E,
            text=self._fmt(0.0),
            fill="#555555",
            font=("TkDefaultFont", 8),
        )

        count = len(self._chart_data)
        points: list[tuple[float, float, str]] = []
        for idx, (category, amount) in enumerate(self._chart_data):
            px = (x0 + plot_w / 2) if count == 1 else x0 + (idx / (count - 1)) * plot_w
            py = y1 - (amount / max_val) * plot_h
            pct = (amount / total_sum * 100.0) if total_sum > 0 else 0.0
            tip = f"{category}: {self._fmt(amount)} ({pct:.1f}%)"
            points.append((px, py, tip))

            short_cat = category if len(category) <= 10 else f"{category[:8]}…"
            canvas.create_text(
                px,
                y1 + 8,
                anchor=tk.N,
                text=short_cat,
                fill="#333333",
                font=("TkDefaultFont", 8),
            )

        line_color = self.SERIES_COLORS[0]
        if len(points) >= 2:
            coords: list[float] = []
            for px, py, _t in points:
                coords.extend([px, py])
            canvas.create_line(*coords, fill=line_color, width=2)

        for px, py, tip in points:
            r = 5
            canvas.create_oval(
                px - r, py - r, px + r, py + r, fill=line_color, outline="#ffffff"
            )
            self._hitboxes.append(("point", px, py, 9.0, 0.0, tip))

    def close_dialog(self) -> None:
        """Clean up tooltip and chart window reference."""
        self._hide_tooltip()
        self.app._chart_dialog = None
        self.destroy()


class HelpDialog(tk.Toplevel):
    """User guide dialog explaining views, menus, shortcuts, reports, and data rules."""

    HELP_TEXT = f"""INCOME & EXPENDITURE TRACKER (v{APP_VERSION}) — USER GUIDE

1. MENU BAR & SUBMENUS
- File:
  • CSV
    > Import CSV (Ctrl+I)
    > Export CSV (Ctrl+E)
  • Reports
    > Export View Report to PDF (Ctrl+Shift+P)
    > Print View Report... (Ctrl+P)
  • Preferences
  • Exit (Ctrl+Q)
- Transactions:
  • Add Transaction... (Ctrl+N)
    > Edit Selected... (Ctrl+Return)
    > Delete Selected (Delete)
  • Clear All Transactions (Ctrl+Shift+Del)
- Categories:
  • Manage Categories (Ctrl+Shift+C)
    > Add Category
    > Edit Category
    > Delete Category
- View:
  • Timeframe
    > Monthly View (Ctrl+1)
    > Yearly View (Ctrl+2)
    > All View (Ctrl+3)
  • Filter Transactions (Ctrl+F)
  • Reset Filters (Ctrl+R)
  • Analysis
    > Monthly Summary (Ctrl+M)
    > Category Breakdown Chart (Ctrl+B)
  • Refresh (F5)
- Help:
  • Help Contents
  • About (F1)

2. VIEWS & FINANCIAL SUMMARY
- Default View (Preferences): Permanently sets which view opens on startup (Monthly by default).
- View > Timeframe: Temporarily switches between Monthly, Yearly, and All for the current session only.
- Negative net balances are highlighted in red (formatted with a leading minus sign, e.g. -£12.34).

3. ADDING, EDITING & DELETING TRANSACTIONS
- Add Transaction (Ctrl+N): Enter date in the active currency's format, type, category, amount, and description (up to 200 characters).
- Edit Selected (Ctrl+Return) or Double-Click Row: Edit full transaction details.
- Double-Click Amount (or press F2): Update an amount directly in the table; press Enter to save or Esc to cancel.
- Currency symbols (£, $, A$, ¥) and commas are automatically stripped when entering amounts or importing CSV rows.
- Delete Selected (Delete) / Clear All (Ctrl+Shift+Delete): Remove selected or all records.

4. CATEGORY MANAGEMENT
- Add, rename/edit, or delete categories via the Categories menu or Manage Categories... (Ctrl+Shift+C).
- Edit Category... and Delete Category... open a selectable list of existing categories showing each category's transaction usage count (double-click or press Enter to confirm selection).
- Deleting a category checks whether any transactions use it; categories in use cannot be deleted until their transactions are reassigned or removed.

5. FILTERING, SORTING & CHARTS
- Filter Transactions (Ctrl+F): Filter by type, category, start/end date, or search text in description/category.
- Reset Filters (Ctrl+R): Clear active filters.
- Column Sorting: Click any column header to sort ascending or descending.
- Category Breakdown Chart (Ctrl+B): Switch between Bar, Pie, and Line charts for Expenditure or Income with hover tooltips, and use Export PDF or Print Chart.

6. REPORTS, PRINTING, PDF & CSV
- Monthly Summary (Ctrl+M): View monthly totals in the active currency with a pinned Totals row, export CSV, export PDF, or print the report.
- Export View Report to PDF (Ctrl+Shift+P): Save a formatted multi-page PDF report of the active view summary and transactions.
- Print View Report (Ctrl+P): Print a formatted summary and transaction listing for the active view.
- Import / Export CSV (Ctrl+I / Ctrl+E): Import or export transactions using the active currency's date format.

7. LICENCE
- This program us protected by the GPL V3 licence.
"""

    def __init__(self, parent: tk.Tk):
        super().__init__(parent)
        self.title(f"Help — Income & Expenditure Tracker v{APP_VERSION}")
        self.geometry("700x520")
        self.minsize(520, 360)
        self.transient(parent)
        apply_compact_dialog_fonts(self)

        frame = ttk.Frame(self, padding=12)
        frame.pack(fill=tk.BOTH, expand=True)

        text_widget = tk.Text(
            frame,
            wrap=tk.WORD,
            font=("TkDefaultFont", 9),
            padx=12,
            pady=12,
            relief=tk.SOLID,
            borderwidth=1,
        )
        text_widget.insert("1.0", self.HELP_TEXT.strip())
        text_widget.configure(state=tk.DISABLED)

        scrollbar = ttk.Scrollbar(frame, orient=tk.VERTICAL, command=text_widget.yview)
        text_widget.configure(yscrollcommand=scrollbar.set)

        text_widget.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)

        btn_bar = ttk.Frame(self, padding=(12, 8, 12, 12))
        btn_bar.pack(fill=tk.X)
        ttk.Button(btn_bar, text="Close", command=self.destroy).pack(side=tk.RIGHT)

        self.bind("<Escape>", lambda _e: self.destroy())


class FinanceApp(tk.Tk):
    """Main Tkinter application window with menu bar, summary, table, and status bar."""

    # ID is omitted from visible grid columns; each Treeview row's iid stores str(tx_id).
    COLUMNS = ("date", "type", "category", "amount", "description")
    COLUMN_LABELS = {
        "date": "Date",
        "type": "Type",
        "category": "Category",
        "amount": "Amount",
        "description": "Description",
    }

    CATEGORIES = DEFAULT_CATEGORIES

    def __init__(self, db: FinanceDatabase):
        super().__init__()
        apply_compact_dialog_fonts(self)
        if os.path.exists(icon_path):
            try:
                self.iconphoto(True, tk.PhotoImage(file=icon_path))
            except tk.TclError:
                pass

        self.db = db
        self.reference_dt = datetime.now()
        self.title(f"Income & Expenditure Tracker v{APP_VERSION}")
        self.geometry("1125x620")
        self.minsize(880, 460)

        self._inline_editor: ttk.Entry | None = None
        # Map database transaction ID -> raw float amount so sorting/editing doesn't re-parse strings.
        self._raw_amounts: dict[int, float] = {}
        self._chart_dialog: CategoryChartDialog | None = None
        self._monthly_dialog: MonthlySummaryDialog | None = None
        self._sort_col: str | None = None
        self._sort_desc: bool = False

        saved_currency = self.db.get_preference("currency", DEFAULT_CURRENCY)
        if saved_currency not in CURRENCIES:
            saved_currency = DEFAULT_CURRENCY
        self.currency_var = tk.StringVar(value=saved_currency)
        self._date_fmt, self._date_fmt_label = get_date_format_for_currency(
            saved_currency
        )

        # Permanent startup default view (configured in Preferences).
        legacy_or_default = self.db.get_preference(
            "default_view_mode",
            self.db.get_preference("view_mode", "Monthly"),
        )
        self.default_view_mode = normalize_view_mode(legacy_or_default)
        # Active session view (changed temporarily via the View menu).
        self.view_mode_var = tk.StringVar(value=self.default_view_mode)

        self.filter_var = tk.StringVar(value="All")
        self.start_date_var = tk.StringVar()
        self.end_date_var = tk.StringVar()
        self.category_filter_var = tk.StringVar(value="All")
        self.search_var = tk.StringVar()
        self.chart_type_var = tk.StringVar(value="Expenditure")

        self.summary_title_var = tk.StringVar(value="Financial Summary")
        self.income_var = tk.StringVar(value=format_currency(0.0, saved_currency))
        self.expense_var = tk.StringVar(value=format_currency(0.0, saved_currency))
        self.balance_var = tk.StringVar(value=format_currency(0.0, saved_currency))
        self.status_view_var = tk.StringVar(value=f"View: {self.default_view_mode}")
        self.status_records_var = tk.StringVar(value="Total Records: 0")

        self._build_menu()
        self._build_ui()
        self._bind_shortcuts()
        self.refresh_data()

    def _format_amount(self, amount: float, signed: bool = False) -> str:
        """Format an amount using the currently selected currency."""
        return format_currency(amount, self.currency_var.get(), signed=signed)

    def _view_label(self) -> str:
        """Return human-readable label for the currently selected built-in view."""
        mode = normalize_view_mode(self.view_mode_var.get())
        if mode == "Monthly":
            return f"Monthly ({self.reference_dt.strftime('%m/%Y')})"
        if mode == "Yearly":
            return f"Yearly ({self.reference_dt.strftime('%Y')})"
        return "All"

    def _build_menu(self) -> None:
        """Construct the top menu bar with organized submenus."""
        menubar = tk.Menu(self)

        file_menu = tk.Menu(menubar, tearoff=0)
        csv_menu = tk.Menu(file_menu, tearoff=0)
        csv_menu.add_command(
            label="Import CSV...",
            accelerator="Ctrl+I",
            command=self.import_csv,
        )
        csv_menu.add_command(
            label="Export CSV...",
            accelerator="Ctrl+E",
            command=self.export_csv,
        )
        file_menu.add_cascade(label="CSV", menu=csv_menu)

        reports_menu = tk.Menu(file_menu, tearoff=0)
        reports_menu.add_command(
            label="Export View Report to PDF...",
            accelerator="Ctrl+Shift+P",
            command=self.export_current_view_pdf,
        )
        reports_menu.add_command(
            label="Print View Report...",
            accelerator="Ctrl+P",
            command=self.print_current_view_report,
        )
        file_menu.add_cascade(label="Reports", menu=reports_menu)

        file_menu.add_separator()
        file_menu.add_command(
            label="Preferences...",
            command=self.open_preferences_dialog,
        )
        file_menu.add_separator()
        file_menu.add_command(
            label="Exit",
            accelerator="Ctrl+Q",
            command=self.on_close,
        )
        menubar.add_cascade(label="File", menu=file_menu)

        tx_menu = tk.Menu(menubar, tearoff=0)
        tx_menu.add_command(
            label="Add Transaction...",
            accelerator="Ctrl+N",
            command=self.add_transaction_dialog,
        )
        tx_menu.add_command(
            label="Edit Selected...",
            accelerator="Ctrl+Return",
            command=self.edit_selected_transaction,
        )
        tx_menu.add_command(
            label="Delete Selected",
            accelerator="Delete",
            command=self.delete_selected_transaction,
        )
        tx_menu.add_separator()
        tx_menu.add_command(
            label="Clear All Transactions",
            accelerator="Ctrl+Shift+Del",
            command=self.clear_all_data,
        )
        menubar.add_cascade(label="Transactions", menu=tx_menu)

        cat_menu = tk.Menu(menubar, tearoff=0)
        cat_menu.add_command(
            label="Manage Categories...",
            accelerator="Ctrl+Shift+C",
            command=self.open_category_manager,
        )
        cat_menu.add_separator()
        cat_menu.add_command(
            label="Add Category...",
            command=self.quick_add_category,
        )
        cat_menu.add_command(
            label="Edit Category...",
            command=self.quick_edit_category,
        )
        cat_menu.add_command(
            label="Delete Category...",
            command=self.quick_delete_category,
        )
        menubar.add_cascade(label="Categories", menu=cat_menu)

        view_menu = tk.Menu(menubar, tearoff=0)
        timeframe_menu = tk.Menu(view_menu, tearoff=0)
        timeframe_menu.add_radiobutton(
            label="Monthly View",
            accelerator="Ctrl+1",
            variable=self.view_mode_var,
            value="Monthly",
            command=self._on_view_mode_changed,
        )
        timeframe_menu.add_radiobutton(
            label="Yearly View",
            accelerator="Ctrl+2",
            variable=self.view_mode_var,
            value="Yearly",
            command=self._on_view_mode_changed,
        )
        timeframe_menu.add_radiobutton(
            label="All View",
            accelerator="Ctrl+3",
            variable=self.view_mode_var,
            value="All",
            command=self._on_view_mode_changed,
        )
        view_menu.add_cascade(label="Timeframe", menu=timeframe_menu)

        view_menu.add_command(
            label="Filter Transactions...",
            accelerator="Ctrl+F",
            command=self.open_filter_dialog,
        )
        view_menu.add_command(
            label="Reset Filters",
            accelerator="Ctrl+R",
            command=self.reset_filters,
        )

        analysis_menu = tk.Menu(view_menu, tearoff=0)
        analysis_menu.add_command(
            label="Monthly Summary...",
            accelerator="Ctrl+M",
            command=self.open_monthly_summary_dialog,
        )
        analysis_menu.add_command(
            label="Category Breakdown Chart...",
            accelerator="Ctrl+B",
            command=self.open_chart_dialog,
        )
        view_menu.add_cascade(label="Analysis", menu=analysis_menu)

        view_menu.add_separator()
        view_menu.add_command(
            label="Refresh",
            accelerator="F5",
            command=self.refresh_data,
        )
        menubar.add_cascade(label="View", menu=view_menu)

        help_menu = tk.Menu(menubar, tearoff=0)
        help_menu.add_command(
            label="Help Contents",
            command=self.open_help_dialog,
        )
        help_menu.add_command(
            label="About",
            accelerator="F1",
            command=self.show_about,
        )
        menubar.add_cascade(label="Help", menu=help_menu)

        self.config(menu=menubar)

    def _get_context_category(self) -> str | None:
        """Return category from active category filter or selected transaction row."""
        cat_filter = self.category_filter_var.get()
        if cat_filter and cat_filter != "All":
            return cat_filter

        selected = self.tree.selection()
        if selected:
            vals = self.tree.item(selected[0], "values")
            # Visible columns are (date, type, category, amount, description), so category is index 2.
            if len(vals) > 2 and str(vals[2]).strip():
                return str(vals[2]).strip()

        cats = self.db.fetch_categories()
        return cats[0] if cats else None

    def open_category_manager(self, initial_category: str | None = None) -> None:
        """Open the Category Manager dialog."""
        self._destroy_inline_editor()
        CategoryManagerDialog(
            self, initial_category=initial_category or self._get_context_category()
        )

    def quick_add_category(self) -> None:
        """Prompt for and add a new category."""
        self._destroy_inline_editor()
        name = simpledialog.askstring(
            "Add Category",
            "Enter new category name:",
            parent=self,
        )
        if name is None:
            return
        try:
            self.db.add_category(name)
            self.refresh_data()
        except ValueError as exc:
            messagebox.showwarning("Cannot Add Category", str(exc), parent=self)

    def quick_edit_category(self) -> None:
        """Select an existing category from a list, rename it, and update transactions."""
        self._destroy_inline_editor()
        categories = self.db.fetch_categories()
        if not categories:
            messagebox.showinfo(
                "No Categories", "There are no categories to edit.", parent=self
            )
            return

        selector = CategorySelectDialog(
            self,
            title="Edit Category",
            prompt="Select a category to rename:",
            action_label="Edit...",
            categories=categories,
            initial_category=self._get_context_category(),
        )
        matched = selector.selected_category
        if not matched:
            return

        new_name = simpledialog.askstring(
            "Rename Category",
            f"Enter new name for '{matched}':",
            initialvalue=matched,
            parent=self,
        )
        if new_name is None:
            return

        try:
            updated = self.db.rename_category(matched, new_name)
            if self.category_filter_var.get().lower() == matched.lower():
                self.category_filter_var.set(updated)
            self.refresh_data()
        except ValueError as exc:
            messagebox.showwarning("Cannot Edit Category", str(exc), parent=self)

    def quick_delete_category(self) -> None:
        """Select an existing category from a list and delete it if unused."""
        self._destroy_inline_editor()
        categories = self.db.fetch_categories()
        if not categories:
            messagebox.showinfo(
                "No Categories", "There are no categories to delete.", parent=self
            )
            return

        selector = CategorySelectDialog(
            self,
            title="Delete Category",
            prompt="Select a category to delete (only unused categories can be deleted):",
            action_label="Delete",
            categories=categories,
            initial_category=self._get_context_category(),
        )
        matched = selector.selected_category
        if not matched:
            return

        usage = self.db.count_category_usage(matched)
        if usage > 0:
            noun = "transaction" if usage == 1 else "transactions"
            messagebox.showerror(
                "Category In Use",
                f"Cannot delete category '{matched}' because it is used by "
                f"{usage} {noun}.\n\nReassign or delete those transactions first.",
                parent=self,
            )
            return

        if not messagebox.askyesno(
            "Confirm Delete Category",
            f"Delete unused category '{matched}'?",
            parent=self,
        ):
            return

        try:
            self.db.delete_category(matched)
            if self.category_filter_var.get().lower() == matched.lower():
                self.category_filter_var.set("All")
            self.refresh_data()
        except ValueError as exc:
            messagebox.showerror("Cannot Delete Category", str(exc), parent=self)

    def open_preferences_dialog(self) -> None:
        """Open the Preferences dialog box."""
        self._destroy_inline_editor()
        PreferencesDialog(self)

    def apply_preferences(self, currency: str, view_mode: str) -> None:
        """Persist currency and permanent default view preferences, updating active state."""
        self._destroy_inline_editor()
        new_currency = currency if currency in CURRENCIES else DEFAULT_CURRENCY
        new_default_view = normalize_view_mode(view_mode)

        old_fmt = self._date_fmt
        new_fmt, new_label = get_date_format_for_currency(new_currency)

        # Rewrite stored dates and active date filters so they match the new currency's format.
        if old_fmt != new_fmt:
            self.db.rewrite_dates_format(old_fmt, new_fmt)
            self.start_date_var.set(
                reformat_date_string(self.start_date_var.get(), old_fmt, new_fmt)
            )
            self.end_date_var.set(
                reformat_date_string(self.end_date_var.get(), old_fmt, new_fmt)
            )

        self._date_fmt = new_fmt
        self._date_fmt_label = new_label
        self.currency_var.set(new_currency)
        self.default_view_mode = new_default_view
        self.view_mode_var.set(new_default_view)

        self.db.set_preference("currency", new_currency)
        self.db.set_preference("default_view_mode", new_default_view)
        self.refresh_data()

    def _on_view_mode_changed(self) -> None:
        """Temporarily switch active view mode for this session without altering saved default."""
        normalized = normalize_view_mode(self.view_mode_var.get())
        self.view_mode_var.set(normalized)
        self.refresh_data()

    def backup_database(self) -> None:
        """Save a backup copy of the SQLite database to a user-selected file."""
        self._destroy_inline_editor()
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        default_name = f"finance_tracker_backup_{stamp}.db"
        dest_path = filedialog.asksaveasfilename(
            parent=self,
            title="Backup Database",
            defaultextension=".db",
            filetypes=[
                ("SQLite database files", "*.db *.sqlite *.sqlite3"),
                ("All files", "*.*"),
            ],
            initialfile=default_name,
        )
        if not dest_path:
            return

        try:
            self.db.backup_to(dest_path)
            messagebox.showinfo(
                "Backup Complete",
                f"Database backup saved to:\n{dest_path}",
                parent=self,
            )
        except (OSError, sqlite3.Error) as exc:
            messagebox.showerror(
                "Backup Error",
                f"Failed to back up database:\n{exc}",
                parent=self,
            )

    def restore_database(self) -> None:
        """Restore the active SQLite database from a user-selected backup file."""
        self._destroy_inline_editor()
        source_path = filedialog.askopenfilename(
            parent=self,
            title="Restore Database from Backup",
            filetypes=[
                ("SQLite database files", "*.db *.sqlite *.sqlite3"),
                ("All files", "*.*"),
            ],
        )
        if not source_path:
            return

        if not messagebox.askyesno(
            "Confirm Restore",
            "Restoring a database will replace all current transactions with data from:\n"
            f"{source_path}\n\nContinue?",
            parent=self,
        ):
            return

        try:
            self.db.restore_from(source_path)
            restored_currency = self.db.get_preference(
                "currency", self.currency_var.get()
            )
            if restored_currency not in CURRENCIES:
                restored_currency = DEFAULT_CURRENCY
            self.currency_var.set(restored_currency)
            self._date_fmt, self._date_fmt_label = get_date_format_for_currency(
                restored_currency
            )

            restored_default_view = normalize_view_mode(
                self.db.get_preference(
                    "default_view_mode",
                    self.db.get_preference("view_mode", self.default_view_mode),
                )
            )
            self.default_view_mode = restored_default_view
            self.view_mode_var.set(restored_default_view)

            self._sort_col = None
            self._sort_desc = False
            self.refresh_data()
            messagebox.showinfo(
                "Restore Complete",
                f"Database restored from:\n{source_path}",
                parent=self,
            )
        except (OSError, sqlite3.Error, ValueError) as exc:
            messagebox.showerror(
                "Restore Error",
                f"Failed to restore database:\n{exc}",
                parent=self,
            )

    def _bind_shortcuts(self) -> None:
        """Bind keyboard shortcuts across the application."""
        # Bind both uppercase and lowercase letter variants so CapsLock/Shift states behave predictably.
        self.bind_all("<Control-i>", lambda _e: (self.import_csv(), "break"))
        self.bind_all("<Control-I>", lambda _e: (self.import_csv(), "break"))
        self.bind_all("<Control-e>", lambda _e: (self.export_csv(), "break"))
        self.bind_all("<Control-E>", lambda _e: (self.export_csv(), "break"))
        self.bind_all(
            "<Control-Shift-P>", lambda _e: (self.export_current_view_pdf(), "break")
        )
        self.bind_all(
            "<Control-Shift-p>", lambda _e: (self.export_current_view_pdf(), "break")
        )
        self.bind_all(
            "<Control-p>", lambda _e: (self.print_current_view_report(), "break")
        )
        self.bind_all(
            "<Control-P>", lambda _e: (self.print_current_view_report(), "break")
        )
        self.bind_all("<Control-q>", lambda _e: (self.on_close(), "break"))
        self.bind_all("<Control-Q>", lambda _e: (self.on_close(), "break"))

        self.bind_all("<Control-n>", lambda _e: (self.add_transaction_dialog(), "break"))
        self.bind_all("<Control-N>", lambda _e: (self.add_transaction_dialog(), "break"))
        self.bind_all(
            "<Control-Return>", lambda _e: (self.edit_selected_transaction(), "break")
        )
        self.bind_all("<F2>", lambda _e: (self.edit_selected_amount_inline(), "break"))
        self.bind_all(
            "<Delete>", lambda _e: (self.delete_selected_transaction(), "break")
        )
        self.bind_all(
            "<Control-Shift-Delete>", lambda _e: (self.clear_all_data(), "break")
        )
        self.bind_all(
            "<Control-Shift-C>", lambda _e: (self.open_category_manager(), "break")
        )
        self.bind_all(
            "<Control-Shift-c>", lambda _e: (self.open_category_manager(), "break")
        )

        self.bind_all("<Control-Key-1>", lambda _e: self._set_view_mode("Monthly"))
        self.bind_all("<Control-Key-2>", lambda _e: self._set_view_mode("Yearly"))
        self.bind_all("<Control-Key-3>", lambda _e: self._set_view_mode("All"))
        self.bind_all("<Control-f>", lambda _e: (self.open_filter_dialog(), "break"))
        self.bind_all("<Control-F>", lambda _e: (self.open_filter_dialog(), "break"))
        self.bind_all("<Control-r>", lambda _e: (self.reset_filters(), "break"))
        self.bind_all("<Control-R>", lambda _e: (self.reset_filters(), "break"))
        self.bind_all(
            "<Control-m>", lambda _e: (self.open_monthly_summary_dialog(), "break")
        )
        self.bind_all(
            "<Control-M>", lambda _e: (self.open_monthly_summary_dialog(), "break")
        )
        self.bind_all("<Control-b>", lambda _e: (self.open_chart_dialog(), "break"))
        self.bind_all("<Control-B>", lambda _e: (self.open_chart_dialog(), "break"))
        self.bind_all("<F5>", lambda _e: (self.refresh_data(), "break"))
        self.bind_all("<F1>", lambda _e: (self.show_about(), "break"))

    def _set_view_mode(self, mode: str) -> str:
        """Temporarily switch active view mode (Monthly, Yearly, All) for this session."""
        normalized = normalize_view_mode(mode)
        self.view_mode_var.set(normalized)
        self.refresh_data()
        return "break"

    def _build_ui(self) -> None:
        """Build the main layout: Financial Summary, Transactions table, and Status Bar."""
        main_frame = ttk.Frame(self, padding=(12, 10, 12, 6))
        main_frame.pack(fill=tk.BOTH, expand=True)

        summary_frame = ttk.LabelFrame(
            main_frame,
            labelwidget=ttk.Label(main_frame, textvariable=self.summary_title_var),
            padding=10,
        )
        summary_frame.pack(fill=tk.X, pady=(0, 10))

        ttk.Label(summary_frame, text="Total Income:").grid(row=0, column=0, padx=(0, 6))
        ttk.Label(
            summary_frame,
            textvariable=self.income_var,
            font=("TkDefaultFont", 10, "bold"),
        ).grid(row=0, column=1, padx=(0, 24))

        ttk.Label(summary_frame, text="Total Expenditure:").grid(
            row=0, column=2, padx=(0, 6)
        )
        ttk.Label(
            summary_frame,
            textvariable=self.expense_var,
            font=("TkDefaultFont", 10, "bold"),
        ).grid(row=0, column=3, padx=(0, 24))

        ttk.Label(summary_frame, text="Net Balance:").grid(row=0, column=4, padx=(0, 6))
        self.balance_label = tk.Label(
            summary_frame,
            textvariable=self.balance_var,
            font=("TkDefaultFont", 10, "bold"),
        )
        self._default_balance_fg = self.balance_label.cget("foreground")
        self.balance_label.grid(row=0, column=5)

        table_frame = ttk.LabelFrame(main_frame, text="Transactions", padding=8)
        table_frame.pack(fill=tk.BOTH, expand=True)

        self.tree = ttk.Treeview(
            table_frame, columns=self.COLUMNS, show="headings", selectmode="browse"
        )
        for col in self.COLUMNS:
            self.tree.heading(
                col,
                text=self.COLUMN_LABELS[col],
                command=lambda c=col: self._sort_by_column(c),
            )

        # Configure column widths and alignments (ID is omitted from the grid).
        self.tree.column("date", width=115, anchor=tk.CENTER)
        self.tree.column("type", width=110, anchor=tk.CENTER)
        self.tree.column("category", width=155, anchor=tk.W)
        self.tree.column("amount", width=125, anchor=tk.E)
        self.tree.column("description", width=590, anchor=tk.W)

        self.tree.bind("<Double-Button-1>", self._on_tree_double_click)
        self.tree.bind("<Return>", self._on_tree_return)
        self.tree.bind("<KP_Enter>", self._on_tree_return)

        scrollbar = ttk.Scrollbar(
            table_frame, orient=tk.VERTICAL, command=self.tree.yview
        )
        self.tree.configure(yscrollcommand=scrollbar.set)

        self.tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)

        status_frame = ttk.Frame(self, padding=(12, 4, 12, 6))
        status_frame.pack(fill=tk.X, side=tk.BOTTOM)
        ttk.Separator(self, orient=tk.HORIZONTAL).pack(fill=tk.X, side=tk.BOTTOM)

        ttk.Label(status_frame, textvariable=self.status_view_var).pack(side=tk.LEFT)
        ttk.Label(status_frame, textvariable=self.status_records_var).pack(
            side=tk.RIGHT
        )

    def _update_column_headings(self) -> None:
        """Update table headers to show ascending/descending indicators on active column."""
        for col in self.COLUMNS:
            base_text = self.COLUMN_LABELS[col]
            if col == self._sort_col:
                arrow = " ▼" if self._sort_desc else " ▲"
                self.tree.heading(col, text=f"{base_text}{arrow}")
            else:
                self.tree.heading(col, text=base_text)

    def _sort_by_column(self, col: str) -> None:
        """Sort rows in the main transactions table by the selected column."""
        self._destroy_inline_editor()
        if self._sort_col == col:
            self._sort_desc = not self._sort_desc
        else:
            self._sort_col = col
            self._sort_desc = col in ("date", "amount")

        self._update_column_headings()

        item_ids = list(self.tree.get_children(""))

        def sort_key(item_id: str):
            tx_id = int(item_id)
            vals = self.tree.item(item_id, "values")
            if col == "date":
                return parse_display_date(str(vals[0]), date_fmt=self._date_fmt)
            if col == "amount":
                return self._raw_amounts.get(tx_id, 0.0)
            col_idx = self.COLUMNS.index(col)
            return str(vals[col_idx]).lower()

        item_ids.sort(key=sort_key, reverse=self._sort_desc)
        for index, item_id in enumerate(item_ids):
            self.tree.move(item_id, "", index)

    def _merged_categories(self) -> list[str]:
        """Return all available categories from SQLite."""
        return self.db.fetch_distinct_categories()

    def _get_validated_date_filters(
        self,
    ) -> tuple[datetime | None, datetime | None] | None:
        """Validate start and end date filter strings; return None if invalid."""
        start_raw = self.start_date_var.get().strip()
        end_raw = self.end_date_var.get().strip()

        start_dt: datetime | None = None
        end_dt: datetime | None = None

        if start_raw:
            try:
                start_dt = parse_display_date(start_raw, date_fmt=self._date_fmt)
            except ValueError:
                messagebox.showerror(
                    "Invalid Start Date",
                    f"Start date must be in {self._date_fmt_label} format.",
                )
                return None

        if end_raw:
            try:
                end_dt = parse_display_date(end_raw, date_fmt=self._date_fmt)
            except ValueError:
                messagebox.showerror(
                    "Invalid End Date",
                    f"End date must be in {self._date_fmt_label} format.",
                )
                return None

        if start_dt and end_dt and start_dt > end_dt:
            messagebox.showerror(
                "Invalid Date Range",
                "Start date cannot be later than end date.",
            )
            return None

        return start_dt, end_dt

    def open_filter_dialog(self) -> None:
        """Open the transaction filter dialog."""
        self._destroy_inline_editor()

        def apply_cb(
            tx_type: str,
            category: str,
            start_date: str,
            end_date: str,
            search_query: str,
        ) -> bool:
            prev_type = self.filter_var.get()
            prev_cat = self.category_filter_var.get()
            prev_start = self.start_date_var.get()
            prev_end = self.end_date_var.get()
            prev_search = self.search_var.get()

            self.filter_var.set(tx_type)
            self.category_filter_var.set(category)
            self.start_date_var.set(start_date)
            self.end_date_var.set(end_date)
            self.search_var.set(search_query)

            # Revert filter state if validation fails so invalid dates do not stick.
            if self._get_validated_date_filters() is None:
                self.filter_var.set(prev_type)
                self.category_filter_var.set(prev_cat)
                self.start_date_var.set(prev_start)
                self.end_date_var.set(prev_end)
                self.search_var.set(prev_search)
                return False

            self.refresh_data()
            return True

        FilterDialog(
            self,
            categories=self._merged_categories(),
            current_type=self.filter_var.get(),
            current_category=self.category_filter_var.get(),
            current_start=self.start_date_var.get(),
            current_end=self.end_date_var.get(),
            current_search=self.search_var.get(),
            on_apply=apply_cb,
            on_reset=self.reset_filters,
            date_fmt_label=self._date_fmt_label,
        )

    def reset_filters(self) -> None:
        """Clear all active filters and refresh the table and summary."""
        self.filter_var.set("All")
        self.category_filter_var.set("All")
        self.start_date_var.set("")
        self.end_date_var.set("")
        self.search_var.set("")
        self.refresh_data()

    def open_monthly_summary_dialog(self) -> None:
        """Open or focus the Monthly Summary dialog."""
        self._destroy_inline_editor()
        if self._monthly_dialog is not None and self._monthly_dialog.winfo_exists():
            self._monthly_dialog.reload()
            self._monthly_dialog.lift()
            self._monthly_dialog.focus_set()
            return
        self._monthly_dialog = MonthlySummaryDialog(self)

    def open_chart_dialog(self) -> None:
        """Open or focus the Category Breakdown Chart dialog."""
        self._destroy_inline_editor()
        if self._chart_dialog is not None and self._chart_dialog.winfo_exists():
            self._chart_dialog.reload()
            self._chart_dialog.lift()
            self._chart_dialog.focus_set()
            return
        self._chart_dialog = CategoryChartDialog(self)

    def _destroy_inline_editor(self) -> None:
        """Close any active inline amount editor entry widget."""
        if self._inline_editor is not None:
            self._inline_editor.destroy()
            self._inline_editor = None

    def _on_tree_return(self, _event: tk.Event) -> str:
        """Open the edit dialog when pressing Return/Enter on a focused table row."""
        if self.tree.selection():
            self.edit_selected_transaction()
        return "break"

    def _on_tree_double_click(self, event: tk.Event) -> str | None:
        """Start inline editing on the Amount column or open the edit dialog for other cells."""
        self._destroy_inline_editor()

        region = self.tree.identify("region", event.x, event.y)
        if region in ("heading", "separator"):
            return None

        row_id = self.tree.identify_row(event.y)
        if not row_id:
            selected = self.tree.selection()
            row_id = selected[0] if selected else self.tree.focus()
        if not row_id or not self.tree.exists(row_id):
            return None

        self.tree.focus(row_id)
        self.tree.selection_set(row_id)

        col_id = self.tree.identify_column(event.x)
        col_name = ""
        if col_id and col_id.startswith("#"):
            try:
                col_index = int(col_id[1:]) - 1
                if 0 <= col_index < len(self.COLUMNS):
                    col_name = self.COLUMNS[col_index]
            except ValueError:
                col_name = ""

        # Defer opening modal/entry widgets until after the double-click event finishes.
        if col_name == "amount":
            self.after_idle(lambda: self._start_inline_amount_edit(row_id, col_id))
        else:
            self.after_idle(self.edit_selected_transaction)
        return "break"

    def edit_selected_amount_inline(self) -> None:
        """Begin inline editing of the Amount cell for the selected row."""
        self._destroy_inline_editor()
        selected = self.tree.selection()
        if not selected:
            messagebox.showwarning(
                "No Selection", "Please select a transaction first."
            )
            return
        # Column #4 corresponds to 'amount' in (date, type, category, amount, description).
        self._start_inline_amount_edit(selected[0], "#4")

    def _start_inline_amount_edit(self, row_id: str, col_id: str) -> None:
        """Place an Entry widget over the target Amount cell to edit and save inline."""
        bbox = self.tree.bbox(row_id, col_id)
        if not bbox:
            return

        x, y, width, height = bbox
        tx_id = int(row_id)
        current_amount = self._raw_amounts.get(tx_id, 0.0)

        editor = ttk.Entry(self.tree, justify=tk.RIGHT)
        editor.place(x=x, y=y, width=width, height=height)
        editor.insert(0, f"{current_amount:.2f}")
        editor.select_range(0, tk.END)
        editor.focus_set()
        self._inline_editor = editor

        def commit_edit(_event: tk.Event | None = None) -> None:
            if self._inline_editor is None:
                return
            raw_text = _strip_currency_symbols(editor.get())
            try:
                new_amount = float(raw_text)
                if new_amount < 0:
                    raise ValueError("Negative amount")
            except ValueError:
                messagebox.showerror(
                    "Invalid Amount",
                    "Please enter a non-negative number for amount.",
                )
                editor.focus_set()
                return

            self._destroy_inline_editor()
            self.db.update_amount(tx_id, new_amount)
            self.refresh_data()

        def cancel_edit(_event: tk.Event | None = None) -> None:
            self._destroy_inline_editor()

        editor.bind("<Return>", commit_edit)
        editor.bind("<Escape>", cancel_edit)
        editor.bind("<FocusOut>", lambda _e: cancel_edit())

    def add_transaction_dialog(self) -> None:
        """Open dialog to add a new transaction and persist to SQLite."""
        self._destroy_inline_editor()
        dialog = TransactionDialog(
            self,
            title="Add Transaction",
            categories=self._merged_categories(),
            initial_data=None,
            currency=self.currency_var.get(),
            date_fmt=self._date_fmt,
            date_fmt_label=self._date_fmt_label,
        )
        if dialog.result is not None:
            date_str, tx_type, category, amount, description = dialog.result
            self.db.add_transaction(date_str, tx_type, category, amount, description)
            self.refresh_data()

    def edit_selected_transaction(self) -> None:
        """Open dialog pre-filled with the selected transaction's details."""
        self._destroy_inline_editor()
        selected = self.tree.selection()
        if not selected:
            messagebox.showwarning(
                "No Selection", "Please select a transaction to edit."
            )
            return

        row_id = selected[0]
        values = self.tree.item(row_id, "values")
        tx_id = int(row_id)
        initial_data = (
            str(values[0]),
            str(values[1]),
            str(values[2]),
            self._raw_amounts.get(tx_id, 0.0),
            str(values[4]),
        )

        dialog = TransactionDialog(
            self,
            title=f"Edit Transaction #{tx_id}",
            categories=self._merged_categories(),
            initial_data=initial_data,
            currency=self.currency_var.get(),
            date_fmt=self._date_fmt,
            date_fmt_label=self._date_fmt_label,
        )
        if dialog.result is not None:
            date_str, tx_type, category, amount, description = dialog.result
            self.db.update_transaction(
                tx_id, date_str, tx_type, category, amount, description
            )
            self.refresh_data()

    def delete_selected_transaction(self) -> None:
        """Delete the currently selected transaction after user confirmation."""
        self._destroy_inline_editor()
        selected = self.tree.selection()
        if not selected:
            messagebox.showwarning(
                "No Selection", "Please select a transaction to delete."
            )
            return

        tx_id = int(selected[0])
        if messagebox.askyesno("Confirm Delete", f"Delete transaction #{tx_id}?"):
            self.db.delete_transaction(tx_id)
            self.refresh_data()

    def clear_all_data(self) -> None:
        """Delete all transactions from the database after user confirmation."""
        self._destroy_inline_editor()
        if messagebox.askyesno(
            "Confirm Clear All",
            "This will permanently delete all transactions from the database. Continue?",
        ):
            self.db.clear_all()
            self.refresh_data()

    def _build_current_view_report_lines(self) -> list[str] | None:
        """Assemble formatted report lines for the active view summary and rows."""
        parsed_dates = self._get_validated_date_filters()
        if parsed_dates is None:
            return None
        start_dt, end_dt = parsed_dates

        view_label = self._view_label()
        curr = self.currency_var.get()
        income, expenditure, balance = self.db.get_summary(
            view_mode=self.view_mode_var.get(),
            reference_dt=self.reference_dt,
            type_filter=self.filter_var.get(),
            start_dt=start_dt,
            end_dt=end_dt,
            category_filter=self.category_filter_var.get(),
            search_query=self.search_var.get(),
            date_fmt=self._date_fmt,
        )
        rows = self.db.fetch_transactions(
            view_mode=self.view_mode_var.get(),
            reference_dt=self.reference_dt,
            type_filter=self.filter_var.get(),
            start_dt=start_dt,
            end_dt=end_dt,
            category_filter=self.category_filter_var.get(),
            search_query=self.search_var.get(),
            date_fmt=self._date_fmt,
        )

        stamp_fmt = f"{self._date_fmt} %H:%M:%S"
        lines = [
            "INCOME & EXPENDITURE TRACKER - TRANSACTION REPORT",
            f"Generated: {datetime.now().strftime(stamp_fmt)}",
            f"View: {view_label} | Currency: {curr} | Date Format: {self._date_fmt_label}",
            f"Total Income:      {self._format_amount(income)}",
            f"Total Expenditure: {self._format_amount(expenditure)}",
            f"Net Balance:       {self._format_amount(balance)}",
            "=" * 98,
            f"{'ID':<5} {'Date':<10} {'Type':<11} {'Category':<16} {'Amount':>14}  Description",
            "-" * 98,
        ]
        for tx_id, date_str, tx_type, category, amount, description in rows:
            desc = str(description or "")[:MAX_DESC_LEN]
            # Wrap long descriptions onto continuation lines aligned under the Description column.
            desc_chunks = [desc[i : i + 36] for i in range(0, max(1, len(desc)), 36)]
            amt_disp = self._format_amount(float(amount))
            lines.append(
                f"{int(tx_id):<5} {str(date_str):<10} {str(tx_type):<11} "
                f"{str(category)[:16]:<16} {amt_disp:>14}  {desc_chunks[0]}"
            )
            for extra in desc_chunks[1:]:
                lines.append(f"{'':<60}  {extra}")
        lines.append("=" * 98)
        return lines

    def export_current_view_pdf(self) -> None:
        """Export the active view's financial summary and transactions to a PDF file."""
        self._destroy_inline_editor()
        lines = self._build_current_view_report_lines()
        if lines is None:
            return
        safe_mode = self.view_mode_var.get().lower().replace(" ", "_")
        export_report_pdf(
            self,
            f"View Report ({self._view_label()})",
            f"finance_report_{safe_mode}.pdf",
            lines,
        )

    def print_current_view_report(self) -> None:
        """Format and print a report of the summary and transactions for the active view."""
        self._destroy_inline_editor()
        lines = self._build_current_view_report_lines()
        if lines is None:
            return
        print_text_report(self, f"Report ({self._view_label()})", "\n".join(lines))

    def export_csv(self) -> None:
        """Export currently filtered view transactions to a CSV file."""
        self._destroy_inline_editor()
        parsed_dates = self._get_validated_date_filters()
        if parsed_dates is None:
            return
        start_dt, end_dt = parsed_dates

        file_path = filedialog.asksaveasfilename(
            title="Export Transactions to CSV",
            defaultextension=".csv",
            filetypes=[("CSV files", "*.csv"), ("All files", "*.*")],
            initialfile="transactions.csv",
        )
        if not file_path:
            return

        rows = self.db.fetch_transactions(
            view_mode=self.view_mode_var.get(),
            reference_dt=self.reference_dt,
            type_filter=self.filter_var.get(),
            start_dt=start_dt,
            end_dt=end_dt,
            category_filter=self.category_filter_var.get(),
            search_query=self.search_var.get(),
            date_fmt=self._date_fmt,
        )
        try:
            with open(file_path, mode="w", newline="", encoding="utf-8") as f:
                writer = csv.writer(f)
                writer.writerow(["date", "type", "category", "amount", "description"])
                for _tx_id, date_str, tx_type, category, amount, description in rows:
                    writer.writerow(
                        [
                            date_str,
                            tx_type,
                            category,
                            f"{amount:.2f}",
                            str(description or "")[:MAX_DESC_LEN],
                        ]
                    )
            messagebox.showinfo(
                "Export Complete", f"Exported {len(rows)} transactions to:\n{file_path}"
            )
        except OSError as exc:
            messagebox.showerror("Export Error", f"Failed to write CSV file:\n{exc}")

    def import_csv(self) -> None:
        """Import valid transaction rows from a chosen CSV file."""
        self._destroy_inline_editor()
        file_path = filedialog.askopenfilename(
            title="Import Transactions from CSV",
            filetypes=[("CSV files", "*.csv"), ("All files", "*.*")],
        )
        if not file_path:
            return

        imported_count = 0
        skipped_count = 0

        try:
            # utf-8-sig strips any UTF-8 BOM exported by spreadsheet tools like Excel.
            with open(file_path, mode="r", newline="", encoding="utf-8-sig") as f:
                reader = csv.DictReader(f)
                if not reader.fieldnames:
                    messagebox.showerror("Import Error", "The selected CSV file is empty.")
                    return

                normalized_headers = {
                    name.strip().lower(): name for name in reader.fieldnames if name
                }
                required = {"date", "type", "amount"}
                if not required.issubset(normalized_headers.keys()):
                    messagebox.showerror(
                        "Invalid CSV Columns",
                        "CSV must contain at least 'date', 'type', and 'amount' columns.",
                    )
                    return

                for row in reader:
                    try:
                        raw_date = (row.get(normalized_headers["date"]) or "").strip()
                        raw_type = (
                            (row.get(normalized_headers["type"]) or "")
                            .strip()
                            .capitalize()
                        )
                        raw_cat = (
                            row.get(normalized_headers.get("category", ""), "") or ""
                        ).strip() or "General"
                        raw_amt = _strip_currency_symbols(
                            row.get(normalized_headers["amount"]) or ""
                        )
                        raw_desc = (
                            (row.get(normalized_headers.get("description", ""), "") or "")
                            .strip()[:MAX_DESC_LEN]
                        )

                        parsed_dt = parse_display_date(raw_date, date_fmt=self._date_fmt)
                        normalized_date = parsed_dt.strftime(self._date_fmt)
                        if raw_type not in ("Income", "Expenditure"):
                            raise ValueError("Invalid type")

                        amount = float(raw_amt)
                        if amount < 0:
                            raise ValueError("Negative amount")

                        self.db.add_transaction(
                            normalized_date, raw_type, raw_cat, amount, raw_desc
                        )
                        imported_count += 1
                    except (ValueError, TypeError):
                        skipped_count += 1

            self.refresh_data()
            messagebox.showinfo(
                "Import Complete",
                f"Imported: {imported_count} transaction(s)\nSkipped (invalid rows): {skipped_count}",
            )
        except (OSError, csv.Error) as exc:
            messagebox.showerror("Import Error", f"Failed to read CSV file:\n{exc}")

    def refresh_data(self) -> None:
        """Refresh table rows, summary figures, status bar, and open child dialogs."""
        parsed_dates = self._get_validated_date_filters()
        if parsed_dates is None:
            return
        start_dt, end_dt = parsed_dates

        self._destroy_inline_editor()
        self._raw_amounts.clear()
        self._update_column_headings()

        for item in self.tree.get_children():
            self.tree.delete(item)

        view_mode = normalize_view_mode(self.view_mode_var.get())
        self.view_mode_var.set(view_mode)
        type_filter = self.filter_var.get()
        category_filter = self.category_filter_var.get()
        search_query = self.search_var.get()

        view_label = self._view_label()
        curr = self.currency_var.get()
        self.summary_title_var.set(f"Financial Summary — {view_label}")
        self.status_view_var.set(
            f"Current View: {view_label} | Currency: {curr} ({self._date_fmt_label})"
        )
        self.status_records_var.set(
            f"Total Database Records: {self.db.get_total_record_count()}"
        )

        rows = self.db.fetch_transactions(
            view_mode=view_mode,
            reference_dt=self.reference_dt,
            type_filter=type_filter,
            start_dt=start_dt,
            end_dt=end_dt,
            category_filter=category_filter,
            search_query=search_query,
            date_fmt=self._date_fmt,
        )
        for tx_id, date_str, tx_type, category, amount, description in rows:
            numeric_amount = float(amount)
            tx_id_int = int(tx_id)
            self._raw_amounts[tx_id_int] = numeric_amount
            self.tree.insert(
                "",
                tk.END,
                iid=str(tx_id_int),
                values=(
                    date_str,
                    tx_type,
                    category,
                    self._format_amount(numeric_amount),
                    str(description or "")[:MAX_DESC_LEN],
                ),
            )

        if self._sort_col is not None:
            item_ids = list(self.tree.get_children(""))

            def sort_key(item_id: str):
                tx_id = int(item_id)
                vals = self.tree.item(item_id, "values")
                if self._sort_col == "date":
                    return parse_display_date(str(vals[0]), date_fmt=self._date_fmt)
                if self._sort_col == "amount":
                    return self._raw_amounts.get(tx_id, 0.0)
                col_idx = self.COLUMNS.index(self._sort_col)
                return str(vals[col_idx]).lower()

            item_ids.sort(key=sort_key, reverse=self._sort_desc)
            for index, item_id in enumerate(item_ids):
                self.tree.move(item_id, "", index)

        income, expenditure, balance = self.db.get_summary(
            view_mode=view_mode,
            reference_dt=self.reference_dt,
            type_filter=type_filter,
            start_dt=start_dt,
            end_dt=end_dt,
            category_filter=category_filter,
            search_query=search_query,
            date_fmt=self._date_fmt,
        )
        self.income_var.set(self._format_amount(income))
        self.expense_var.set(self._format_amount(expenditure))
        self.balance_var.set(self._format_amount(balance))
        self.balance_label.configure(
            foreground="#c62828" if balance < 0 else self._default_balance_fg
        )

        # Keep open child analytics windows synchronized with updated data and filters.
        if self._monthly_dialog is not None and self._monthly_dialog.winfo_exists():
            self._monthly_dialog.reload()

        if self._chart_dialog is not None and self._chart_dialog.winfo_exists():
            self._chart_dialog.reload()

    def open_help_dialog(self) -> None:
        """Open the Help Contents dialog."""
        HelpDialog(self)

    def show_about(self) -> None:
        """Display the About dialog with app icon, version, copyright, and database info."""
        db_path, db_size_bytes = self.db.get_database_info()

        about_win = tk.Toplevel(self)
        about_win.title("About")
        about_win.resizable(False, False)
        about_win.transient(self)
        apply_compact_dialog_fonts(about_win)
        about_win.bind("<Escape>", lambda _e: about_win.destroy())

        frame = ttk.Frame(about_win, padding=16)
        frame.pack(fill=tk.BOTH, expand=True)

        header = ttk.Frame(frame)
        header.pack(fill=tk.X, pady=(0, 12))

        if os.path.exists(icon_path):
            try:
                about_icon = tk.PhotoImage(file=icon_path)
                # Hold a reference on the window so Tk does not garbage-collect the image.
                about_win._about_icon = about_icon  # type: ignore[attr-defined]
                ttk.Label(header, image=about_icon).pack(
                    side=tk.LEFT, padx=(0, 14), anchor=tk.N
                )
            except tk.TclError:
                pass

        ttk.Label(
            header,
            text=f"Income & Expenditure Tracker\nVersion {APP_VERSION}\n\nCopyright © {COPYRIGHT_YEAR} Kira Herdman",
            justify=tk.LEFT,
        ).pack(side=tk.LEFT, anchor=tk.W)

        ttk.Label(
            frame,
            text=f"Database Location:\n{db_path}\n\nDatabase Size: {format_file_size(db_size_bytes)}",
            font=("TkDefaultFont", 8),
            foreground="#444444",
            justify=tk.LEFT,
        ).pack(anchor=tk.W, pady=(0, 14))

        ttk.Button(frame, text="OK", command=about_win.destroy).pack(anchor=tk.E)

        about_win.bind("<Return>", lambda _e: about_win.destroy())
        about_win.focus_set()
        if self.winfo_viewable():
            about_win.wait_visibility()
        if about_win.winfo_exists() and about_win.winfo_viewable():
            try:
                about_win.grab_set()
            except tk.TclError:
                pass
        about_win.wait_window(about_win)

    def on_close(self) -> None:
        """Clean up dialogs, close the SQLite database, and exit the application."""
        self._destroy_inline_editor()
        if self._monthly_dialog is not None and self._monthly_dialog.winfo_exists():
            self._monthly_dialog.close_dialog()
        if self._chart_dialog is not None and self._chart_dialog.winfo_exists():
            self._chart_dialog.close_dialog()
        self.db.close()
        self.destroy()


def main() -> None:
    """Initialize database and start the Tkinter event loop."""
    db = FinanceDatabase(get_data_db_path("finance_tracker.db"))
    app = FinanceApp(db)
    app.protocol("WM_DELETE_WINDOW", app.on_close)
    app.mainloop()


if __name__ == "__main__":
    main()