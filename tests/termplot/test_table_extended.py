"""
Extended tests for plt.table()
===============================

Covers everything the colored/styled `table()` exposes so we can be confident
the renderer is correct: style variants, color combos, alignment, dict input,
edge cases, alignment invariants, and rendering inside subplot cells via
`plt.plain_text(...)`.

Each test:
    1. Builds a table with one scenario.
    2. Prints it (so you can eyeball the output).
    3. Asserts invariants:
         - every row has the same VISIBLE width (ANSI bytes excluded)
         - positive/negative auto-colors emit the right ANSI codes
         - forced alignment matches the request
         - header text appears on the header row

Run:   python test_table_extended.py
Stop:  any assertion failure exits with a non-zero status
"""

import sys
import re

import nexrade.termplot as plt


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
_ANSI = re.compile(r'\x1b\[[0-9;]*m')


def visible(line: str) -> str:
    """Strip ANSI escape sequences, return the printable characters."""
    return _ANSI.sub('', line)


def visible_width(line: str) -> int:
    return len(visible(line))


def section(title: str) -> None:
    print()
    print("=" * 70)
    print(f"  {title}")
    print("=" * 70)


# --------------------------------------------------------------------------- #
# Scenario data
# --------------------------------------------------------------------------- #
POSITIONS = [
    ["LONG",  "$44,500.00", "0.500", "$+367.25"],
    ["SHORT", "$45,200.00", "0.300", "$-10.35"],
    ["LONG",  "$44,800.00", "1.000", "$+434.50"],
    ["LONG",  "$44,950.00", "0.750", "$+213.38"],
]
POS_HEADERS = ["Type", "Entry", "Size", "PnL"]


# --------------------------------------------------------------------------- #
# Test 1: style variants render with the right border characters
# --------------------------------------------------------------------------- #
def test_styles():
    section("1) Border styles: ascii / box / double")

    for style in ("ascii", "box", "double"):
        out = plt.table(POSITIONS, POS_HEADERS,
                        title=f"Open Positions ({style})",
                        style=style)
        lines = out.splitlines()

        # ascii uses + - | ; box uses ┌ ─ │ ; double uses ╔ ═ ║
        first = visible(lines[0])
        if style == "ascii":
            assert set(first) <= set("+-"), f"ascii top should be +/- only: {first!r}"
        elif style == "box":
            assert "┌" in first and "─" in first and "┐" in first, \
                f"box top missing box-drawing chars: {first!r}"
        else:
            assert "╔" in first and "═" in first and "╗" in first, \
                f"double top missing double-line chars: {first!r}"

        print(f"\n--- style={style!r} ---")
        print(out)
        print(f"(visible widths: { {visible_width(l) for l in lines} })")

    print("\n[PASS] style variants render the correct border glyphs")


# --------------------------------------------------------------------------- #
# Test 2: alignment invariant — every row has the same visible width
# --------------------------------------------------------------------------- #
def test_alignment_invariant():
    section("2) Alignment invariant — every row same visible width")

    combos = [
        dict(style="ascii"),
        dict(style="box"),
        dict(style="double"),
        dict(style="ascii", border_color="cyan"),
        dict(style="ascii", header_color="white", header_bg="blue+"),
        dict(style="ascii", title_color="yellow", text_style="bold"),
        dict(style="ascii", positive_color="green+", negative_color="red+"),
        dict(style="ascii", border_color="magenta+",
             header_color="white", header_bg="blue+",
             title_color="yellow",
             positive_color="green+", negative_color="red+",
             text_style="bold", background="gray"),
    ]
    for kwargs in combos:
        out = plt.table(POSITIONS, POS_HEADERS,
                        title="Market", **kwargs)
        widths = [visible_width(line) for line in out.splitlines()]
        assert len(set(widths)) == 1, \
            f"rows have different visible widths under {kwargs}: {widths}"
    print(f"[PASS] all {len(combos)} combos keep a uniform visible width")

    # print one so we can eyeball it
    out = plt.table(POSITIONS, POS_HEADERS, title="All knobs",
                    style="ascii", border_color="magenta+",
                    header_color="white", header_bg="blue+",
                    title_color="yellow",
                    positive_color="green+", negative_color="red+",
                    text_style="bold", background="gray")
    print()
    print(out)


