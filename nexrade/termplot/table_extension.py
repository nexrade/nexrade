"""
Table Extension for Termplot
Adds table plotting capability to nexrade.termplot
"""

import nexrade.termplot as plt
from . import _utility as ut


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def _paint(text, color=None, background=None, style=None):
    """Wrap a string with ANSI color / background / style codes.

    Accepts the same color vocabulary as the rest of termplot: named colors
    ("cyan", "red", "default"), brighter variants ("green+"), integer 0-255
    codes, or (r, g, b) tuples. ``style`` is a single style name like "bold"
    or a space-separated combination ("bold italic").

    Any argument that is ``None`` or "default" is treated as no-op so the
    caller can pass through optional parameters without branching.
    """
    if color in (None, "default", ut.no_color):
        color = ut.no_color
    if background in (None, "default", ut.no_color):
        background = ut.no_color
    if style in (None, "default", ut.no_style):
        style = ut.no_style
    # apply_ansi: character 0 = background, 1 = foreground, 2 = style
    text = ut.apply_ansi(text, background, 0)
    text = ut.apply_ansi(text, color, 1)
    text = ut.apply_ansi(text, style, 2)
    return text


def _is_number(cell):
    """Return True if a cell should be right-aligned as a number."""
    if isinstance(cell, (int, float)):
        return True
    if isinstance(cell, str):
        stripped = (cell.replace('.', '').replace('-', '')
                        .replace('+', '').replace(',', '')
                        .replace('$', '').replace(' ', ''))
        return stripped.isdigit()
    return False


