"""
Enhanced Styled Table with Colors and Backgrounds
Adds color, style, and background color support to tables
"""

import nexrade.termplot as plt


# ANSI color codes
COLORS = {
    # Foreground colors
    'black': '\033[30m',
    'red': '\033[31m',
    'green': '\033[32m',
    'yellow': '\033[33m',
    'blue': '\033[34m',
    'magenta': '\033[35m',
    'cyan': '\033[36m',
    'white': '\033[37m',
    'bright_black': '\033[90m',
    'bright_red': '\033[91m',
    'bright_green': '\033[92m',
    'bright_yellow': '\033[93m',
    'bright_blue': '\033[94m',
    'bright_magenta': '\033[95m',
    'bright_cyan': '\033[96m',
    'bright_white': '\033[97m',

    # Background colors
    'bg_black': '\033[40m',
    'bg_red': '\033[41m',
    'bg_green': '\033[42m',
    'bg_yellow': '\033[43m',
    'bg_blue': '\033[44m',
    'bg_magenta': '\033[45m',
    'bg_cyan': '\033[46m',
    'bg_white': '\033[47m',
    'bg_bright_black': '\033[100m',
    'bg_bright_red': '\033[101m',
    'bg_bright_green': '\033[102m',
    'bg_bright_yellow': '\033[103m',
    'bg_bright_blue': '\033[104m',
    'bg_bright_magenta': '\033[105m',
    'bg_bright_cyan': '\033[106m',
    'bg_bright_white': '\033[107m',

    # Styles
    'bold': '\033[1m',
    'dim': '\033[2m',
    'italic': '\033[3m',
    'underline': '\033[4m',
    'reset': '\033[0m',
}


def table_colored(data, headers=None, title=None,
                 border_style="box",
                 border_color="cyan",
                 header_color="bright_white",
                 header_bg="bg_blue",
                 title_color="bright_yellow",
                 data_color=None,
                 positive_color="bright_green",
                 negative_color="bright_red"):
    """
    Create a colored table with styled borders and backgrounds

    Args:
        data: List of lists or list of dicts
        headers: Column headers
        title: Table title
        border_style: "box", "double", or "ascii"
        border_color: Border color name
        header_color: Header text color
        header_bg: Header background color
        title_color: Title text color
        data_color: Data text color (None for default)
        positive_color: Color for positive numbers (starting with +)
        negative_color: Color for negative numbers (starting with -)

    Example:
        data = [[1, "LONG", 100, "+367.25"], [2, "SHORT", 105, "-10.35"]]
        table = table_colored(data, ["ID", "Type", "Entry", "PnL"],
                             title="Positions",
                             border_color="cyan",
                             header_bg="bg_blue")
    """

    # Handle dict data
    if data and isinstance(data[0], dict):
        if headers is None:
            headers = list(data[0].keys())
        data = [[row[h] for h in headers] for row in data]

    # Auto-detect headers
    if headers is None:
        headers = [f"Col{i+1}" for i in range(len(data[0]) if data else 0)]

    # Calculate column widths
    column_widths = [len(str(h)) for h in headers]
    for row in data:
        for i, cell in enumerate(row):
            column_widths[i] = max(column_widths[i], len(str(cell)))
    column_widths = [w + 2 for w in column_widths]

    # Define border characters
    if border_style == "box":
        borders = {
            'tl': '┌', 'tr': '┐', 'bl': '└', 'br': '┘',
            'h': '─', 'v': '│',
            'lt': '├', 'rt': '┤', 'tt': '┬', 'bt': '┴', 'cross': '┼'
        }
    elif border_style == "double":
        borders = {
            'tl': '╔', 'tr': '╗', 'bl': '╚', 'br': '╝',
            'h': '═', 'v': '║',
            'lt': '╠', 'rt': '╣', 'tt': '╦', 'bt': '╩', 'cross': '╬'
        }
    else:  # ascii
        borders = {
            'tl': '+', 'tr': '+', 'bl': '+', 'br': '+',
            'h': '-', 'v': '|',
            'lt': '+', 'rt': '+', 'tt': '+', 'bt': '+', 'cross': '+'
        }

    # Color codes
    border_c = COLORS.get(border_color, '')
    header_c = COLORS.get(header_color, '')
    header_bg_c = COLORS.get(header_bg, '')
    title_c = COLORS.get(title_color, '')
    data_c = COLORS.get(data_color, '') if data_color else ''
    pos_c = COLORS.get(positive_color, '')
    neg_c = COLORS.get(negative_color, '')
    reset = COLORS['reset']

    lines = []

    # Top border
    top_line = border_c + borders['tl']
    for i, w in enumerate(column_widths):
        top_line += borders['h'] * w
        if i < len(column_widths) - 1:
            top_line += borders['tt']
    top_line += borders['tr'] + reset
    lines.append(top_line)

    # Title
    if title:
        total_width = sum(column_widths) + len(column_widths) - 1
        title_line = (border_c + borders['v'] + reset +
                     title_c + title.center(total_width) + reset +
                     border_c + borders['v'] + reset)
        lines.append(title_line)

        # Separator after title
        sep_line = border_c + borders['lt']
        for i, w in enumerate(column_widths):
            sep_line += borders['h'] * w
            if i < len(column_widths) - 1:
                sep_line += borders['cross']
        sep_line += borders['rt'] + reset
        lines.append(sep_line)

    # Header row
    header_line = border_c + borders['v'] + reset
    for h, w in zip(headers, column_widths):
        header_line += header_bg_c + header_c + str(h).center(w) + reset
        header_line += border_c + borders['v'] + reset
    lines.append(header_line)

    # Separator after header
    sep_line = border_c + borders['lt']
    for i, w in enumerate(column_widths):
        sep_line += borders['h'] * w
        if i < len(column_widths) - 1:
            sep_line += borders['cross']
    sep_line += borders['rt'] + reset
    lines.append(sep_line)

    # Data rows
    for row in data:
        row_line = border_c + borders['v'] + reset
        for cell, w in zip(row, column_widths):
            cell_str = str(cell)

            # Apply color based on value
            if cell_str.startswith('+') or (cell_str.startswith('$+') and len(cell_str) > 2):
                color = pos_c
            elif cell_str.startswith('-') or (cell_str.startswith('$-') and len(cell_str) > 2):
                color = neg_c
            else:
                color = data_c

            # Right-align numbers
            if isinstance(cell, (int, float)) or (isinstance(cell, str) and
                cell.replace('.', '').replace('-', '').replace('+', '').replace(',', '').replace('$', '').strip().replace(' ', '').isdigit()):
                row_line += color + cell_str.rjust(w) + reset
            else:
                row_line += color + cell_str.ljust(w) + reset

            row_line += border_c + borders['v'] + reset
        lines.append(row_line)

    # Bottom border
    bottom_line = border_c + borders['bl']
    for i, w in enumerate(column_widths):
        bottom_line += borders['h'] * w
        if i < len(column_widths) - 1:
            bottom_line += borders['bt']
    bottom_line += borders['br'] + reset
    lines.append(bottom_line)

    return "\n".join(lines)