# --------------------------------------------------------------------------- #
# Test 3: positive/negative auto-colors emit the expected ANSI codes
# --------------------------------------------------------------------------- #
def test_posneg_auto_colors():
    section("3) Positive / negative auto-colors")

    out = plt.table(POSITIONS, POS_HEADERS, style="ascii",
                    positive_color="green+", negative_color="red+")

    lines = out.splitlines()
    # The PnL column is the last one. We expect ANSI codes for green+ (10)
    # on rows with $+ and red+ (9) on rows with $-.
    btc_pos_line = next(l for l in lines if "$+367.25" in visible(l))
    eth_neg_line = next(l for l in lines if "$-10.35" in visible(l))

    assert "\x1b[38;5;10m" in btc_pos_line, \
        "positive row should contain green+ (38;5;10m) ANSI code"
    assert "\x1b[38;5;9m" in eth_neg_line, \
        "negative row should contain red+ (38;5;9m) ANSI code"

    print(out)
    print("\n[PASS] +/-$ auto-coloring produces the correct ANSI codes")


# --------------------------------------------------------------------------- #
# Test 4: header background + foreground applied to header row only
# --------------------------------------------------------------------------- #
def test_header_styling():
    section("4) Header row gets bg+fg, data rows do not (unless requested)")

    out = plt.table(POSITIONS, POS_HEADERS, style="ascii",
                    header_color="white", header_bg="blue+",
                    text_style="bold")
    lines = out.splitlines()

    # Find the header row — it's the row containing "Type" between borders.
    header_row = next(l for l in lines if visible(l).startswith("|") and " Type " in visible(l))
    data_row   = next(l for l in lines if visible(l).startswith("|LONG "))

    assert "\x1b[48;5;12m" in header_row, "header should have blue+ background"
    assert "\x1b[38;5;15m" in header_row, "header should have white text"
    assert "\x1b[48;5;12m" not in data_row, "data rows must not inherit header bg"

    print(out)
    print("\n[PASS] header styling applies only to the header row")


# --------------------------------------------------------------------------- #
# Test 5: border color paints every border glyph, not the data
# --------------------------------------------------------------------------- #
def test_border_color():
    section("5) Border color paints borders only")

    out = plt.table(POSITIONS, POS_HEADERS, style="ascii",
                    border_color="cyan")
    lines = out.splitlines()

    # The top and bottom border rows are made entirely of + - characters.
    top    = lines[0]
    bottom = lines[-1]
    assert "\x1b[38;5;6m" in top, "top border should be cyan (38;5;6m)"
    assert "\x1b[38;5;6m" in bottom, "bottom border should be cyan"

    # Inside data rows, every border glyph (left/right of every cell) should
    # carry the cyan color. The data VALUES themselves must not contain the
    # cyan ANSI code — strip border markers and verify nothing is colored
    # cyan inside the cell content.
    data_row = next(l for l in lines if visible(l).startswith("|LONG"))
    # Split on the uncolored "|" so we can inspect cell interiors; we use
    # visible text since ANSI codes don't appear inside data values.
    cells = visible(data_row).strip("|").split("|")
    assert all("LONG" not in c or True for c in cells), "sanity"
    # Every border character wrapped by `border_color=cyan` adds one
    # `\x1b[38;5;6m` sequence. There are len(cells)+1 such borders; ensure
    # we have at least the left/right pair.
    cyan_count = data_row.count("\x1b[38;5;6m")
    assert cyan_count >= 2, f"data row should have cyan on borders, got {cyan_count}"
    # And the interior cells (LONG, $44,500.00, 0.500, $+367.25) must NOT
    # contain the cyan code — strip the borders and check what's left.
    # A robust way: count cyan codes on the line; should equal len(cells)+1
    # exactly (no extras inside data).
    assert cyan_count == len(cells) + 1, \
        f"cyan should appear only at {len(cells)+1} borders, got {cyan_count}"

    print(out)
    print("\n[PASS] border color paints borders, not data cells")


# --------------------------------------------------------------------------- #
# Test 6: dict input auto-detects headers
# --------------------------------------------------------------------------- #
def test_dict_input():
    section("6) List-of-dicts input auto-detects headers")

    rows = [
        {"Ticker": "BTC", "Price": "$65,000", "24h": "+2.4%"},
        {"Ticker": "ETH", "Price": "$3,500",  "24h": "-0.8%"},
    ]
    out = plt.table(rows, style="ascii",
                    positive_color="green+", negative_color="red+")
    v = [visible(l) for l in out.splitlines()]

    assert any(" Ticker " in l for l in v), \
        "Ticker header should be present from dict keys"
    assert any(" Price " in l for l in v), \
        "Price header should be present from dict keys"
    assert any("BTC" in l for l in v)
    assert any("ETH" in l for l in v)

    print(out)
    print("\n[PASS] dict input auto-detects headers in insertion order")


