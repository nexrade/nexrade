# termplot

Terminal-native plotting and tables for nexrade. Forked from
[plotext 5.3.2](https://github.com/piccolomo/plotext) — same API, packaged as
`nexrade.termplot`. Adds a styled/colored `table()` helper on top.

> **Module path:** `nexrade.termplot` (or `import nexrade.termplot as plt`)

---

## Why termplot

- **Zero GUI dependencies** — pure Python, draws Unicode box characters and
  ANSI color codes directly to stdout. Runs anywhere a terminal does: SSH,
  Docker logs, Jupyter `!cat`, CI runners.
- **Trading-friendly helpers** — `candlestick`, signed-value tables,
  auto-color PnL, subplots for side-by-side ticker views.
- **Pandas-free** — takes plain Python lists / NumPy arrays.

---

## Quick start

```python
import nexrade.termplot as plt

# Line / scatter
plt.plot([1, 2, 3, 4, 5], [1, 4, 9, 16, 25])
plt.title("y = x^2")
plt.show()

# Bar
plt.bar(["BTC", "ETH", "SOL"], [65000, 3500, 150])
plt.show()

# Candlestick (OHLC)
plt.candlestick(
    dates,
    {"opens": o, "highs": h, "lows": l, "closes": c},
)
plt.show()

# Styled table
print(plt.table(
    [["BTC", "$65,000", "+2.4%"], ["ETH", "$3,500", "-0.8%"]],
    headers=["Ticker", "Price", "24h"],
    positive_color="green+",
    negative_color="red+",
    style="box",
))
```

The **[Quick start](#quick-start)** section above shows basic table usage;
this doc focuses on plot API, layout, themes, and CLI.

---

## Plot API

All plotters share the same signature skeleton:

```
plt.<kind>(x, y, marker=..., color=..., style=..., fillx=..., filly=..., label=...)
```

| Plotter | Purpose | Notes |
|---|---|---|
| `plt.scatter(x, y)` | Dots only | Default marker depends on terminal width |
| `plt.plot(x, y)` | Connected line | Multiple series via repeated calls |
| `plt.bar(labels, values)` | Vertical bars | `orientation="horizontal"` swaps axes |
| `plt.simple_bar(labels, values)` | Compact one-line bars | Best for dashboards |
| `plt.multiple_bar(...)` | Grouped bars | Pass `labels=[...]` per series |
| `plt.hist(data, bins=20)` | Histogram | |
| `plt.event_plot(events, marker="|"`) | Vertical event ticks (order fills) | |
| `plt.box_plot(data, ...)` | Box-and-whisker | |
| `plt.error(x, y, xerr=..., yerr=...)` | Error bars | |
| `plt.polygon(x, y)` | Filled polygon | `fill=True` |
| `plt.candlestick(dates, data)` | OHLC financial chart | `data` is a dict |
| `plt.confusion_matrix(actual, predicted)` | ML eval grid | |
| `plt.heatmap(matrix)` | 2D heatmap | Plain `list[list]` or DataFrame |
| `plt.matrix_plot(matrix)` | Matrix as scatter | |
| `plt.indicator(value, label=...)` | Single big number / KPI | |
| `plt.image_plot(path)` | Render image from disk | ASCII/Unicode |
| `plt.play_gif(path)` | Animate a GIF in-place | |
| `plt.play_video(path)` | Animate a local video | |
| `plt.play_youtube(url)` | Stream a YouTube video | Needs `youtube-dl` |

### Common parameters

| Parameter | Values | Default | Purpose |
|---|---|---|---|
| `marker` | `"*"`,`"+"`,`"o"`,`"."`,`"x"`, etc. | auto | Glyph used for each point |
| `color` | name, `"name+"`, integer 0-255, RGB tuple | inherits theme | Foreground color |
| `style` | line style: `"-"`,`"--"`,`":"`,`"-."` | `"-"` | Line style for `plot` |
| `fillx` / `filly` | bool | `False` | Fill below/left of curve |
| `label` | string | required for legend | Series name |
| `orientation` | `"vertical"` / `"horizontal"` | `"vertical"` | Bar plots |
| `width` | float (0..1) | `0.8` | Bar width ratio |

### Marker vocabulary

`nexrade.termplot._utility.all_markers` lists every glyph. Common ones:

```
"dot" "."   "pixel" "·"   "hd" "-"     "vd" "|"     "fhd" "─"
"snow" "*"  "sh" "#"     "dct" "█"     "fvr" "│"   "y" "y"
"fhl" "╶"   "fvl" "╵"   "y"  "y"
```

> Prefer `simple_bar` for compact dashboards — full `bar` charts use the full
> canvas and dominate subplots.

---

## Axes, ticks, scaling

| Function | Purpose |
|---|---|
| `plt.xlim(left, right)` / `plt.ylim(lo, hi)` | Set axis range |
| `plt.xscale("log")` / `plt.yscale("log")` | Linear / log scale |
| `plt.xreverse(True)` / `plt.yreverse(True)` | Flip direction |
| `plt.xticks(ticks, labels)` / `plt.yticks(...)` | Tick locations + labels |
| `plt.xfrequency(n)` / `plt.yfrequency(n)` | Max ~n ticks per side |
| `plt.xlabel(...)` / `plt.ylabel(...)` | Axis labels |
| `plt.xaxes(lower, upper)` / `plt.yaxes(left, right)` | Show/hide each axis side |

`xside` and `yside` arguments (`1`/`2`) on every function select which side of
a twin-axis plot you're targeting; default is `1`.

---

## Layout & subplots

```python
plt.plotsize(width=120, height=28)   # canvas size in characters
plt.clf()                            # clear figure
plt.theme("clear")                   # see Themes below

plt.subplots(rows=2, cols=2)         # 2x2 grid
plt.subplot(1, 1); plt.scatter(...); plt.title("BTC")
plt.subplot(1, 2); plt.scatter(...); plt.title("ETH")

plt.subplot(2, 1); plt.candlestick(...); plt.title("BTC OHLC")
plt.subplot(2, 2); plt.indicator( 0.0234, label="Sharpe" )

plt.show()
```

| Function | Purpose |
|---|---|
| `plt.plotsize(w, h)` | Set the canvas (terminal characters) |
| `plt.limit_size(w, h)` | Clamp the canvas to fit the current terminal |
| `plt.take_min()` | Snap canvas to terminal width × height |
| `plt.subplots(rows, cols)` | Create a grid of subplots |
| `plt.subplot(row, col)` | Select the active subplot cell |
| `plt.active()` | Return currently-active subplot index |
| `plt.main()` | Select the "main" single-axis mode |
| `plt.clf()` | Clear figure (everything) |
| `plt.clt()` / `plt.cld()` / `plt.clc()` | Clear terminal / data / color |
| `plt.plain_text(string)` | Render a string (with ANSI codes) inside the current subplot cell — used by `plt.table()` |

---

## Themes, colors, styles

### Built-in themes

```python
plt.theme("clear")     # default — most readable on dark terminals
plt.theme("default")   # classic plotext look
plt.theme("pro")       # tight grid
plt.theme("elegant")
plt.theme("dark")
plt.theme("matrix")    # green-on-black
plt.theme("retro")
plt.theme("ubuntu")
plt.theme("white")     # for light backgrounds
```

Each theme sets canvas/axes/tick colors at once. Override any of:

```python
plt.canvas_color("black")
plt.axes_color("cyan")
plt.ticks_color("gray")
plt.ticks_style("bold")
```

### Colors

Every color slot (`color`, `background`, `border_color`, ...) accepts:

```
named      "red" "cyan" "gray" "yellow" ...        # 16-color
bright     "red+" "green+" "blue+" ...             # bright variant
background "bg_red" "bg_blue+" ...                 # bg palette
integer    15, 196, 33                            # 0-255 ANSI palette
rgb        (255, 99, 71)                          # tuple
default    "default" or None
```

See `nexrade.termplot._dict.color_codes` for the full list.

### Text styles

```python
plt.colorize("Hello", color="red", style="bold italic", background="blue")
```

Valid: `bold`, `dim`, `italic`, `underline`, `double-underline`, `strike`,
`inverted`, `flash`. Combine with spaces.

---

## Frames & grids

```python
plt.frame(True)            # toggle the full border
plt.frame("h", True)       # per-side: "h", "v"
plt.grid(True, True)       # horizontal, vertical gridlines
```

---

## Data helpers

```python
plt.read_data("prices.csv", columns=[1, 2])   # returns dict[col_index] -> list
plt.write_data(data, "out.csv", delimiter=",")
plt.download(url, "out.csv")
plt.date_form(input_form="%Y-%m-%d", output_form="%d %b")  # for tick labels
plt.string_to_time("2024-01-01", input_form="%Y-%m-%d")
plt.today_string()
```

Use `read_data()` to load historical klines from CSV without pandas.

---

## IO

| Function | Purpose |
|---|---|
| `plt.show()` | Render to stdout |
| `plt.build()` | Return the rendered string (no print) |
| `plt.save_fig("plot.txt", keep_colors=True)` | Write to file |
| `plt.sleep(seconds)` | Pause between updates (for live dashboards) |
| `plt.time()` | Print render time (debug) |

---

## CLI

`termplot` ships with a CLI for quick charts without writing Python:

```bash
python -m nexrade.termplot scatter --help
python -m nexrade.termplot bar --x 1 2 3 4 --y 10 20 15 30
python -m nexrade.termplot plot --x 1 2 3 --y 1 4 9 --color red+
```

The CLI mirrors the Python API; pass `--print-completion` to emit shell
completion (uses `shtab`). Built for `bash` and `zsh`.

---

## Live / streaming example

For bots that re-render each tick:

```python
import nexrade.termplot as plt
import time

prices = []
def render():
    plt.clf()
    plt.plotsize(80, 20)
    plt.plot(range(len(prices)), prices, marker="dot", color="cyan")
    plt.xlabel("tick")
    plt.ylabel("price")
    plt.show()

while True:
    prices.append(next_tick())
    render()
    time.sleep(1)
```

If the terminal doesn't fully support ANSI, use `style="ascii"` for borders
and pick `marker="dot"` (renders in any locale).

---

## What lives where

| File | Purpose |
|---|---|
| `_core.py` | The full plot API (scatter, plot, subplots, IO, ...) |
| `_figure.py` | Figure / subplot / canvas math |
| `_matrix.py` | 2D cell matrix + glyph writers (so colors render correctly) |
| `_dict.py` | Color codes, marker glyphs, themes |
| `_date.py` | Date / time tick handling |
| `_monitor.py` | Live redraw utilities |
| `_global.py` | Cross-cutting module state |
| `_doc.py` / `_doc_utils.py` | Generated docs / docstring helpers |
| `table_extension.py` | `table()`, `table_plot()` — the colored table renderers |
| `table_colored.py` | `table_colored()` — higher-level helper with trading-UI defaults |
| `table_styled.py` | Plain styled tables (no color) |
| `text_plot.py` | `text_plot()`, `create_table_plot()` — bordered text fallback when no Unicode |
| `plotext_cli.py` | `python -m nexrade.termplot` CLI |
| `_shtab.py` | Vendored `shtab` shim (only used if `shtab` not installed) |
| `_utility.py` | Helpers (colorize, terminal width, sin/square test data, ...) |

---

## Differences from upstream plotext

- Package renamed: `plotext` → `nexrade.termplot`.
- Version constant: `nexrade.termplot.__version__ == "5.3.2"`.
- Added `table()` (styled + colored), `table_colored()`, `table_plot()`,
  `text_plot()` — these are nexrade-specific and not in upstream.
- Vendored `_shtab.py` so the CLI works without the `shtab` package.

> Original library: [piccolomo/plotext](https://github.com/piccolomo/plotext)
> License: MIT.

---

## See also

- `docs/indicators.md` — 57-indicator TA library that returns the same list
  shapes `termplot` consumes.
