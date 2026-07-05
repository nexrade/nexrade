"""
Text Plot - Render text content inside a plot border
This is a workaround to display tables inside termplot subplot borders
"""

def text_plot(lines, title="", width=50, height=20):
    """
    Create a text-based plot that mimics termplot's plot border

    Args:
        lines: List of text lines to display
        title: Plot title
        width: Plot width in characters
        height: Plot height in lines

    Returns:
        String with bordered text area
    """
    import re
    result = []

    # Title bar
    if title:
        title_pad = (width - len(title) - 2) // 2
        title_line = " " * title_pad + title + " " * (width - len(title) - title_pad - 2)
        result.append("       " + title_line)

    # Top border
    result.append("       ┌" + "─" * (width - 2) + "┐")

    # Content area
    for i in range(height):
        if i < len(lines):
            line = lines[i]
            # Calculate visible length (without ANSI codes)
            clean_line = re.sub(r'\x1b\[[0-9;]+m', '', line)
            visible_len = len(clean_line)

            # Pad to fit width based on visible length
            padding_needed = width - 4 - visible_len
            if padding_needed > 0:
                line = line + " " * padding_needed

            result.append("       │ " + line + " │")
        else:
            result.append("       │" + " " * (width - 2) + "│")

    # Bottom border
    result.append("       └" + "─" * (width - 2) + "┘")

    return "\n".join(result)


def create_table_plot(data, headers, title="", width=50, height=20,
                      border_color="cyan", header_bg="bg_blue",
                      header_color="bright_white", positive_color="bright_green",
                      negative_color="bright_red"):
    """
    Create a colored table formatted as text plot

    Args:
        data: List of lists (table rows)
        headers: List of column headers
        title: Table title
        width: Plot width
        height: Plot height
        border_color: Border color (cyan, green, yellow, etc.)
        header_bg: Header background (bg_blue, bg_green, etc.)
        header_color: Header text color
        positive_color: Color for positive numbers
        negative_color: Color for negative numbers

    Returns:
        Text plot string with colors
    """
    # ANSI color codes
    colors = {
        "cyan": "\033[36m", "green": "\033[32m", "yellow": "\033[33m",
        "magenta": "\033[35m", "blue": "\033[34m", "red": "\033[31m",
        "bright_cyan": "\033[96m", "bright_green": "\033[92m",
        "bright_yellow": "\033[93m", "bright_red": "\033[91m",
        "bright_blue": "\033[94m", "bright_white": "\033[97m",
        "bg_blue": "\033[44m", "bg_green": "\033[42m",
        "bg_cyan": "\033[46m", "bg_yellow": "\033[43m",
        "bg_magenta": "\033[45m", "reset": "\033[0m"
    }

    border_code = colors.get(border_color, "\033[36m")
    header_bg_code = colors.get(header_bg, "\033[44m")
    header_color_code = colors.get(header_color, "\033[97m")
    pos_code = colors.get(positive_color, "\033[92m")
    neg_code = colors.get(negative_color, "\033[91m")
    reset = colors["reset"]

    # Calculate column widths
    col_widths = [len(h) for h in headers]
    for row in data:
        for i, cell in enumerate(row):
            if i < len(col_widths):
                # Strip color codes for width calculation
                import re
                clean_cell = re.sub(r'\x1b\[[0-9;]+m', '', str(cell))
                col_widths[i] = max(col_widths[i], len(clean_cell))

    # Build table lines
    lines = []

    # Header separator
    header_sep = border_code + "┌" + "┬".join("─" * (w + 2) for w in col_widths) + "┐" + reset
    lines.append(header_sep)

    # Headers with background
    header_row = border_code + "│" + reset
    for i, h in enumerate(headers):
        header_row += header_bg_code + header_color_code + f" {h:<{col_widths[i]}} " + reset + border_code + "│" + reset
    lines.append(header_row)

    # Header bottom
    lines.append(border_code + "├" + "┼".join("─" * (w + 2) for w in col_widths) + "┤" + reset)

    # Data rows
    for row in data:
        data_row = border_code + "│" + reset
        for i, cell in enumerate(row):
            if i < len(col_widths):
                cell_str = str(cell)

                # Color positive/negative numbers
                import re
                clean_cell = re.sub(r'\x1b\[[0-9;]+m', '', cell_str)

                # Pad the clean cell first
                padded_clean = f"{clean_cell:<{col_widths[i]}}"

                # Then apply color
                if clean_cell.startswith('+') or clean_cell.startswith('$+'):
                    colored_cell = pos_code + padded_clean + reset
                elif clean_cell.startswith('-') or clean_cell.startswith('$-'):
                    colored_cell = neg_code + padded_clean + reset
                else:
                    colored_cell = padded_clean

                data_row += " " + colored_cell + " " + border_code + "│" + reset
        lines.append(data_row)

    # Bottom border
    lines.append(border_code + "└" + "┴".join("─" * (w + 2) for w in col_widths) + "┘" + reset)

    return text_plot(lines, title=title, width=width, height=height)