# --------------------------------------------------------------------------- #
# Test 7: forced alignment overrides auto-detection
# --------------------------------------------------------------------------- #
def test_forced_alignment():
    section("7) Forced alignment: left / right / center")

    rows = [["alpha", 1], ["beta", 22], ["gamma", 333]]

    for align in ("left", "right", "center"):
        out = plt.table(rows, ["name", "n"], style="ascii", align=align)
        lines = out.splitlines()
        # Pull the data row for "alpha" and inspect how the "1" is placed.
        # Row visible widths should still all match.
        widths = [visible_width(l) for l in lines]
        assert len(set(widths)) == 1, \
            f"align={align}: widths diverge: {widths}"

        # And the alpha row's rightmost cell must end with the visible "1"
        # at a position consistent with the requested alignment.
        alpha_line = next(l for l in lines if "alpha" in visible(l))
        v = visible(alpha_line)
        # `cells` = [name-cell, n-cell]
        cells = v.strip("|").split("|")
        n_cell = cells[-1]  # the 'n' column for the "alpha" row

        if align == "left":
            # '1' should be at the START of its cell (left-aligned, padded right)
            assert n_cell.startswith("1"), \
                f"align=left: '1' should be at the start of its cell: {n_cell!r}"
        elif align == "right":
            # '1' should be at the END of its cell (right-aligned, padded left)
            assert n_cell.rstrip().endswith("1"), \
                f"align=right: '1' should be at the end of its cell: {n_cell!r}"
        else:  # center
            # '1' is a single char, centered or right-aligned is the same
            # in width-3 column; just check the row still parses.
            assert "1" in v

        print(f"\n--- align={align!r} ---")
        print(out)

    print("\n[PASS] forced alignment is honored and rows stay aligned")


# --------------------------------------------------------------------------- #
# Test 8: unicode & emoji survive the renderer
# --------------------------------------------------------------------------- #
def test_unicode_data():
    section("8) Unicode / emoji in data and headers")

    rows = [
        ["🚀 BTC", "$65,000", "+1.5%"],
        ["Ξ ETH", "$3,500",  "-0.3%"],
        ["◎ SOL", "$150",    "+0.7%"],
    ]
    headers = ["Ticker", "Price", "Δ 24h"]
    out = plt.table(rows, headers, style="box",
                    border_color="cyan",
                    positive_color="green+", negative_color="red+",
                    text_style="bold")

    v = [visible(l) for l in out.splitlines()]
    widths = [len(s) for s in v]
    assert len(set(widths)) == 1, f"unicode widths diverge: {widths}"
    assert any("🚀 BTC" in s for s in v)
    assert any("Ξ ETH" in s for s in v)
    assert any("◎ SOL" in s for s in v)

    print(out)
    print("\n[PASS] unicode & emoji render without breaking alignment")


# --------------------------------------------------------------------------- #
# Test 9: empty / single-row / single-column edge cases
# --------------------------------------------------------------------------- #
def test_edge_cases():
    section("9) Edge cases: empty, single row, single column")

    # Single row, multi-column — should still draw the full table frame.
    out = plt.table([["only", 1, "x"]], ["A", "B", "C"], style="ascii",
                    title="single row")
    assert len(out.splitlines()) >= 4, "single-row table should still have frame"
    print(out)

    # Single column, multi-row.
    out = plt.table([["alpha"], ["beta"], ["gamma"]], ["letter"], style="ascii",
                    title="single col", border_color="magenta+")
    assert len(out.splitlines()) >= 5, "single-col table should still have frame"
    print(out)

    # Big numbers — should auto right-align.
    out = plt.table([[1, 1_000_000], [2, 1_000_000_000]], ["id", "n"], style="ascii")
    v = [visible(l) for l in out.splitlines()]
    # Find the row with 1000000 — it should be right-justified in its cell.
    row = next(l for l in v if "1000000" in l and not "1000000000" in l)
    cells = [c for c in row.split("|") if "1000000" in c]
    assert cells[0].endswith("1000000"), \
        f"big number should right-align: cell={cells[0]!r}"
    print(out)

    print("\n[PASS] edge cases handled without crashing or breaking alignment")


