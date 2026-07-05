"""
Styled Table Extension for Termplot
Adds styled table with box-drawing borders matching chart aesthetics
"""

def table_styled(data, headers=None, title=None, column_widths=None, style="box"):
    """
    Display a table with styled borders (box-drawing characters)

    Args:
        data: List of lists or list of dicts
        headers: List of column headers
        title: Optional table title
        column_widths: List of column widths (auto-calculated if not provided)
        style: Border style - "box" (Unicode), "ascii" (standard), or "double"

    Example:
        data = [["LONG", 44500, 0.5, 367.25]]
        headers = ["Type", "Entry", "Size", "PnL"]
        table = table_styled(data, headers, title="Positions", style="box")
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
    if column_widths is None:
        column_widths = [len(str(h)) for h in headers]
        for row in data:
            for i, cell in enumerate(row):
                column_widths[i] = max(column_widths[i], len(str(cell)))
        column_widths = [w + 2 for w in column_widths]

    # Define border characters
    if style == "box":
        # Box-drawing characters (Unicode)
        borders = {
            'tl': '┌', 'tr': '┐', 'bl': '└', 'br': '┘',
            'h': '─', 'v': '│',
            'lt': '├', 'rt': '┤', 'tt': '┬', 'bt': '┴', 'cross': '┼'
        }
    elif style == "double":
        # Double-line box
        borders = {
            'tl': '╔', 'tr': '╗', 'bl': '╚', 'br': '╝',
            'h': '═', 'v': '║',
            'lt': '╠', 'rt': '╣', 'tt': '╦', 'bt': '╩', 'cross': '╬'
        }
    else:  # ascii
        # ASCII fallback
        borders = {
            'tl': '+', 'tr': '+', 'bl': '+', 'br': '+',
            'h': '-', 'v': '|',
            'lt': '+', 'rt': '+', 'tt': '+', 'bt': '+', 'cross': '+'
        }

    lines = []

    # Top border
    top_line = borders['tl']
    for i, w in enumerate(column_widths):
        top_line += borders['h'] * w
        if i < len(column_widths) - 1:
            top_line += borders['tt']
    top_line += borders['tr']
    lines.append(top_line)

    # Title (if provided)
    if title:
        total_width = sum(column_widths) + len(column_widths) - 1
        title_line = borders['v'] + title.center(total_width) + borders['v']
        lines.append(title_line)

        # Separator after title
        sep_line = borders['lt']
        for i, w in enumerate(column_widths):
            sep_line += borders['h'] * w
            if i < len(column_widths) - 1:
                sep_line += borders['cross']
        sep_line += borders['rt']
        lines.append(sep_line)

    # Header row
    header_line = borders['v']
    for h, w in zip(headers, column_widths):
        header_line += str(h).center(w)
        header_line += borders['v']
    lines.append(header_line)

    # Separator after header
    sep_line = borders['lt']
    for i, w in enumerate(column_widths):
        sep_line += borders['h'] * w
        if i < len(column_widths) - 1:
            sep_line += borders['cross']
    sep_line += borders['rt']
    lines.append(sep_line)

    # Data rows
    for row in data:
        row_line = borders['v']
        for cell, w in zip(row, column_widths):
            cell_str = str(cell)
            # Right-align numbers, left-align text
            if isinstance(cell, (int, float)) or (isinstance(cell, str) and cell.replace('.', '').replace('-', '').replace('+', '').replace(',', '').replace('$', '').strip().isdigit()):
                row_line += cell_str.rjust(w)
            else:
                row_line += cell_str.ljust(w)
            row_line += borders['v']
        lines.append(row_line)

    # Bottom border
    bottom_line = borders['bl']
    for i, w in enumerate(column_widths):
        bottom_line += borders['h'] * w
        if i < len(column_widths) - 1:
            bottom_line += borders['bt']
    bottom_line += borders['br']
    lines.append(bottom_line)

    return "\n".join(lines)


# Add to existing table function
def table(data, headers=None, title=None, column_widths=None, style=None):
    """
    Display a table with optional styling

    Args:
        data: List of lists or list of dicts
        headers: List of column headers
        title: Optional table title
        column_widths: List of column widths
        style: "box" for styled borders, None for plain ASCII

    Example:
        # Plain ASCII (old style)
        table(data, headers)

        # Styled with box borders (like charts)
        table(data, headers, style="box")
    """
    if style in ["box", "double", "ascii"]:
        return table_styled(data, headers, title, column_widths, style)
    else:
        # Original plain style
        return table_plain(data, headers, title, column_widths)


def table_plain(data, headers=None, title=None, column_widths=None):
    """Original plain ASCII table (backward compatible)"""
    # Handle dict data
    if data and isinstance(data[0], dict):
        if headers is None:
            headers = list(data[0].keys())
        data = [[row[h] for h in headers] for row in data]

    # Auto-detect headers
    if headers is None:
        headers = [f"Col{i+1}" for i in range(len(data[0]) if data else 0)]

    # Calculate column widths
    if column_widths is None:
        column_widths = [len(str(h)) for h in headers]
        for row in data:
            for i, cell in enumerate(row):
                column_widths[i] = max(column_widths[i], len(str(cell)))
        column_widths = [w + 2 for w in column_widths]

    lines = []

    # Title
    if title:
        total_width = sum(column_widths) + len(column_widths) - 1
        lines.append("=" * total_width)
        lines.append(title.center(total_width))
        lines.append("=" * total_width)

    # Header
    header_line = " ".join(str(h).ljust(w) for h, w in zip(headers, column_widths))
    lines.append(header_line)
    lines.append("-" * len(header_line))

    # Data rows
    for row in data:
        row_line = " ".join(str(cell).ljust(w) for cell, w in zip(row, column_widths))
        lines.append(row_line)

    return "\n".join(lines)


def table_plot(data, headers=None, title=None, column_widths=None, style=None):
    """Alias for table() function"""
    return table(data, headers, title, column_widths, style)


# Example usage
if __name__ == "__main__":
    print("Testing styled table functions")
    print()

    # Test data
    positions = [
        [1, "LONG", "$44,500.00", "0.500", "$+367.25"],
        [2, "SHORT", "$45,200.00", "0.300", "$-10.35"],
        [3, "LONG", "$44,800.00", "1.000", "$+434.50"],
        [4, "LONG", "$44,950.00", "0.750", "$+213.38"],
    ]
    headers = ["ID", "Type", "Entry", "Size", "PnL"]

    # Example 1: Plain ASCII (old style)
    print("Example 1: Plain ASCII (default)")
    print("-" * 60)
    print(table_plain(positions, headers, title="Open Positions"))
    print()

    # Example 2: Box style (matches chart borders)
    print("Example 2: Box Style (Unicode borders)")
    print("-" * 60)
    print(table_styled(positions, headers, title="Open Positions", style="box"))
    print()

    # Example 3: Double-line style
    print("Example 3: Double-line Style")
    print("-" * 60)
    print(table_styled(positions, headers, title="Open Positions", style="double"))
    print()

    # Example 4: Using new table() with style parameter
    print("Example 4: Using table() with style='box'")
    print("-" * 60)
    print(table(positions, headers, title="Open Positions", style="box"))