# --------------------------------------------------------------------------- #
# Public API
# --------------------------------------------------------------------------- #
def table(data, headers=None, title=None, column_widths=None, style="box",
          color=None, background=None,
          border_color=None, header_color=None, header_bg=None,
          title_color=None, text_style=None,
          positive_color=None, negative_color=None,
          align=None):
    """
    Display a table with styled borders, colors, and backgrounds.

    Args:
        data: List of lists or list of dicts.
        headers: Column headers (auto-detected from dict keys if not given).
        title: Optional table title shown above the header row.
        column_widths: List of column widths (auto-calculated if not given).
        style: Border style - "box" (Unicode, default), "ascii" (safe), or
            "double" (Unicode).
        color: Foreground (text) color for data cells. Any termplot color
            name ("cyan", "green+", "default"), integer 0-255, or
            (r, g, b) tuple. ``None`` / "default" leaves the text terminal-default.
        background: Background color applied to data cells (same vocabulary).
        border_color: Foreground color for the box-drawing characters.
        header_color: Foreground color for the header text.
        header_bg: Background color for the header row.
        title_color: Foreground color for the title.
        text_style: Text style ("bold", "dim", "italic", "underline",
            "inverted", "strike", "flash", "double-underline", or any
            space-separated combo). Applied to data cells.
        positive_color: Auto color for cells starting with "+" (or "$+").
        negative_color: Auto color for cells starting with "-" (or "$-").
        align: "auto" (default) right-aligns numbers, "left" / "right" /
            "center" force a single alignment for every data cell.

    Returns:
        The fully formatted table as a single newline-separated string,
        ready to ``print()`` or feed to ``plt.plain_text()`` for rendering
        inside a subplot cell.

    Example:
        import nexrade.termplot as plt

        data = [
            ["BTC", "$65,000", "+2.4%"],
            ["ETH", "$3,500",  "-0.8%"],
        ]
        print(plt.table(data, headers=["Ticker", "Price", "24h"],
                        title="Market",
                        style="box",
                        border_color="cyan",
                        header_color="white",
                        header_bg="blue+",
                        positive_color="green+",
                        negative_color="red+",
                        text_style="bold"))
    """

    # ---- Normalize data -------------------------------------------------- #
    if data and isinstance(data[0], dict):
        if headers is None:
            headers = list(data[0].keys())
        data = [[row[h] for h in headers] for row in data]

    if headers is None:
        headers = [f"Col{i + 1}" for i in range(len(data[0]) if data else 0)]

    # ---- Column widths --------------------------------------------------- #
    if column_widths is None:
        column_widths = [len(str(h)) for h in headers]
        for row in data:
            for i, cell in enumerate(row):
                column_widths[i] = max(column_widths[i], len(str(cell)))
        column_widths = [w + 2 for w in column_widths]

    # ---- Border glyphs --------------------------------------------------- #
    if style == "box":
        borders = {
            'tl': '┌', 'tr': '┐', 'bl': '└', 'br': '┘',
            'h': '─', 'v': '│',
            'lt': '├', 'rt': '┤', 'tt': '┬', 'bt': '┴', 'cross': '┼',
        }
    elif style == "double":
        borders = {
            'tl': '╔', 'tr': '╗', 'bl': '╚', 'br': '╝',
            'h': '═', 'v': '║',
            'lt': '╠', 'rt': '╣', 'tt': '╦', 'bt': '╩', 'cross': '╬',
        }
    else:  # ascii — Windows cmd.exe safe
        borders = {
            'tl': '+', 'tr': '+', 'bl': '+', 'br': '+',
            'h': '-', 'v': '|',
            'lt': '+', 'rt': '+', 'tt': '+', 'bt': '+', 'cross': '+',
        }

    def _border(ch):
        """Paint a single border glyph with the configured border color."""
        return _paint(ch, color=border_color) if border_color else ch

    def _strip_ansi(s):
        """Remove ANSI escapes so width math stays correct after coloring."""
        if ut.ansi_begin in s:
            return ut.uncolorize(s)
        return s

    lines = []

    # ---- Top border ------------------------------------------------------ #
    top = _border(borders['tl'])
    for i, w in enumerate(column_widths):
        top += _border(borders['h'] * w)
        if i < len(column_widths) - 1:
            top += _border(borders['tt'])
    top += _border(borders['tr'])
    lines.append(top)

    # ---- Title ----------------------------------------------------------- #
    if title:
        total_width = sum(column_widths) + len(column_widths) - 1
        centered = title.center(total_width)
        title_line = _border(borders['v']) + _paint(centered, color=title_color) + _border(borders['v'])
        lines.append(title_line)

        sep = _border(borders['lt'])
        for i, w in enumerate(column_widths):
            sep += _border(borders['h'] * w)
            if i < len(column_widths) - 1:
                sep += _border(borders['cross'])
        sep += _border(borders['rt'])
        lines.append(sep)

    # ---- Header row ------------------------------------------------------ #
    header_line = _border(borders['v'])
    for h, w in zip(headers, column_widths):
        padded = str(h).center(w)
        # If we paint the header, recompute padding against the uncolored
        # width so the rendered column stays the same width as the data.
        if header_color or header_bg:
            colored = _paint(padded, color=header_color, background=header_bg)
        else:
            colored = padded
        header_line += colored + _border(borders['v'])
    lines.append(header_line)

    # ---- Separator after header ----------------------------------------- #
    sep = _border(borders['lt'])
    for i, w in enumerate(column_widths):
        sep += _border(borders['h'] * w)
        if i < len(column_widths) - 1:
            sep += _border(borders['cross'])
    sep += _border(borders['rt'])
    lines.append(sep)

    # ---- Data rows ------------------------------------------------------- #
    for row in data:
        row_line = _border(borders['v'])
        for cell, w in zip(row, column_widths):
            cell_str = str(cell)

            # Pick a per-cell color: positive/negative auto-color wins when
            # the value starts with +/-, otherwise fall back to ``color``.
            cell_color = color
            if positive_color and (cell_str.startswith('+')
                                   or cell_str.startswith(' $+')
                                   or cell_str.startswith('$+')):
                cell_color = positive_color
            elif negative_color and (cell_str.startswith('-')
                                     or cell_str.startswith(' $-')
                                     or cell_str.startswith('$-')):
                cell_color = negative_color

            # Alignment: caller-forced wins, otherwise numbers go right.
            if align == "left":
                padded = cell_str.ljust(w)
            elif align == "right":
                padded = cell_str.rjust(w)
            elif align == "center":
                padded = cell_str.center(w)
            else:  # auto
                padded = cell_str.rjust(w) if _is_number(cell) else cell_str.ljust(w)

            # If we end up coloring the cell, redo the padding against the
            # stripped (no-ANSI) width so the visual column width matches
            # the other rows.
            if cell_color or background or text_style:
                if len(_strip_ansi(padded)) != w:
                    if align == "center":
                        padded = cell_str.center(w)
                    elif _is_number(cell) or align == "right":
                        padded = cell_str.rjust(w)
                    else:
                        padded = cell_str.ljust(w)
                colored = _paint(padded, color=cell_color,
                                 background=background, style=text_style)
                row_line += colored
            else:
                row_line += padded
            row_line += _border(borders['v'])
        lines.append(row_line)

    # ---- Bottom border --------------------------------------------------- #
    bottom = _border(borders['bl'])
    for i, w in enumerate(column_widths):
        bottom += _border(borders['h'] * w)
        if i < len(column_widths) - 1:
            bottom += _border(borders['bt'])
    bottom += _border(borders['br'])
    lines.append(bottom)

    return "\n".join(lines)