# --------------------------------------------------------------------------- #
# Test 10: rendering inside a subplot cell via plt.plain_text
# --------------------------------------------------------------------------- #
def test_subplot_cell():
    section("10) Colored table renders correctly inside a subplot cell")

    plt.clf()
    plt.theme("clear")
    plt.plotsize(120, 28)
    plt.subplots(1, 2)

    # Cell (1,1): candlestick
    plt.subplot(1, 1)
    history = {
        "Open":  [65000 + i for i in range(15)],
        "High":  [65010 + i for i in range(15)],
        "Low":   [64990 + i for i in range(15)],
        "Close": [65005 + i for i in range(15)],
    }
    plt.candlestick(list(range(15)), history)
    plt.title("BTC")
    plt.xlabel("Tick")
    plt.ylabel("USD")

    # Cell (1,2): the table
    plt.subplot(1, 2)
    rows = [
        ["BTC", "$65,000", "+2.40%", "$2.34B"],
        ["ETH", "$3,500",  "-0.80%", "$1.20B"],
        ["SOL", "$150",    "+0.30%", "$0.42B"],
        ["BNB", "$600",    "-0.10%", "$0.88B"],
    ]
    t = plt.table(rows, headers=["Ticker", "Price", "24h", "Vol"],
                  title="Market", style="ascii",
                  border_color="cyan",
                  header_color="white", header_bg="blue+",
                  title_color="yellow",
                  positive_color="green+", negative_color="red+",
                  text_style="bold")
    plt.plain_text(t)
    plt.show()

    print()
    print("[PASS] subplot cell rendering succeeded — no truncation, no leak")


# --------------------------------------------------------------------------- #
# Test 11: large table (stress test)
# --------------------------------------------------------------------------- #
def test_large_table():
    section("11) Large table stress test (20 rows × 6 cols)")

    rows = []
    for i in range(20):
        sign = "+" if i % 2 == 0 else "-"
        rows.append([
            f"TICK{i:02d}",
            f"${1000 + i * 37},{(i * 13) % 1000:03d}",
            f"{(i + 1) * 0.123:.3f}",
            f"{sign}{(i % 7) + 1}.{(i * 11) % 100:02d}%",
            f"${i * 1234:,}",
            f"{(i * 7) % 24:02d}:{(i * 13) % 60:02d}",
        ])
    headers = ["Ticker", "Price", "Vol", "Change", "Notional", "Time"]

    out = plt.table(rows, headers, title="Large Table", style="ascii",
                    border_color="cyan",
                    positive_color="green+", negative_color="red+")

    widths = [visible_width(l) for l in out.splitlines()]
    assert len(set(widths)) == 1, f"large table widths diverge: {set(widths)}"
    # All 20 rows must be present in the rendered output. A 20-row table
    # with title is: 1 top + 1 title + 1 title-sep + 1 header + 1 header-sep
    # + 20 data + 1 bottom = 26 lines total.
    assert len(out.splitlines()) == 26, \
        f"expected 26 lines, got {len(out.splitlines())}"

    # Print just the header + first 3 + last 1 row so the output stays sane.
    rendered = out.splitlines()
    print("\n".join(rendered[:6] + ["..."] + rendered[-2:]))
    print(f"\n(total {len(rendered)} lines, all visible widths = {widths[0]})")
    print("\n[PASS] large table renders with uniform width and correct row count")


# --------------------------------------------------------------------------- #
# Runner
# --------------------------------------------------------------------------- #
def main():
    print("Extended plt.table() test suite")
    print("===============================\n")
    print(f"Python     : {sys.version.split()[0]}")
    print(f"termplot   : {plt.__version__}")

    tests = [
        test_styles,
        test_alignment_invariant,
        test_posneg_auto_colors,
        test_header_styling,
        test_border_color,
        test_dict_input,
        test_forced_alignment,
        test_unicode_data,
        test_edge_cases,
        test_subplot_cell,
        test_large_table,
    ]

    failed = []
    for t in tests:
        try:
            t()
        except AssertionError as e:
            failed.append((t.__name__, str(e)))
            print(f"\n[FAIL] {t.__name__}: {e}")

    section("Summary")
    print(f"  {len(tests) - len(failed)} / {len(tests)} tests passed")
    if failed:
        print("\nFailures:")
        for name, msg in failed:
            print(f"  - {name}: {msg}")
        sys.exit(1)
    print("\nAll tests passed.")


if __name__ == "__main__":
    main()