# Example usage
if __name__ == "__main__":

    print("="*80)
    print("COLORED TABLE EXAMPLES")
    print("="*80)
    print()

    # Example 1: Trading positions with colors
    print("Example 1: Trading Positions (Colors for PnL)")
    print("-"*80)

    positions = [
        [1, "LONG", "$44,500", "0.500", "$+367.25"],
        [2, "SHORT", "$45,200", "0.300", "$-10.35"],
        [3, "LONG", "$44,800", "1.000", "$+434.50"],
        [4, "LONG", "$44,950", "0.750", "$+213.38"],
    ]
    headers = ["ID", "Type", "Entry", "Size", "PnL"]

    try:
        print(table_colored(positions, headers, title="Open Positions",
                          border_style="box",
                          border_color="cyan",
                          header_color="bright_white",
                          header_bg="bg_blue",
                          title_color="bright_yellow"))
    except UnicodeEncodeError:
        print("Unicode colors not supported in this terminal")
        print("Use Windows Terminal or WSL for colored output")

    print()

    # Example 2: Market stats with different colors
    print("Example 2: Market Statistics (Custom colors)")
    print("-"*80)

    market = [
        ["Current", "$45,234.50"],
        ["24h High", "$45,890.20"],
        ["24h Low", "$44,123.45"],
        ["Change", "$+234.50"],
    ]

    try:
        print(table_colored(market, ["Metric", "Value"],
                          title="Market Info",
                          border_style="double",
                          border_color="green",
                          header_color="bright_white",
                          header_bg="bg_green",
                          title_color="bright_cyan"))
    except UnicodeEncodeError:
        print("Use Windows Terminal for colored output")

    print()
    print("="*80)
    print("Available colors: black, red, green, yellow, blue, magenta, cyan, white")
    print("                  bright_* versions, bg_* for backgrounds")
    print("Styles: box (Unicode), double (Unicode), ascii (safe)")