def table_plot(data, headers=None, title=None, column_widths=None, style="box",
               **kwargs):
    """
    Create a table and return the formatted text.
    Alias for table() — forwards every styling kwarg through.
    """
    return table(data, headers, title, column_widths, style, **kwargs)


# Example usage
if __name__ == "__main__":
    print("Testing table function with styled borders")
    print()

    # Example 1: Trading positions with box style
    print("Example 1: Box Style (like chart borders)")
    print("-" * 60)
    data1 = [
        [1, "LONG", "$44,500", "0.500", "$+367"],
        [2, "SHORT", "$45,200", "0.300", "$-10"],
        [3, "LONG", "$44,800", "1.000", "$+435"],
    ]
    headers1 = ["ID", "Type", "Entry", "Size", "PnL"]

    # Note: Box style uses Unicode - may not display in Windows cmd
    # Use style="ascii" for Windows cmd.exe
    try:
        table_text = table(data1, headers1, title="Open Positions", style="box")
        print(table_text)
    except UnicodeEncodeError:
        print("Box style not supported in this terminal")
        print("Using ASCII style instead:")
        table_text = table(data1, headers1, title="Open Positions", style="ascii")
        print(table_text)
    print()

    # Example 2: ASCII style (Windows cmd safe)
    print("Example 2: ASCII Style (Windows cmd.exe safe)")
    print("-" * 60)
    data2 = [
        {"Exchange": "Binance", "Volume": "1,500M", "Share": "38.7%"},
        {"Exchange": "Coinbase", "Volume": "850M", "Share": "21.9%"},
        {"Exchange": "Kraken", "Volume": "450M", "Share": "11.6%"},
    ]

    table_text = table(data2, title="Exchange Volumes", style="ascii")
    print(table_text)
    print()

    # Example 3: Colored — same call signature, just pass color kwargs.
    print("Example 3: Colored table")
    print("-" * 60)
    print(table(
        data1, headers1, title="Open Positions", style="ascii",
        border_color="cyan",
        header_color="white", header_bg="blue+",
        title_color="yellow",
        positive_color="green+", negative_color="red+",
        text_style="bold",
    ))
    print()

    print("Usage:")
    print("  import nexrade.termplot as plt")
    print('  table_text = plt.table(data, headers, title="Title", style="box")')
    print("  print(table_text)")
    print()
    print("Styles: 'box' (Unicode), 'ascii' (safe), 'double' (Unicode)")
    print("Color kwargs: color, background, border_color, header_color,")
    print("              header_bg, title_color, text_style, positive_color,")
    print("              negative_color")
