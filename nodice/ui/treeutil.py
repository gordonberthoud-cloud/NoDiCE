"""Table helpers: double-click a column's edge to fit it to its contents
(like the old v1.5.0 UI and Excel)."""

import tkinter.font as tkfont

PAD = 24


def _column_left_of(tree, x):
    """The column whose right edge is nearest x (the edge you double-clicked)."""
    cols = list(tree["displaycolumns"])
    if cols == ["#all"]:
        cols = list(tree["columns"])
    if "tree" in str(tree["show"]):
        cols = ["#0"] + cols                # the On switch column comes first
    edge = -int(tree.xview()[0] * sum(int(tree.column(c, "width")) for c in cols))
    best, best_d = None, None
    for c in cols:
        edge += int(tree.column(c, "width"))
        d = abs(edge - x)
        if best_d is None or d < best_d:
            best, best_d = c, d
    return best


def fit_column(tree, col, data_font=None, head_font=None):
    if col == "#0":
        return                              # the switch column keeps its width
    from . import theme
    data_font = data_font or theme.table_font(10)
    head_font = head_font or theme.table_font(10, "bold")
    try:
        df, hf = tkfont.Font(font=data_font), tkfont.Font(font=head_font)
    except Exception:  # noqa: BLE001 - no display font: leave the width alone
        return
    width = hf.measure(str(tree.heading(col, "text"))) + PAD
    idx = list(tree["columns"]).index(col)
    for iid in tree.get_children():
        vals = tree.item(iid, "values")
        if idx < len(vals):
            width = max(width, df.measure(str(vals[idx])) + PAD)
    tree.column(col, width=max(30, min(width, 900)))


def autohide(scrollbar):
    """Return a scroll callback that hides a grid-managed scrollbar when there's
    nothing to scroll (content fully visible) and shows it otherwise -- the
    minimal "fades away when not needed" look. Pass it as the widget's
    yscrollcommand / xscrollcommand; the scrollbar must already be grid()'d."""
    def _set(first, last):
        try:
            if float(first) <= 0.0 and float(last) >= 1.0:
                scrollbar.grid_remove()
            else:
                scrollbar.grid()
        except Exception:  # noqa: BLE001 - not grid-managed; just move the thumb
            pass
        scrollbar.set(first, last)
    return _set


def enable_autosize(tree, **fonts):
    """Bind double-click on a column separator to fit that column."""
    def on_double(event):
        if tree.identify_region(event.x, event.y) != "separator":
            return None
        col = _column_left_of(tree, event.x)
        if col:
            fit_column(tree, col, **fonts)
        return "break"
    # Its own bind tag, ahead of the table's: on an edge it "break"s, so the
    # row's double-click (edit / add) doesn't fire too; elsewhere it passes on.
    tag = f"autosize{id(tree)}"
    tree.bind_class(tag, "<Double-Button-1>", on_double)
    tree.bindtags((tag,) + tuple(tree.bindtags()))
